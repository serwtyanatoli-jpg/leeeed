"""Studio-grade crash-proof Windows WASAPI Loopback audio visualizer for leeeed 4.1.
Features:
- Single dedicated PortAudio thread + 512-sample (10.6 ms) low-latency callback
- 2048-sample sliding Hann FFT ring buffer (23.4 Hz resolution for crisp sub-bass kicks)
- Volume-invariant Spectral Flux Kick (35-115 Hz), Snare/Clap, Hi-Hat, and Drop/Build-up detectors
- 12 studio lighting modes (kick_only, kick_snare, bass_punch, sub_808, kick_invert, drop_rush,
  beat_cycle, freq_flow, vocal_spark, party_strobe, spectrum_hue, energy_glow)
- 10 curated music palettes + custom 3-band palette
- Bluetooth speaker delay compensation (0..250 ms timestamped output ring buffer)
- Direct digital capture from any Windows output (BT speakers, USB DAC, HDMI, headphones) without mic!
"""
from __future__ import annotations

import collections
import colorsys
import ctypes
import logging
import queue
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Tuple

import numpy as np

from .effects import hex_to_rgb, lerp_rgb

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

BAND_EDGES = [
    26, 48, 76, 115, 170, 250, 370, 540,
    800, 1180, 1720, 2500, 3600, 5200, 7400, 10400, 14800,
]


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
        self.sample_rate = int(sample_rate)
        self.fft_size = int(fft_size)
        self.ring = np.zeros(self.fft_size, dtype=np.float32)
        self.window = np.hanning(self.fft_size).astype(np.float32)
        freqs = np.fft.rfftfreq(self.fft_size, d=1.0 / float(self.sample_rate))
        self.freqs = freqs

        # Precision frequency bands for instrument isolation
        self.sub808_mask = (freqs >= 24) & (freqs < 92)
        self.kick_mask = (freqs >= 35) & (freqs < 118)
        self.bass_mask = (freqs >= 28) & (freqs < 190)
        self.snare_snap_mask = (freqs >= 1700) & (freqs < 5500)
        self.vocal_mask = (freqs >= 280) & (freqs < 2600)
        self.mid_mask = (freqs >= 190) & (freqs < 2000)
        self.high_mask = (freqs >= 2000) & (freqs < 12000)
        self.hat_mask = (freqs >= 6000) & (freqs < 14500)
        self.band_masks = [(freqs >= BAND_EDGES[i]) & (freqs < BAND_EDGES[i + 1]) for i in range(16)]
        self.spec_freqs_norm = np.clip((freqs - 60.0) / 5500.0, 0.0, 1.0)

        # Adaptive gain peaks (fast-adapting AGC so quiet volume works just as well as 100%)
        self.peak_bass = 0.04
        self.peak_kick = 0.04
        self.peak_sub808 = 0.04
        self.peak_mid = 0.035
        self.peak_vocal = 0.035
        self.peak_high = 0.022
        self.peak_snare = 0.022
        self.peak_hat = 0.015
        self.band_peaks = np.full(16, 0.028, dtype=np.float32)

        # Smoothed envelopes
        self.sm_bands = np.zeros(16, dtype=np.float32)
        self.sm_bass = 0.0
        self.sm_sub808 = 0.0
        self.sm_mid = 0.0
        self.sm_vocal = 0.0
        self.sm_high = 0.0

        # Volume-invariant spectral flux histories
        self.prev_kick_norm = np.zeros(max(1, int(np.sum(self.kick_mask))), dtype=np.float32)
        self.prev_snare_norm = np.zeros(max(1, int(np.sum(self.snare_snap_mask))), dtype=np.float32)
        self.prev_hat_norm = np.zeros(max(1, int(np.sum(self.hat_mask))), dtype=np.float32)
        self.kick_flux_hist: Deque[float] = collections.deque([0.0] * 28, maxlen=28)
        self.snare_flux_hist: Deque[float] = collections.deque([0.0] * 28, maxlen=28)
        self.hat_flux_hist: Deque[float] = collections.deque([0.0] * 20, maxlen=20)

        # Onset flash states & counters
        self.beat_idx = 0
        self.snare_idx = 0
        self.last_kick_ts = -10.0
        self.last_snare_ts = -10.0
        self.kick_flash = 0.0
        self.snare_flash = 0.0
        self.hat_spark = 0.0
        self.beat_flash = 0.0

        # Drop / Energy build-up tracker
        self.e_fast = 0.0
        self.e_slow = 0.0
        self.drop_heat = 0.0

        self.cur_rgb = np.array([0.0, 0.0, 0.0], dtype=np.float32)
        self.last_sound_ts = 0.0

    def push_mono_samples(self, samples: np.ndarray) -> None:
        n_in = len(samples)
        if n_in >= self.fft_size:
            self.ring[:] = samples[-self.fft_size:]
        elif n_in > 0:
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
    ) -> Tuple[Tuple[int, int, int], Dict[str, object]]:
        if self.last_sound_ts == 0.0:
            self.last_sound_ts = now

        centroid_hue = 0.55
        kick_decay = 0.62 + smoothing * 0.30
        snare_decay = 0.56 + smoothing * 0.28

        if has_audio:
            spec = np.abs(np.fft.rfft(self.ring * self.window)) / (self.fft_size * 0.25)

            raw_b = float(np.sqrt(np.mean(spec[self.bass_mask] ** 2))) if np.any(self.bass_mask) else 0.0
            raw_k = float(np.sqrt(np.mean(spec[self.kick_mask] ** 2))) if np.any(self.kick_mask) else 0.0
            raw_808 = float(np.sqrt(np.mean(spec[self.sub808_mask] ** 2))) if np.any(self.sub808_mask) else 0.0
            raw_m = float(np.sqrt(np.mean(spec[self.mid_mask] ** 2))) if np.any(self.mid_mask) else 0.0
            raw_v = float(np.sqrt(np.mean(spec[self.vocal_mask] ** 2))) if np.any(self.vocal_mask) else 0.0
            raw_h = float(np.sqrt(np.mean(spec[self.high_mask] ** 2))) if np.any(self.high_mask) else 0.0
            raw_sn = float(np.sqrt(np.mean(spec[self.snare_snap_mask] ** 2))) if np.any(self.snare_snap_mask) else 0.0
            raw_ht = float(np.sqrt(np.mean(spec[self.hat_mask] ** 2))) if np.any(self.hat_mask) else 0.0

            # Fast-adapting AGC (recovers quickly on quiet verses & low Windows volume!)
            self.peak_bass = max(raw_b, self.peak_bass * 0.986, 0.004)
            self.peak_kick = max(raw_k, self.peak_kick * 0.988, 0.004)
            self.peak_sub808 = max(raw_808, self.peak_sub808 * 0.987, 0.004)
            self.peak_mid = max(raw_m, self.peak_mid * 0.986, 0.0035)
            self.peak_vocal = max(raw_v, self.peak_vocal * 0.986, 0.0035)
            self.peak_high = max(raw_h, self.peak_high * 0.986, 0.0025)
            self.peak_snare = max(raw_sn, self.peak_snare * 0.988, 0.0025)
            self.peak_hat = max(raw_ht, self.peak_hat * 0.986, 0.002)

            silent = (raw_b + raw_m + raw_h) < 0.0010
            nb = 0.0 if silent else min(1.0, (raw_b / self.peak_bass) * sensitivity)
            nk = 0.0 if silent else min(1.0, (raw_k / self.peak_kick) * sensitivity)
            n808 = 0.0 if silent else min(1.0, (raw_808 / self.peak_sub808) * sensitivity)
            nm = 0.0 if silent else min(1.0, (raw_m / self.peak_mid) * sensitivity)
            nv = 0.0 if silent else min(1.0, (raw_v / self.peak_vocal) * sensitivity)
            nh = 0.0 if silent else min(1.0, (raw_h / self.peak_high) * sensitivity)
            nsn = 0.0 if silent else min(1.0, (raw_sn / self.peak_snare) * sensitivity)
            nht = 0.0 if silent else min(1.0, (raw_ht / self.peak_hat) * sensitivity)

            # Sensitivity-scaled adaptive onset multiplier (higher sensitivity catches softer hits)
            thresh_mult = max(0.72, 1.48 - (sensitivity - 1.0) * 0.26)

            # 1. Volume-invariant KICK onset detector (35..118 Hz)
            kick_norm = spec[self.kick_mask] / max(self.peak_kick, 1e-4)
            kick_flux = float(np.mean(np.maximum(0.0, kick_norm - self.prev_kick_norm)))
            self.prev_kick_norm = kick_norm.copy()
            self.kick_flux_hist.append(kick_flux)
            kf_arr = np.fromiter(self.kick_flux_hist, dtype=np.float32)
            kf_mean = float(np.mean(kf_arr))
            kf_std = float(np.std(kf_arr))
            is_kick = (
                (not silent)
                and kick_flux > max(0.075, kf_mean + max(0.05, thresh_mult * kf_std))
                and nk > 0.24
                and (now - self.last_kick_ts) > 0.145
            )
            if is_kick:
                self.last_kick_ts = now
                self.beat_idx += 1
                self.kick_flash = 1.0
                self.beat_flash = 1.0
            else:
                self.kick_flash = max(0.0, self.kick_flash * kick_decay)
                self.beat_flash = max(0.0, self.beat_flash * 0.80)

            # 2. Volume-invariant SNARE / CLAP onset detector (1.7..5.5 kHz crack, non-kick)
            sn_norm = spec[self.snare_snap_mask] / max(self.peak_snare, 1e-4)
            sn_flux = float(np.mean(np.maximum(0.0, sn_norm - self.prev_snare_norm)))
            self.prev_snare_norm = sn_norm.copy()
            self.snare_flux_hist.append(sn_flux)
            sf_arr = np.fromiter(self.snare_flux_hist, dtype=np.float32)
            sf_mean = float(np.mean(sf_arr))
            sf_std = float(np.std(sf_arr))
            is_snare = (
                (not silent)
                and (not is_kick)
                and (now - self.last_kick_ts) > 0.045
                and sn_flux > max(0.085, sf_mean + max(0.055, thresh_mult * sf_std))
                and nsn > 0.28
                and (now - self.last_snare_ts) > 0.155
            )
            if is_snare:
                self.last_snare_ts = now
                self.snare_idx += 1
                self.snare_flash = 1.0
            else:
                self.snare_flash = max(0.0, self.snare_flash * snare_decay)

            # 3. Hi-Hat / Cymbal transient sparkle (6..14.5 kHz)
            ht_norm = spec[self.hat_mask] / max(self.peak_hat, 1e-4)
            ht_flux = float(np.mean(np.maximum(0.0, ht_norm - self.prev_hat_norm)))
            self.prev_hat_norm = ht_norm.copy()
            self.hat_flux_hist.append(ht_flux)
            hf_mean = float(np.mean(self.hat_flux_hist))
            if (not silent) and ht_flux > max(0.07, hf_mean * 1.45) and nht > 0.22:
                self.hat_spark = min(1.0, max(self.hat_spark, 0.65 + 0.35 * nht))
            else:
                self.hat_spark = max(0.0, self.hat_spark * 0.68)

            # 4. Drop / Energy Surge detector (fast energy vs ~2.5s rolling energy baseline)
            e_now = 0.45 * nb + 0.35 * nm + 0.20 * nh
            self.e_fast = self.e_fast * 0.86 + e_now * 0.14
            self.e_slow = self.e_slow * 0.992 + e_now * 0.008
            surge = max(0.0, min(1.0, (self.e_fast - self.e_slow * 1.08) * 3.2))
            if (not silent) and (surge > 0.25 or (is_kick and self.e_fast > 0.68)):
                self.drop_heat = min(1.0, max(self.drop_heat, surge, 0.85 if (is_kick and self.e_fast > 0.72) else 0.0))
            else:
                self.drop_heat = max(0.0, self.drop_heat * 0.985)

            # Spectral centroid for timbre hue mode
            spec_sum = float(np.sum(spec)) + 1e-6
            centroid_hue = float(np.sum(spec * self.spec_freqs_norm) / spec_sum)

            for bi, bm in enumerate(self.band_masks):
                val = float(np.sqrt(np.mean(spec[bm] ** 2))) if np.any(bm) else 0.0
                self.band_peaks[bi] = max(val, self.band_peaks[bi] * 0.986, 0.004)
                norm_b = 0.0 if silent else min(1.0, (val / self.band_peaks[bi]) * sensitivity)
                self.sm_bands[bi] = self.sm_bands[bi] * (smoothing * 0.65) + norm_b * (1.0 - smoothing * 0.65)
        else:
            nb = nm = nh = n808 = nv = 0.0
            self.sm_bands *= 0.82
            self.kick_flash = max(0.0, self.kick_flash * kick_decay)
            self.snare_flash = max(0.0, self.snare_flash * snare_decay)
            self.hat_spark = max(0.0, self.hat_spark * 0.68)
            self.beat_flash = max(0.0, self.beat_flash * 0.80)
            self.drop_heat = max(0.0, self.drop_heat * 0.96)

        # Fast attack, smooth decay envelopes for musical feel
        atk = 0.22
        dec = max(0.24, smoothing)
        self.sm_bass = self.sm_bass * (atk if nb > self.sm_bass else dec) + nb * (1.0 - (atk if nb > self.sm_bass else dec))
        self.sm_sub808 = self.sm_sub808 * (0.18 if n808 > self.sm_sub808 else max(0.32, smoothing * 0.95)) + n808 * (1.0 - (0.18 if n808 > self.sm_sub808 else max(0.32, smoothing * 0.95)))
        self.sm_mid = self.sm_mid * (atk if nm > self.sm_mid else dec) + nm * (1.0 - (atk if nm > self.sm_mid else dec))
        self.sm_vocal = self.sm_vocal * (0.28 if nv > self.sm_vocal else max(0.36, smoothing)) + nv * (1.0 - (0.28 if nv > self.sm_vocal else max(0.36, smoothing)))
        self.sm_high = self.sm_high * (atk if nh > self.sm_high else dec) + nh * (1.0 - (atk if nh > self.sm_high else dec))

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

        if is_long_silence:
            sc = hex_to_rgb(silence_color)
            breath = 0.72 + 0.28 * float(np.sin(now * 1.05))
            amp = max(min_floor, 0.26) * breath
            tr, tg, tb = sc[0] * amp, sc[1] * amp, sc[2] * amp
        elif react_mode == "kick_only":
            # Pure Kick Drum Trigger (35-118 Hz): ignores vocals/hats, razor-sharp flash ONLY on kicks!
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
            col = lerp_rgb(mel_col, c_h, min(1.0, hs * 0.92))
            amp = max(min_floor, min(1.0, 0.16 + 0.64 * self.sm_vocal + 0.36 * hs))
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
            "bass": round(self.sm_bass, 3),
            "mid": round(self.sm_mid, 3),
            "high": round(self.sm_high, 3),
            "level": round(level, 3),
            "beat": round(self.beat_flash, 3),
            "kick": round(self.kick_flash, 3),
            "snare": round(self.snare_flash, 3),
            "hat": round(self.hat_spark, 3),
            "drop": round(self.drop_heat, 3),
            "bands": [round(float(x), 3) for x in self.sm_bands],
            "device": device_label,
        }
        return (r, g, b), telemetry


