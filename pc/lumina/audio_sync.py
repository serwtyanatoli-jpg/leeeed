"""WASAPI capture and two-resolution music analysis for the light engine."""
from __future__ import annotations

import collections
import colorsys
import ctypes
import logging
import math
import queue
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Tuple

import numpy as np

from .effects import hex_to_rgb, lerp_rgb
from .yandex_music import YandexMusic

log = logging.getLogger("leeeed.audio")

try:
    import pyaudiowpatch as pyaudio
except Exception:
    pyaudio = None  # type: ignore[assignment]


AUDIO_REACTION_MODES = (
    "kick_only",
    "kick_snare",
    "bass_punch",
    "sub_808",
    "kick_invert",
    "drop_rush",
    "beat_cycle",
    "freq_flow",
    "vocal_spark",
    "party_strobe",
    "spectrum_hue",
    "energy_glow",
)

AUDIO_PALETTES = {
    "new_year": {
        "name": "Новогодний (Алый / Фиолет / Синий)",
        "bass": "#ff0026",
        "mid": "#8c00ff",
        "high": "#00b7ff",
    },
    "neon": {
        "name": "Кибер-Неон (Фуксия / Фиолет / Циан)",
        "bass": "#ff007f",
        "mid": "#6e00ff",
        "high": "#00f0ff",
    },
    "phonk": {
        "name": "Фонк / Дрифт (Алый / Пурпур / Белый)",
        "bass": "#ff002b",
        "mid": "#9d00ff",
        "high": "#eef6ff",
    },
    "acid": {
        "name": "Кислотный рейв (Лайм / Фиолет / Циан)",
        "bass": "#7cff00",
        "mid": "#7a00ff",
        "high": "#00f0ff",
    },
    "fire": {
        "name": "Огонь (Алый / Оранжевый / Золото)",
        "bass": "#ff1500",
        "mid": "#ff6e00",
        "high": "#ffe066",
    },
    "emerald": {
        "name": "Северное сияние (Изумруд / Циан / Индиго)",
        "bass": "#00ff99",
        "mid": "#00ccff",
        "high": "#7a2cff",
    },
    "ice_club": {
        "name": "Ледяной клуб (Синий / Циан / Белый)",
        "bass": "#0044ff",
        "mid": "#00e5ff",
        "high": "#f0f8ff",
    },
    "rouge": {
        "name": "Ночной бархат (Рубин / Роза / Индиго)",
        "bass": "#e00034",
        "mid": "#ff2a85",
        "high": "#5514ff",
    },
    "sunset": {
        "name": "Тропический закат (Коралл / Маджента / Ультрамарин)",
        "bass": "#ff4522",
        "mid": "#ff0077",
        "high": "#2244ff",
    },
    "gold_vip": {
        "name": "Золото и пурпур (Янтарь / Маджента / Белый)",
        "bass": "#ff9500",
        "mid": "#d400ff",
        "high": "#fff4d6",
    },
}

BEAT_CYCLE_COLORS = [
    (255, 8, 38),
    (0, 88, 255),
    (0, 235, 130),
    (255, 135, 0),
    (165, 0, 255),
    (0, 225, 255),
    (255, 0, 128),
]

BAND_EDGES = (24, 44, 64, 92, 130, 190, 280, 410, 600, 900, 1350,
              2000, 3000, 4500, 6500, 9600, 14800)


class _Spectrum:
    """Integrate power over Hz intervals, splitting boundary bins by overlap."""

    def __init__(self, size: int, rate: int, edges):
        self.size = size
        self.window = np.hanning(size).astype(np.float32)
        self.window *= math.sqrt(4 / (size * np.dot(self.window, self.window)))
        # Bin k occupies [k - 0.5, k + 0.5]. Exclude DC and Nyquist.
        offsets = np.clip(np.asarray(edges) * size / rate - 0.5, 0, size // 2 - 1)
        self.indices = offsets.astype(int)
        self.fraction = offsets - self.indices
        self.end = min(size // 2, self.indices.max() + 2)

    def measure(self, samples):
        mag = np.abs(np.fft.rfft(samples[-self.size:] * self.window))[1:self.end]
        power = np.square(mag, dtype=np.float64)
        total = np.empty(len(power) + 1)
        total[0] = 0
        np.cumsum(power, out=total[1:])
        boundaries = total[self.indices] + self.fraction * power.take(self.indices, mode="clip")
        return np.sqrt(np.maximum(0, np.diff(boundaries))), mag


class _Onset:
    """Compare rising spectral amplitudes to recent energy, including sustained notes."""

    def __init__(self, cooldown: float, threshold: float):
        self.cooldown = cooldown
        self.threshold = threshold
        self.previous = None
        self.floor = 0.0
        self.amplitude = self.flux = 0.0
        self.peak = 0.01
        self.last = -10.0

    def detect(self, bins, now, dt, reference, sensitivity, gain, minimum=0.0):
        if not len(bins):
            return False
        positive = bins if self.previous is None else np.maximum(0, bins - self.previous)
        self.previous = bins
        amplitude = math.sqrt(float(np.dot(bins, bins)))
        self.amplitude = amplitude
        self.peak = max(0.004, amplitude, self.peak * math.exp(-dt / 0.65))
        self.flux = math.sqrt(float(np.dot(positive, positive)))
        flux = self.flux / max(self.peak, reference * 0.22)
        # Stabilise the threshold when a 96 kHz device delivers twice as many frames.
        flux *= min(1.7, max(0.65, 0.01067 / dt))
        threshold = max(self.threshold, 2.8 * self.floor)
        self.floor += (min(flux, 1.0) - self.floor) * (1 - math.exp(-dt / 0.24))
        if (gain <= 0 or now - self.last < self.cooldown
                or amplitude < max(0.0015, reference * 0.035, minimum)
                or flux * math.sqrt(sensitivity * gain / 1.35) < threshold):
            return False
        self.last = now
        return True


class _Attack:
    """Track a band's spectral rise and level independently of loud bass."""

    def __init__(self):
        self.previous = None
        self.level = self.flux = self.rise = self.score = 0.0
        self.peak = 0.0

    def update(self, bins, decay, reference):
        positive = bins if self.previous is None else np.maximum(0, bins - self.previous)
        self.previous = bins
        self.flux = math.sqrt(float(np.dot(positive, positive)))
        level = math.sqrt(float(np.dot(bins, bins)))
        change = level - self.level
        self.level = level
        self.peak = max(level, self.peak * decay)
        self.rise = change / max(level, 1e-6)
        # Positive bin differences alone also respond to shifting harmonics.
        # Require a net increase, with a small absolute gate for silence.
        # Let a sharp new attack escape the long tail of a previous accent.
        local_peak = min(self.peak, 2.4 * level) if self.rise > 0.55 else self.peak
        scale = max(0.002, 0.025 * reference, 0.35 * level + 0.65 * local_peak)
        self.score = (0.45 * self.flux + 0.55 * change) / scale
        return positive


def _spread(bins, level):
    """Normalized spectral L1/L2 ratio, low for a narrow tone."""
    if not len(bins) or level < 1e-6:
        return 0.0
    return float(bins.sum()) / (math.sqrt(len(bins)) * level)


class _Cymbals:
    """Assign one onset to one envelope. Wait ~21 ms for ambiguous attacks."""

    def __init__(self):
        self.history = collections.deque([0.0] * 3, maxlen=3)
        self.age = None
        self.last = self.last_crash = -10.0

    def detect(self, h, s, mid, kick, hat_bins, snare_bins, air_start, lower_end,
               now, dt, ref, edge, strength, gains):
        background = self.history[0]
        self.history.append(h.level)
        if self.age is None:
            if now - self.last < 0.05:
                return None
            # A crash can start more gradually than a closed hat.
            swell = (h.score * strength > 0.18 and h.rise > 0.15 and h.level > 0.022 * ref
                     and kick.flux > 0.06 * ref and s.level > 0.045 * ref
                     and _spread(hat_bins, h.level) > 0.67)
            if not edge and not swell:
                return None
            self.last = now
            self.age = 0.0
            self.background = background
            lower = snare_bins[:lower_end]
            self.low_share = math.sqrt(float(np.dot(lower, lower))) / max(1e-6, s.level)
            self.edge = edge
            self.score = h.score * strength
        else:
            self.age += dt
            self.edge |= edge
            self.score = max(self.score, h.score * strength)
        if self.age < 0.019:
            self.spread = _spread(hat_bins, h.level)
            # A fresh, diffuse attack in both bands lacks a metallic peak.
            # Don't delay quiet hats that already crossed threshold late.
            if (self.edge and max(h.level, s.level) < 0.12 * ref
                    and self.spread > 0.81 and _spread(snare_bins, s.level) > 0.78
                    and self.background < 0.14 * h.level):
                self.age = None
                return "hat" if self.score * math.sqrt(gains["hat"]) > 0.28 else None
            self.high, self.snap = h.level, s.level
            return None
        self.age = None
        if now - self.last > 0.06:
            return None
        top = hat_bins[air_start:] if air_start is not None else ()
        air = math.sqrt(float(np.dot(top, top))) if len(top) else 0.0
        lower = snare_bins[:lower_end]
        low = math.sqrt(float(np.dot(lower, lower)))
        spread = _spread(hat_bins, h.level)
        body = _spread(snare_bins, s.level)

        # A growing broadband wash, often coincident with a kick accent.
        # Energy shifts up from the initial attack as the cymbal opens.
        shift = self.low_share - low / max(s.level, 1e-6)
        growing = ((kick.amplitude < 0.36 * ref or shift > 0.05) and h.level > 1.10 * self.high and h.flux > 0.33 * h.level
                   and h.level > 0.10 * ref and low < 0.69 * s.level and body < 0.83
                   and h.level < min(1.40 * s.level, 1.15 * mid.level))
        accent = (kick.amplitude > 0.45 * ref and air < 0.60 * h.level
                  and h.level > max(0.045 * ref, 1.02 * self.high)
                  and h.level < s.level and body > 0.58 and spread < 0.79
                  and low < 0.66 * s.level and shift > 0.08)
        wash = (kick.amplitude > 0.37 * ref and 0.65 < spread < 0.82
                and self.spread > max(0.76, spread + 0.012) and air < 0.75 * h.level
                and 0.56 < body < 0.855 and s.level > 0.05 * ref
                and h.level > max(0.027 * ref, 0.83 * self.high)
                and low < 0.70 * s.level and shift > 0.12
                and 0.28 * h.level < h.flux < 0.61 * h.level)
        splash = (kick.amplitude > 0.55 * ref and self.high > 1.4 * self.snap
                  and low < 0.45 * s.level and h.level > 0.14 * ref
                  and h.level > 0.54 * self.high
                  and spread > 0.73 and air > 0.60 * h.level and body > 0.58)
        crash = 0.55 < spread < 0.82 and (growing or accent or wash or splash)

        # A ride has a ringing midrange and a sustained metallic tail.
        bell = (h.level > max(0.76 * self.high, 0.075 * ref) and body < 0.735
                and self.high > 1.04 * self.snap and air > 0.43 * h.level
                and (self.background > 0.14 * self.high or h.level > 3 * mid.level)
                and 0.50 < spread < 0.835 and s.level > 0.1 * h.level)
        ringing = (air < 0.71 * h.level and self.high < 0.95 * self.snap
                   and 0.32 * self.high < h.level < 0.94 * self.high
                   and low > 0.72 * s.level and h.flux < 0.26 * h.level
                   and 0.50 < spread < 0.855 and self.background > 0.08 * self.high)
        if crash:
            if now - self.last_crash < 0.20:
                return None
            self.last_crash = now
            channel = "crash"
        elif bell or ringing:
            channel = "ride"
        elif self.edge:
            channel = "hat"
        else:
            return None
        # Classify first, so muting a ride can never turn it into a hat.
        threshold = 0.18 if channel == "crash" else 0.28
        return channel if self.score * math.sqrt(gains[channel]) > threshold else None


class _Percussion:
    """Causal hat and snare decisions. The snare gets one frame of confirmation."""

    def __init__(self):
        self.snare = _Attack()
        self.hat = _Attack()
        self.body = _Attack()
        self.mid = _Attack()
        self.pending = False
        self.last_snare = -10.0
        self.layered = self.dense = False
        self.cymbals = _Cymbals()

    def detect(self, snare_bins, hat_bins, body_bins, mid_bins, air_start, lower_end, kick, now, dt,
               reference, sensitivity, snare_gain, gains, quiet=False):
        s, h, body, mid = self.snare, self.hat, self.body, self.mid
        decay = math.exp(-dt / 0.65)
        s.update(snare_bins, decay, reference)
        hat_rise = h.update(hat_bins, decay, reference)
        body.update(body_bins, decay, reference)
        mid.update(mid_bins, decay, reference)
        timing = min(1.7, max(1.0, 0.01067 / dt))
        strength = timing * math.sqrt(sensitivity / 1.35)

        # A hat has its own high-frequency edge, even on a snare accent.
        bright = h.flux > 0.4 * s.flux or h.level > 0.5 * s.level or h.rise > s.rise + 0.28
        hat = (h.level > max(0.0015, 0.008 * reference)
               and h.rise > 0.15 and h.score * strength * math.sqrt(max(gains.values())) > 0.28
               and bright and (h.rise > 0.35 or h.score > 0.35 or h.flux > 0.65 * s.flux))
        # A snare's broadband edge also excites 6–9.5 kHz. In a mixed
        # attack look for independent energy above that range. Bypass
        # on narrowband devices that cannot capture the full upper band.
        if hat and air_start is not None and h.level <= 1.05 * s.level:
            air = hat_rise[air_start:]
            share = 0.34 if h.flux > 0.8 * s.flux else 0.46
            hat = float(np.dot(air, air)) > (share * h.flux) ** 2
        if quiet and not hat and air_start is not None:
            air = hat_rise[air_start:]
            hat = (0.008 * reference < h.level < 0.11 * reference and h.rise > 0.21
                   and h.score * strength > 0.23 and h.flux > 0.65 * s.flux
                   and float(np.dot(air, air)) > (0.52 * h.flux) ** 2
                   and _spread(hat_bins, h.level) > 0.78)
            if hat:
                gains = {**gains, "hat": min(2, gains["hat"] * 1.48)}
        cymbal = self.cymbals.detect(
            h, s, mid, kick, hat_bins, snare_bins, air_start, lower_end,
            now, dt, reference, hat, strength, gains,
        )

        # Reject the leading click of a kick and the tail of a bright cymbal.
        snare = (self.pending
                 and (kick.amplitude < 1.1 * body.level or kick.amplitude < 0.18 * reference
                      or body.flux > 1.3 * kick.flux)
                 and (body.level > 0.68 * s.level or s.level > 1.4 * mid.level)
                 and (s.level > 0.75 * h.level or body.level > 2 * h.level))
        # A kick can mask the snare body. Confirm the midrange on the
        # following frame instead of rejecting every coincident attack.
        layered = (self.layered and kick.amplitude > 0.34 * reference
                   and mid.level > 0.20 * reference and body.level > 0.26 * reference
                   and s.level > max(0.25 * reference, 0.28 * kick.amplitude, 0.68 * h.level))
        dense = (self.dense and kick.amplitude > 0.55 * reference and h.level < 0.09 * reference
                 and min(body.level, mid.level) > 0.34 * reference and s.level > 0.15 * reference
                 and s.flux > 0.055 * reference)
        snare = (snare_gain > 0 and now - self.last_snare >= 0.073 and (snare or layered or dense))
        if snare:
            self.last_snare = now

        spread = _spread(snare_bins, s.level)
        attack = s.score * strength * math.sqrt(snare_gain)
        self.layered = (attack > 0.195 and s.rise > 0.115 and spread > 0.79 and body.score > 0.115
                        and s.flux > 0.65 * h.flux and body.flux + mid.flux > 1.3 * h.flux)
        self.dense = (attack > 0.145 and spread > 0.59 and kick.flux > 0.07 * reference
                      and mid.flux > 0.08 * reference and mid.level > 0.23 * reference
                      and body.score > 0.145 and s.level > max(0.065 * reference, 0.8 * h.level))

        # Snares usually have a lower body and broadband snap. A short isolated
        # electronic clap can have a sharp snap without the lower component.
        has_body = (body.score > 0.16 and body.flux + mid.flux > 1.5 * h.flux
                    and body.level > 0.4 * s.level)
        snap = s.flux > 1.6 * h.flux and s.level > 1.4 * mid.level and s.rise > 0.35
        broadband = spread > 0.69
        self.pending = (attack > 0.17 and s.rise > 0.14
                        and s.level > max(0.0015, 0.01 * reference) and (has_body or snap)
                        and (broadband or s.rise > 0.45)
                        and (kick.amplitude < 0.5 * body.level or kick.amplitude < 0.13 * reference
                             or body.flux > 2 * kick.flux))
        return snare, cymbal


class _WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.c_uint32),
        ("wChannels", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("dwSupport", ctypes.c_uint32),
    ]


def _winmm_default_output_prefix() -> str:
    try:
        caps = _WAVEOUTCAPSW()
        rc = ctypes.windll.winmm.waveOutGetDevCapsW(ctypes.c_uint(0), ctypes.byref(caps), ctypes.sizeof(caps))
        if rc == 0:
            return str(caps.szPname).strip()
    except Exception:
        pass
    return ""


def _clean_device_label(raw_name: str, is_loopback: bool) -> str:
    clean = raw_name.replace("[Loopback]", "").strip()
    if is_loopback:
        low = clean.lower()
        if any(k in low for k in ("bluetooth", "hands-free", "jbl", "airpods", "buds", "marshall", "sony", "yandex", "headphone", "наушн", "колон")):
            return f"🎧 {clean}"
        return f"🔊 {clean}"
    return f"🎤 {clean}"


class AudioDspProcessor:
    """Volume-invariant multi-detector FFT DSP engine (Kick, Snare, Hi-Hat, 808 Sub, Vocal, Drop)."""

    def __init__(self, sample_rate: int = 48000, fft_size: int = 2048):
        from .cymbal_detail import CymbalDetail
        self.detail = CymbalDetail()
        self.open_hat_spark = self.closed_hat_spark = self.detail_ride = self.detail_crash = 0.0
        self.sample_rate = int(sample_rate)
        # Aim for 43 ms on transients and 171 ms on bass. Keep FFT sizes
        # efficient at 44.1/48/88.2/96/192 kHz and on narrowband inputs.
        scale = 2 ** round(math.log2(self.sample_rate / 48000))
        self.fft_size = max(256, round(fft_size * scale))
        self.ring = np.zeros(4 * self.fft_size, dtype=np.float32)
        self.low = _Spectrum(len(self.ring), self.sample_rate, BAND_EDGES[:7])
        self.fast = _Spectrum(self.fft_size, self.sample_rate, BAND_EDGES)
        self.freqs = np.fft.rfftfreq(self.fft_size, 1 / self.sample_rate)[1:self.fast.end]

        def bins(lo, hi):
            return slice(*np.searchsorted(self.freqs, [lo, hi]))

        self.kick_bins = bins(35, 118)
        self.upper_bass_bins = bins(118, 280)
        self.snare_bins = bins(1700, 5500)
        self.lower_end = bins(1700, 3300).stop - self.snare_bins.start
        self.snare_body = bins(150, 440)
        self.snare_mid = bins(440, 1600)
        self.hat_bins = bins(6000, 14500)
        self.air_start = (bins(9500, 14500).start - self.hat_bins.start
                          if self.sample_rate >= 29000 else None)
        self.vocal_bins = bins(280, 2600)
        self.centroid_weights = np.clip((self.freqs - 60) / 5500, 0, 1).astype(np.float32)
        self.kick = _Onset(0.115, 0.19)
        self.percussion = _Percussion()
        self.reference = 0.025
        self.pending_samples = 0
        self.last_step = None
        self.last_sample = None

        # Smoothed envelopes
        self.sm_bands = np.zeros(16, dtype=np.float32)
        self.sm_bass = 0.0
        self.sm_sub808 = 0.0
        self.sm_mid = 0.0
        self.sm_vocal = 0.0
        self.sm_high = 0.0

        # Onset flash states & counters
        self.beat_idx = 0
        self.snare_idx = 0
        self.kick_flash = 0.0
        self.snare_flash = 0.0
        self.hat_spark = self.ride_spark = self.crash_spark = 0.0
        self.beat_flash = 0.0

        # Drop / Energy build-up tracker
        self.e_fast = 0.0
        self.e_slow = 0.0
        self.drop_heat = 0.0

        self.cur_rgb = np.array([0.0, 0.0, 0.0], dtype=np.float32)
        self.last_sound_ts = 0.0

    def push_mono_samples(self, samples: np.ndarray) -> None:
        n_in = len(samples)
        self.pending_samples += n_in
        if n_in >= len(self.ring):
            self.ring[:] = samples[-len(self.ring):]
        elif n_in:
            self.ring[:-n_in] = self.ring[n_in:]
            self.ring[-n_in:] = samples

    def step(
        self,
        has_audio: bool,
        now: float,
        *,
        react_mode: str = "bass_punch",
        palette_id: str = "new_year",
        custom_bass: str = "#ff0026",
        custom_mid: str = "#8c00ff",
        custom_high: str = "#00b7ff",
        sensitivity: float = 1.35,
        smoothing: float = 0.42,
        min_floor: float = 0.08,
        silence_return: bool = True,
        silence_color: str = "#1a1438",
        use_palette_colors: bool = True,
        device_label: str = "",
        band_gains: Optional[List[float]] = None,
        kick_gain: float = 1.0,
        snare_gain: float = 1.0,
        hat_gain: float = 1.0,
        ride_gain: float = 1.0,
        crash_gain: float = 1.0,
        sub_kick: bool = True,
        solo_band: int = -1,
        adaptive_percussion: bool = False,
        quiet_percussion: bool = False,
        neural_cymbals: bool = False,
    ) -> Tuple[Tuple[int, int, int], Dict[str, object]]:
        if self.last_sound_ts == 0.0:
            self.last_sound_ts = now

        # Derive DSP time from captured samples, independent of OS callback jitter.
        dt = self.pending_samples / self.sample_rate
        self.pending_samples = 0
        if dt <= 0:
            dt = 0.01067 if self.last_step is None else max(0.001, now - self.last_step)
        dt = min(dt, 0.1)
        self.last_step = now
        elapsed = dt * 48000 / 512
        centroid_hue = 0.0
        is_kick = is_snare = False
        cymbal = None
        detail_event = None
        nb = nm = nh = n808 = nv = 0.0
        silent = True
        if has_audio:
            self.last_sample = now
            bands, mag = self.fast.measure(self.ring)
            bass_bands, _ = self.low.measure(self.ring)
            # The fast spectrum drives attacks. The longer window resolves
            # sustained notes below 280 Hz without delaying the drum triggers.
            fast_level = math.sqrt(float(np.dot(bands, bands)))
            bands[:6] = bass_bands
            level = math.sqrt(float(np.dot(bands, bands)))
            self.reference = max(0.008, fast_level, level, self.reference * math.exp(-dt / 0.75))
            silent = fast_level < 0.0012
            if band_gains is not None:
                bands *= band_gains
            # A common reference prevents sidelobes from becoming full-scale bars.
            scaled = np.maximum(0, bands / self.reference - 0.009)
            shown = np.minimum(1, (scaled * (sensitivity / 1.35)) ** 0.65)
            self.sm_bands += (shown - self.sm_bands) * (1 - (smoothing * 0.65) ** elapsed)

            def energy(values):
                return math.sqrt(float(np.dot(values, values)))

            def normalize(value):
                return min(1.0, max(0.0, value / self.reference - 0.009) * sensitivity)

            nb = normalize(energy(bands[:5]))
            n808 = normalize(energy(bands[:3]))
            nm = normalize(energy(bands[5:11]))
            nh = normalize(energy(bands[11:]))
            nv = normalize(energy(mag[self.vocal_bins]))
            # A sharp midrange attack can leak into the low FFT bins. Require
            # enough bass relative to both the whole signal and adjacent notes.
            kick_floor = max(0.12 * self.reference, 0.18 * fast_level,
                             0.26 * energy(mag[self.upper_bass_bins]))
            is_kick = self.kick.detect(mag[self.kick_bins], now, dt, self.reference,
                                       sensitivity, kick_gain, kick_floor)
            hat_adapt, snare_adapt = self.detail.adaptive_gain(nh, nm, dt) if adaptive_percussion else (1.0, 1.0)
            is_snare, cymbal = self.percussion.detect(
                mag[self.snare_bins], mag[self.hat_bins], mag[self.snare_body], mag[self.snare_mid],
                self.air_start, self.lower_end, self.kick, now, dt, self.reference, sensitivity,
                snare_gain * snare_adapt, {"hat": hat_gain * hat_adapt, "ride": ride_gain, "crash": crash_gain},
                quiet_percussion and hat_gain > 0,
            )
            hat_bins = mag[self.hat_bins]
            hat_level = self.percussion.hat.level
            air = energy(hat_bins[self.air_start:]) if self.air_start is not None else 0
            detail_event = self.detail.step(now, dt, cymbal, hat_level, self.percussion.snare.level, air,
                                            _spread(hat_bins, hat_level), self.reference, crash_gain, neural_cymbals)
            centroid_hue = float(np.dot(mag, self.centroid_weights)) / (float(mag.sum()) + 1e-6)
        else:
            detail_event = self.detail.step(now, dt, None, 0, 0, 0, 0, self.reference, crash_gain, neural_cymbals)
            self.percussion.pending = self.percussion.dense = self.percussion.layered = False
            self.percussion.cymbals.age = None
            self.sm_bands *= 0.82 ** elapsed
            if self.last_sample is not None and now - self.last_sample > 0.12:
                self.ring.fill(0)
                self.kick.previous = None
                self.percussion = _Percussion()
                self.last_sample = None

        if is_kick:
            self.beat_idx += 1
        if is_snare:
            self.snare_idx += 1
        self.kick_flash = 1.0 if is_kick else self.kick_flash * (0.62 + smoothing * 0.30) ** elapsed
        self.snare_flash = 1.0 if is_snare else self.snare_flash * (0.56 + smoothing * 0.28) ** elapsed
        self.hat_spark = 1.0 if cymbal == "hat" else self.hat_spark * 0.68 ** elapsed
        self.ride_spark = 1.0 if cymbal == "ride" else self.ride_spark * 0.84 ** elapsed
        self.crash_spark = 1.0 if cymbal == "crash" else self.crash_spark * 0.93 ** elapsed
        self.closed_hat_spark = 1.0 if detail_event == "closed_hat" and hat_gain > 0 else self.closed_hat_spark * 0.62 ** elapsed
        self.open_hat_spark = 1.0 if detail_event == "open_hat" and hat_gain > 0 else self.open_hat_spark * 0.87 ** elapsed
        self.detail_ride = 1.0 if detail_event == "ride" and ride_gain > 0 else self.detail_ride * 0.84 ** elapsed
        self.detail_crash = 1.0 if detail_event == "crash" and crash_gain > 0 else self.detail_crash * 0.93 ** elapsed
        self.beat_flash = 1.0 if is_kick else self.beat_flash * 0.8 ** elapsed

        # A drop needs sustained context, not a single sound at startup.
        intensity = 0.45 * nb + 0.35 * nm + 0.20 * nh
        self.e_fast += (intensity - self.e_fast) * (1 - math.exp(-dt / 0.075))
        self.e_slow += (intensity - self.e_slow) * (1 - math.exp(-dt / 1.6))
        surge = max(0.0, (self.e_fast - self.e_slow * 1.2) * 2.5)
        if not silent and self.e_slow > 0.08 and is_kick and surge > 0.25:
            self.drop_heat = min(1.0, max(self.drop_heat, surge))
        else:
            self.drop_heat *= math.exp(-dt / 0.55)

        def envelope(old, target):
            retain = 0.20 if target > old else max(0.24, smoothing)
            return target + (old - target) * retain ** elapsed

        self.sm_bass = envelope(self.sm_bass, nb)
        self.sm_sub808 = envelope(self.sm_sub808, n808)
        self.sm_mid = envelope(self.sm_mid, nm)
        self.sm_vocal = envelope(self.sm_vocal, nv)
        self.sm_high = envelope(self.sm_high, nh)

        if (nb + nm + nh) > 0.05:
            self.last_sound_ts = now
        is_long_silence = silence_return and (now - self.last_sound_ts) > 4.0

        # Resolve active palette colors
        if palette_id == "custom":
            c_b, c_m, c_h = hex_to_rgb(custom_bass), hex_to_rgb(custom_mid), hex_to_rgb(custom_high)
        else:
            pinfo = AUDIO_PALETTES.get(palette_id, AUDIO_PALETTES["new_year"])
            c_b = hex_to_rgb(pinfo["bass"])
            c_m = hex_to_rgb(pinfo["mid"])
            c_h = hex_to_rgb(pinfo["high"])

        level = max(self.sm_bass, self.sm_mid * 0.88, self.sm_high * 0.88)
        kf = self.kick_flash
        sf = self.snare_flash
        hs = self.hat_spark
        dh = self.drop_heat

        sharp_mode = react_mode in ("kick_only", "kick_snare", "party_strobe", "drop_rush", "kick_invert")

        if 0 <= solo_band < 16:
            color = c_b if solo_band < 5 else c_m if solo_band < 11 else c_h
            tr, tg, tb = (channel * self.sm_bands[solo_band] for channel in color)
        elif is_long_silence:
            sc = hex_to_rgb(silence_color)
            breath = 0.72 + 0.28 * float(np.sin(now * 1.05))
            amp = max(min_floor, 0.26) * breath
            tr, tg, tb = sc[0] * amp, sc[1] * amp, sc[2] * amp
        elif react_mode == "kick_only":
            # Use the onset envelope instead of sustained bass energy.
            base_col = c_b if use_palette_colors else BEAT_CYCLE_COLORS[self.beat_idx % len(BEAT_CYCLE_COLORS)]
            # Subtle crisp highlight on the leading edge of a hard kick
            edge = max(0.0, (kf - 0.72) / 0.28) * 0.26
            col = lerp_rgb(base_col, c_h if use_palette_colors else (255, 255, 255), edge)
            amp = max(min_floor * 0.65, min(1.0, kf ** 1.15))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "kick_snare":
            # Dual Percussion Split: Kick -> Bass color, Snare/Clap -> High color, idle -> dim Mid
            if kf >= sf and kf > 0.08:
                col = c_b
                amp = max(min_floor * 0.75, min(1.0, kf ** 1.1))
            elif sf > 0.08:
                col = c_h
                amp = max(min_floor * 0.75, min(1.0, sf ** 1.1))
            else:
                col = c_m
                amp = min_floor * 0.75
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "sub_808":
            # Deep 808 Sub-Bass Molten Pulse (24-92 Hz sustained rumble + kick crest)
            if not sub_kick:
                kf = 0.0
            sub_e = min(1.0, (self.sm_sub808 ** 1.35) * 1.08)
            col = lerp_rgb(c_b, c_m, min(0.55, sub_e * 0.45 + kf * 0.25))
            amp = max(min_floor * 0.7, min(1.0, sub_e * 0.88 + kf * 0.28))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "kick_invert":
            # Club Sidechain Ducking: rich ambient glow ducks cleanly on every kick and blooms back!
            bg_mix = lerp_rgb(c_m, c_h, self.sm_high / (self.sm_mid + self.sm_high + 1e-4))
            col = lerp_rgb(bg_mix, c_b, kf * 0.55)
            duck = 1.0 - 0.85 * (kf ** 0.78)
            base_amp = max(0.32, min(1.0, 0.34 + 0.66 * level))
            amp = max(min_floor * 0.5, min(1.0, base_amp * duck))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "drop_rush":
            # Verse -> Build-up -> DROP explosion!
            if dh >= 0.32:
                pal_c = (c_b, c_m, c_h)[self.beat_idx % 3] if use_palette_colors else BEAT_CYCLE_COLORS[self.beat_idx % len(BEAT_CYCLE_COLORS)]
                white_edge = min(0.45, kf * dh * 0.48)
                col = lerp_rgb(pal_c, (255, 255, 255), white_edge)
                amp = max(min_floor, min(1.0, 0.32 + 0.68 * max(kf, sf * 0.85, level * 0.85)))
            else:
                # Calm verse / breakdown: restrained hypnotic flow
                col = lerp_rgb(c_m, c_h, self.sm_high / (self.sm_mid + self.sm_high + 1e-4))
                amp = max(min_floor, min(0.52, 0.14 + 0.38 * level))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "vocal_spark":
            # Smooth vocals/melody glow + crisp hi-hat/cymbal glints on top
            mel_col = lerp_rgb(c_m, c_b, min(0.45, self.sm_bass * 0.35))
            mel_col = lerp_rgb(mel_col, lerp_rgb(c_m, c_h, 0.55), self.ride_spark)
            col = lerp_rgb(mel_col, c_h, min(1.0, hs * 0.92))
            col = lerp_rgb(col, (255, 255, 255), self.crash_spark * 0.78)
            amp = max(min_floor, min(1.0, 0.16 + 0.64 * self.sm_vocal + max(0.36 * hs, 0.50 * self.ride_spark, 0.78 * self.crash_spark)))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "beat_cycle":
            c = (c_b, c_m, c_h)[self.beat_idx % 3] if use_palette_colors else BEAT_CYCLE_COLORS[self.beat_idx % len(BEAT_CYCLE_COLORS)]
            amp = max(min_floor, min(1.0, 0.22 + 0.78 * max(self.sm_bass * 0.9, self.beat_flash)))
            tr, tg, tb = c[0] * amp, c[1] * amp, c[2] * amp
        elif react_mode == "spectrum_hue":
            amp = max(min_floor, min(1.0, level * 0.9 + self.beat_flash * 0.25))
            if use_palette_colors:
                pos = max(0.0, min(1.0, centroid_hue * 1.65))
                col = lerp_rgb(c_b, c_m, pos * 2.0) if pos <= 0.5 else lerp_rgb(c_m, c_h, (pos - 0.5) * 2.0)
                tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
            else:
                hue = (0.96 - centroid_hue * 0.58) % 1.0
                rr, gg, bb = colorsys.hsv_to_rgb(hue, 0.96, amp)
                tr, tg, tb = rr * 255.0, gg * 255.0, bb * 255.0
        elif react_mode == "bass_punch":
            bg_mix = lerp_rgb(c_m, c_h, self.sm_high / (self.sm_mid + self.sm_high + 1e-4))
            punch = min(1.0, max(kf, (self.sm_bass ** 1.6) * 0.95))
            col = lerp_rgb(bg_mix, c_b, punch)
            amp = max(min_floor, min(1.0, 0.16 + 0.52 * level + 0.48 * kf))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        elif react_mode == "party_strobe":
            beat_col = (c_b, c_m, c_h)[self.beat_idx % 3] if use_palette_colors else BEAT_CYCLE_COLORS[self.beat_idx % len(BEAT_CYCLE_COLORS)]
            c = beat_col if kf > 0.35 else c_h
            amp = max(min_floor * 0.5, min(1.0, (kf ** 1.2) * 1.0 + (self.sm_high ** 2.2) * 0.7))
            tr, tg, tb = c[0] * amp, c[1] * amp, c[2] * amp
        elif react_mode == "energy_glow":
            tone = self.sm_high / (self.sm_bass + self.sm_high + 1e-4)
            col = lerp_rgb(c_b, c_h, tone)
            amp = max(min_floor, min(1.0, 0.22 + 0.78 * (level ** 1.1)))
            tr, tg, tb = col[0] * amp, col[1] * amp, col[2] * amp
        else:
            # freq_flow: Winner-take-all softmax (w^3.2) -> pure vivid colors, zero muddy mixing!
            wb, wm, wh = self.sm_bass ** 3.2, self.sm_mid ** 3.2, self.sm_high ** 3.2
            wsum = wb + wm + wh
            if wsum < 1e-5:
                idle = lerp_rgb(c_b, c_h, 0.5)
                tr, tg, tb = idle[0] * min_floor, idle[1] * min_floor, idle[2] * min_floor
            else:
                mix_r = (c_b[0] * wb + c_m[0] * wm + c_h[0] * wh) / wsum
                mix_g = (c_b[1] * wb + c_m[1] * wm + c_h[1] * wh) / wsum
                mix_b = (c_b[2] * wb + c_m[2] * wm + c_h[2] * wh) / wsum
                amp = max(min_floor, min(1.0, level * 0.88 + self.beat_flash * 0.28))
                tr, tg, tb = mix_r * amp, mix_g * amp, mix_b * amp

        # Asymmetric RGB attack/release: razor-sharp attack on drum transients, smooth release on decay!
        target_vec = np.array([tr, tg, tb], dtype=np.float32)
        rising = float(np.sum(target_vec)) > float(np.sum(self.cur_rgb))
        if sharp_mode:
            if (kf > 0.75 or sf > 0.75) and (rising or react_mode == "kick_invert"):
                rgb_sm = 0.05
            elif rising:
                rgb_sm = smoothing * 0.18
            else:
                rgb_sm = smoothing * 0.42
        else:
            rgb_sm = smoothing * (0.25 if (self.beat_flash > 0.6 and rising) else 0.58)
        self.cur_rgb = self.cur_rgb * rgb_sm + target_vec * (1.0 - rgb_sm)

        r = int(round(max(0.0, min(255.0, float(self.cur_rgb[0])))))
        g = int(round(max(0.0, min(255.0, float(self.cur_rgb[1])))))
        b = int(round(max(0.0, min(255.0, float(self.cur_rgb[2])))))

        telemetry: Dict[str, object] = {
            "sub": round(self.sm_sub808, 3),
            "bass": round(self.sm_bass, 3),
            "mid": round(self.sm_mid, 3),
            "vocal": round(self.sm_vocal, 3),
            "high": round(self.sm_high, 3),
            "level": round(level, 3),
            "beat": round(self.beat_flash, 3),
            "kick": round(self.kick_flash, 3),
            "snare": round(self.snare_flash, 3),
            "hat": round(self.hat_spark, 3),
            "ride": round(self.ride_spark, 3),
            "crash": round(self.crash_spark, 3),
            "closed_hat": round(self.closed_hat_spark, 3),
            "open_hat": round(self.open_hat_spark, 3),
            "studio_ride": round(self.detail_ride, 3),
            "studio_crash": round(self.detail_crash, 3),
            "cymbal_detail": detail_event,
            "drop": round(self.drop_heat, 3),
            "bands": [round(float(x), 3) for x in self.sm_bands],
            "device": device_label,
        }
        return (r, g, b), telemetry


class AudioSyncEngine:
    """Single-thread PortAudio WASAPI Loopback studio visualizer with 10.6ms callback & BT delay sync."""

    def __init__(self, on_rgb: Callable[[int, int, int], None], on_frame=None):
        self._on_rgb = on_rgb
        self._on_frame = on_frame
        self.yandex = YandexMusic()
        self._lock = threading.Lock()
        self._running = False
        self._shutdown = False

        self.device_index: Optional[int] = None
        self.palette_id: str = "new_year"
        self.custom_bass: str = "#ff0026"
        self.custom_mid: str = "#8c00ff"
        self.custom_high: str = "#00b7ff"
        self.sensitivity: float = 1.35
        self.smoothing: float = 0.42
        self.min_floor: float = 0.08
        self.reaction_mode: str = "bass_punch"
        self.delay_ms: int = 0                  # 0..250 ms sync offset for Bluetooth speakers
        self.silence_return: bool = True
        self.silence_color: str = "#1a1438"
        self.use_palette_colors: bool = True
        self.band_gains = [1.0] * 16
        self.kick_gain = self.snare_gain = self.hat_gain = 1.0
        self.ride_gain = self.crash_gain = 1.0
        self.sub_kick = True
        self.adaptive_percussion = self.quiet_percussion = self.neural_cymbals = False
        self.solo_band = -1

        self.last_error: str = ""
        self._active_device_name: str = ""
        self._cached_devices: List[dict] = []
        self.telemetry: Dict[str, object] = {
            "sub": 0.0,
            "bass": 0.0,
            "mid": 0.0,
            "high": 0.0,
            "level": 0.0,
            "beat": 0.0,
            "kick": 0.0,
            "snare": 0.0,
            "hat": 0.0,
            "ride": 0.0,
            "crash": 0.0,
            "drop": 0.0,
            "bands": [0.0] * 16,
            "device": "",
        }

        self._cmd_q: "queue.Queue[tuple]" = queue.Queue()
        self._worker = threading.Thread(target=self._pa_worker_loop, name="LeeeedPortAudio", daemon=True)
        self._worker.start()

    def _collect_devices_from_pa(self, p) -> List[dict]:
        devices: List[dict] = []
        try:
            wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
            default_name = str(default_speakers.get("name", ""))
        except Exception:
            default_name = ""

        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) <= 0:
                continue
            is_loopback = bool(info.get("isLoopbackDevice", False))
            name = str(info.get("name", f"Device {i}"))
            is_default = is_loopback and bool(default_name) and default_name in name
            devices.append(
                {
                    "index": i,
                    "name": name,
                    "label": _clean_device_label(name, is_loopback),
                    "is_loopback": is_loopback,
                    "is_default": bool(is_default),
                    "channels": int(info.get("maxInputChannels", 2)),
                    "rate": int(info.get("defaultSampleRate", 48000)),
                }
            )
        devices.sort(key=lambda d: (not d["is_default"], not d["is_loopback"], d["name"]))
        with self._lock:
            self._cached_devices = devices
        return devices

    def list_devices(self) -> List[dict]:
        if pyaudio is None:
            return []
        with self._lock:
            if self._running and self._cached_devices:
                return list(self._cached_devices)
        done_evt = threading.Event()
        holder: Dict[str, Optional[List[dict]]] = {"res": None}
        self._cmd_q.put(("list", done_evt, holder))
        done_evt.wait(timeout=6.0)
        if holder["res"] is not None:
            return holder["res"]
        with self._lock:
            return list(self._cached_devices)

    def configure(self, **kwargs) -> None:
        legacy_map = {"wave": "freq_flow", "beat_flash": "bass_punch", "energy": "energy_glow"}
        with self._lock:
            if "device_index" in kwargs:
                val = kwargs["device_index"]
                self.device_index = None if val in (None, "", -1) else int(val)
            if "palette_id" in kwargs:
                pid = str(kwargs["palette_id"])
                if pid in ("beat_cycle", "spectrum"):
                    self.reaction_mode = "beat_cycle" if pid == "beat_cycle" else "spectrum_hue"
                else:
                    self.palette_id = pid
            if "custom_bass" in kwargs:
                self.custom_bass = str(kwargs["custom_bass"])
            if "custom_mid" in kwargs:
                self.custom_mid = str(kwargs["custom_mid"])
            if "custom_high" in kwargs:
                self.custom_high = str(kwargs["custom_high"])
            gains = kwargs.get("band_gains")
            if isinstance(gains, list) and len(gains) == 16:
                self.band_gains = [max(0.0, min(2.0, float(x))) for x in gains]
            for field in ("kick_gain", "snare_gain", "hat_gain", "ride_gain", "crash_gain"):
                if field in kwargs:
                    setattr(self, field, max(0.0, min(2.0, float(kwargs[field]))))
            if "sub_kick" in kwargs:
                self.sub_kick = bool(kwargs["sub_kick"])
            for name in ("adaptive_percussion", "quiet_percussion", "neural_cymbals"):
                if name in kwargs:
                    setattr(self, name, kwargs[name] is True)
            if "solo_band" in kwargs:
                band = int(kwargs["solo_band"])
                self.solo_band = band if 0 <= band < 16 else -1
            if "sensitivity" in kwargs:
                self.sensitivity = max(0.2, min(3.5, float(kwargs["sensitivity"])))
            if "smoothing" in kwargs:
                self.smoothing = max(0.05, min(0.92, float(kwargs["smoothing"])))
            if "min_floor" in kwargs:
                self.min_floor = max(0.0, min(0.4, float(kwargs["min_floor"])))
            if "reaction_mode" in kwargs:
                rm = str(kwargs["reaction_mode"])
                rm = legacy_map.get(rm, rm)
                if rm in AUDIO_REACTION_MODES:
                    self.reaction_mode = rm
            if "delay_ms" in kwargs:
                self.delay_ms = max(0, min(250, int(kwargs["delay_ms"])))
            if "silence_return" in kwargs:
                self.silence_return = bool(kwargs["silence_return"])
            if "silence_color" in kwargs:
                self.silence_color = str(kwargs["silence_color"])
            if "use_palette_colors" in kwargs:
                self.use_palette_colors = bool(kwargs["use_palette_colors"])

    def get_config(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "device_index": self.device_index,
                "active_device_name": self._active_device_name,
                "palette_id": self.palette_id,
                "custom_bass": self.custom_bass,
                "custom_mid": self.custom_mid,
                "custom_high": self.custom_high,
                "band_gains": self.band_gains.copy(),
                "kick_gain": self.kick_gain,
                "snare_gain": self.snare_gain,
                "hat_gain": self.hat_gain,
                "ride_gain": self.ride_gain,
                "crash_gain": self.crash_gain,
                "sub_kick": self.sub_kick,
                "adaptive_percussion": self.adaptive_percussion,
                "quiet_percussion": self.quiet_percussion,
                "neural_cymbals": self.neural_cymbals,
                "solo_band": self.solo_band,
                "sensitivity": self.sensitivity,
                "smoothing": self.smoothing,
                "min_floor": self.min_floor,
                "reaction_mode": self.reaction_mode,
                "delay_ms": self.delay_ms,
                "silence_return": self.silence_return,
                "silence_color": self.silence_color,
                "use_palette_colors": self.use_palette_colors,
                "last_error": self.last_error,
                "telemetry": dict(self.telemetry),
                "palettes": AUDIO_PALETTES,
            }

    def start(self) -> dict:
        with self._lock:
            self._running = True
            self.yandex.configure(self.yandex.mode, True)
            self.last_error = ""
        self._cmd_q.put(("start", None, None))
        return self.get_config()

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self.yandex.configure(self.yandex.mode, False)
            self.solo_band = -1
            self._running = False
            self.telemetry = {
                "sub": 0.0,
                "bass": 0.0,
                "mid": 0.0,
                "high": 0.0,
                "level": 0.0,
                "beat": 0.0,
                "kick": 0.0,
                "snare": 0.0,
                "hat": 0.0,
                "ride": 0.0,
                "crash": 0.0,
                "drop": 0.0,
                "bands": [0.0] * 16,
                "device": self._active_device_name,
            }
        if was_running:
            done_evt = threading.Event()
            self._cmd_q.put(("stop", done_evt, None))
            done_evt.wait(timeout=1.5)

    def shutdown(self) -> None:
        self.yandex.closed.set()
        with self._lock:
            self._running = False
            self._shutdown = True
        done_evt = threading.Event()
        self._cmd_q.put(("shutdown", done_evt, None))
        done_evt.wait(timeout=2.0)

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    # ---------- Dedicated PortAudio Thread ----------

    def _enumerate_on_pa_thread(self) -> List[dict]:
        if pyaudio is None:
            return []
        p = None
        try:
            p = pyaudio.PyAudio()
            return self._collect_devices_from_pa(p)
        except Exception as exc:
            log.warning("Failed listing audio devices: %s", exc)
            return list(self._cached_devices)
        finally:
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass

    def _pick_device(self, p) -> dict:
        with self._lock:
            idx = self.device_index
        if idx is not None:
            try:
                return p.get_device_info_by_index(idx)
            except Exception:
                pass
        wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
        if not default_speakers.get("isLoopbackDevice", False):
            for lb in p.get_loopback_device_info_generator():
                if default_speakers["name"] in lb["name"]:
                    return lb
            for lb in p.get_loopback_device_info_generator():
                return lb
        return default_speakers

    def _pa_worker_loop(self) -> None:
        while not self._shutdown:
            try:
                cmd, evt, holder = self._cmd_q.get(timeout=0.5)
            except queue.Empty:
                continue

            if cmd == "shutdown":
                if evt is not None:
                    evt.set()
                break
            elif cmd == "list":
                res = self._enumerate_on_pa_thread()
                if holder is not None:
                    holder["res"] = list(res)
                if evt is not None:
                    evt.set()
                requeue = []
                while not self._cmd_q.empty():
                    try:
                        nxt = self._cmd_q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt[0] == "list":
                        if nxt[2] is not None:
                            nxt[2]["res"] = list(res)
                        if nxt[1] is not None:
                            nxt[1].set()
                    else:
                        requeue.append(nxt)
                for item in requeue:
                    self._cmd_q.put(item)
            elif cmd == "stop":
                if evt is not None:
                    evt.set()
            elif cmd == "start":
                if self._running and not self._shutdown:
                    self._run_active_stream()

    def _run_active_stream(self) -> None:
        if pyaudio is None:
            with self._lock:
                self.last_error = "PyAudioWPatch не установлен"
                self.yandex.configure(self.yandex.mode, False)
                self._running = False
            return

        while self._running and not self._shutdown:
            p = None
            stream = None
            pcm_buf: Deque[bytes] = collections.deque(maxlen=6)
            buf_lock = threading.Lock()
            data_evt = threading.Event()
            pending_stop_events: List[threading.Event] = []
            stop_this_stream = False

            try:
                p = pyaudio.PyAudio()
                self._collect_devices_from_pa(p)
                dev = self._pick_device(p)
                is_lb = bool(dev.get("isLoopbackDevice", False))
                dev_label = _clean_device_label(str(dev["name"]), is_lb)
                channels = max(1, min(2, int(dev["maxInputChannels"])))
                rate = int(dev["defaultSampleRate"])
                chunk = max(128, round(rate * 512 / 48000))
                dsp = AudioDspProcessor(sample_rate=rate)
                initial_winmm = _winmm_default_output_prefix()

                with self._lock:
                    self._active_device_name = dev_label
                    self.last_error = ""

                def pa_callback(in_data, _frame_count, _time_info, _status_flags):
                    if not self._running:
                        return (None, pyaudio.paComplete)
                    if in_data:
                        with buf_lock:
                            pcm_buf.append(in_data)
                        data_evt.set()
                    return (None, pyaudio.paContinue)

                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    frames_per_buffer=chunk,
                    input=True,
                    input_device_index=int(dev["index"]),
                    stream_callback=pa_callback,
                )
                stream.start_stream()

                delay_q = collections.deque(maxlen=40)
                last_emit = 0.0
                last_dev_check = time.monotonic()
                reopen_needed = False

                while self._running and not self._shutdown:
                    while not self._cmd_q.empty():
                        try:
                            c, ev, h = self._cmd_q.get_nowait()
                        except queue.Empty:
                            break
                        if c == "list":
                            if h is not None:
                                h["res"] = list(self._cached_devices)
                            if ev is not None:
                                ev.set()
                        elif c in ("stop", "shutdown"):
                            stop_this_stream = True
                            if ev is not None:
                                pending_stop_events.append(ev)
                            break
                        elif c == "start":
                            reopen_needed = True
                            break

                    if not self._running or self._shutdown or stop_this_stream or reopen_needed:
                        break

                    got_data = data_evt.wait(timeout=0.04)
                    data_evt.clear()
                    chunks_raw: List[bytes] = []
                    if got_data:
                        with buf_lock:
                            while pcm_buf:
                                chunks_raw.append(pcm_buf.popleft())

                    with self._lock:
                        gains = self.band_gains
                        ride_gain, crash_gain = self.ride_gain, self.crash_gain
                        kick_gain, snare_gain, hat_gain = self.kick_gain, self.snare_gain, self.hat_gain
                        sub_kick, solo_band = self.sub_kick, self.solo_band
                        adaptive, quiet, neural = self.adaptive_percussion, self.quiet_percussion, self.neural_cymbals
                        sens = self.sensitivity
                        smooth = self.smoothing
                        floor = self.min_floor
                        pal_id = self.palette_id
                        cb_hex, cm_hex, ch_hex = self.custom_bass, self.custom_mid, self.custom_high
                        auto_mode = self.device_index is None
                        react_mode = self.reaction_mode
                        delay_s = self.delay_ms / 1000.0
                        sil_ret = self.silence_return
                        sil_col = self.silence_color
                        use_pal = self.use_palette_colors

                    now = time.monotonic()

                    track = self.yandex.active()
                    if track:
                        if track.get("colors"):
                            pal_id, use_pal = "custom", True
                            cb_hex, cm_hex, ch_hex = track["colors"]
                        if self.yandex.mode == "auto":
                            react_mode = self.yandex.pins.get(track["key"], self.yandex.analysis.style)
                            smooth = self.yandex.analysis.smoothing

                    # Preserve every onset even when callbacks arrive in a batch.
                    for index, raw_b in enumerate(chunks_raw or [b""]):
                        if raw_b:
                            samples = np.frombuffer(raw_b, dtype=np.int16).astype(np.float32) / 32768.0
                            if channels > 1:
                                samples = samples.reshape(-1, channels).mean(axis=1)
                            dsp.push_mono_samples(samples)
                        timestamp = now - max(0, len(chunks_raw) - index - 1) * chunk / rate
                        (r, g, b), telem = dsp.step(
                            has_audio=bool(raw_b), now=timestamp,
                            react_mode=react_mode, palette_id=pal_id,
                            custom_bass=cb_hex, custom_mid=cm_hex, custom_high=ch_hex,
                            sensitivity=sens, smoothing=smooth, min_floor=floor,
                            silence_return=sil_ret, silence_color=sil_col,
                            use_palette_colors=use_pal, device_label=dev_label,
                            band_gains=gains, kick_gain=kick_gain, snare_gain=snare_gain,
                            hat_gain=hat_gain, ride_gain=ride_gain, crash_gain=crash_gain,
                            sub_kick=sub_kick, solo_band=solo_band,
                            adaptive_percussion=adaptive, quiet_percussion=quiet, neural_cymbals=neural,
                        )
                        if track:
                            self.yandex.analysis.step(timestamp, telem["bass"], telem["sub"], telem["mid"],
                                                      telem["high"], telem["kick"] == 1, telem["snare"] == 1,
                                                      telem["drop"])

                    with self._lock:
                        self.telemetry = telem

                    if now - last_emit >= 0.018:
                        last_emit = now
                        frame = (r, g, b), telem, solo_band >= 0
                        if delay_s > 0.005:
                            delay_q.append((now + delay_s, frame))
                            frame = None
                            while delay_q and delay_q[0][0] <= now:
                                _, frame = delay_q.popleft()
                        else:
                            delay_q.clear()
                        if frame is not None:
                            try:
                                if self._on_frame:
                                    self._on_frame(*frame)
                                else:
                                    self._on_rgb(*frame[0])
                            except Exception:
                                log.exception("Audio frame output failed")

                    if auto_mode and (now - last_dev_check) >= 1.5:
                        last_dev_check = now
                        cur_winmm = _winmm_default_output_prefix()
                        if cur_winmm and initial_winmm and cur_winmm != initial_winmm:
                            log.info("Windows output switched (%s -> %s), reopening loopback", initial_winmm, cur_winmm)
                            break

            except Exception as exc:
                log.warning("Audio stream error: %s", exc)
                with self._lock:
                    self.last_error = f"Ошибка звука: {exc}"
                time.sleep(0.8)
            finally:
                if stream is not None:
                    try:
                        if stream.is_active():
                            stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                if p is not None:
                    try:
                        p.terminate()
                    except Exception:
                        pass
                for ev in pending_stop_events:
                    ev.set()
            if stop_this_stream:
                break