class AudioSyncEngine:
    """Single-thread PortAudio WASAPI Loopback studio visualizer with 10.6ms callback & BT delay sync."""

    def __init__(self, on_rgb: Callable[[int, int, int], None]):
        self._on_rgb = on_rgb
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

        self.last_error: str = ""
        self._active_device_name: str = ""
        self._cached_devices: List[dict] = []
        self.telemetry: Dict[str, object] = {
            "bass": 0.0,
            "mid": 0.0,
            "high": 0.0,
            "level": 0.0,
            "beat": 0.0,
            "kick": 0.0,
            "snare": 0.0,
            "hat": 0.0,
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
            self.last_error = ""
        self._cmd_q.put(("start", None, None))
        return self.get_config()

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self._running = False
            self.telemetry = {
                "bass": 0.0,
                "mid": 0.0,
                "high": 0.0,
                "level": 0.0,
                "beat": 0.0,
                "kick": 0.0,
                "snare": 0.0,
                "hat": 0.0,
                "drop": 0.0,
                "bands": [0.0] * 16,
                "device": self._active_device_name,
            }
        if was_running:
            done_evt = threading.Event()
            self._cmd_q.put(("stop", done_evt, None))
            done_evt.wait(timeout=1.5)

    def shutdown(self) -> None:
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
                chunk = 512      # ~10.6 ms low-latency hop!
                fft_size = 2048  # 23.4 Hz bin resolution for crisp kick/sub-bass!
                dsp = AudioDspProcessor(sample_rate=rate, fft_size=fft_size)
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

                delay_q: Deque[Tuple[float, int, int, int]] = collections.deque(maxlen=40)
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

                    if chunks_raw:
                        for raw_b in chunks_raw:
                            s = np.frombuffer(raw_b, dtype=np.int16).astype(np.float32) / 32768.0
                            if channels > 1:
                                s = s.reshape(-1, channels).mean(axis=1)
                            dsp.push_mono_samples(s)

                    (r, g, b), telem = dsp.step(
                        has_audio=bool(chunks_raw),
                        now=now,
                        react_mode=react_mode,
                        palette_id=pal_id,
                        custom_bass=cb_hex,
                        custom_mid=cm_hex,
                        custom_high=ch_hex,
                        sensitivity=sens,
                        smoothing=smooth,
                        min_floor=floor,
                        silence_return=sil_ret,
                        silence_color=sil_col,
                        use_palette_colors=use_pal,
                        device_label=dev_label,
                    )

                    with self._lock:
                        self.telemetry = telem

                    if now - last_emit >= 0.018:
                        last_emit = now
                        if delay_s > 0.005:
                            delay_q.append((now + delay_s, r, g, b))
                            due = None
                            while delay_q and delay_q[0][0] <= now:
                                due = delay_q.popleft()
                            if due is not None:
                                try:
                                    self._on_rgb(due[1], due[2], due[3])
                                except Exception:
                                    pass
                        else:
                            delay_q.clear()
                            try:
                                self._on_rgb(r, g, b)
                            except Exception:
                                pass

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
