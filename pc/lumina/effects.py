"""Silky 50 FPS float32 OKLab, Catmull-Rom spline, and procedural effects engine for leeeed 3.0."""
from __future__ import annotations

import colorsys
import ctypes
import math
import random
import threading
import time
from typing import Callable, List, Optional, Tuple

RGB = Tuple[int, int, int]
RGBF = Tuple[float, float, float]
OKLab = Tuple[float, float, float]


def _win_timer_begin() -> bool:
    try:
        return ctypes.windll.winmm.timeBeginPeriod(1) == 0
    except Exception:
        return False


def _win_timer_end() -> None:
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass


def hex_to_rgb(hex_color: str) -> RGB:
    h = (hex_color or "#ffffff").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (255, 255, 255)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def hex_to_rgbf(hex_color: str) -> RGBF:
    r, g, b = hex_to_rgb(hex_color)
    return (r / 255.0, g / 255.0, b / 255.0)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def rgbf_to_rgb(c: RGBF) -> RGB:
    return (
        max(0, min(255, int(round(c[0] * 255.0)))),
        max(0, min(255, int(round(c[1] * 255.0)))),
        max(0, min(255, int(round(c[2] * 255.0)))),
    )


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def rgbf_to_oklab(c: RGBF) -> OKLab:
    r = _srgb_to_linear(c[0])
    g = _srgb_to_linear(c[1])
    b = _srgb_to_linear(c[2])
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_ = _cbrt(l)
    m_ = _cbrt(m)
    s_ = _cbrt(s)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def oklab_to_rgbf(lab: OKLab) -> RGBF:
    L, a, b = lab
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l = l_ * l_ * l_
    m = m_ * m_ * m_
    s = s_ * s_ * s_
    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return (_linear_to_srgb(r), _linear_to_srgb(g), _linear_to_srgb(bl))


def lerp_oklab_rgbf(c1: RGBF, c2: RGBF, t: float) -> RGBF:
    """Physically linear-light optical RGB interpolation (constant photon luminance, zero washout)."""
    t = max(0.0, min(1.0, t))
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    r1, g1, b1 = _srgb_to_linear(c1[0]), _srgb_to_linear(c1[1]), _srgb_to_linear(c1[2])
    r2, g2, b2 = _srgb_to_linear(c2[0]), _srgb_to_linear(c2[1]), _srgb_to_linear(c2[2])
    return (
        _linear_to_srgb(lerp(r1, r2, t)),
        _linear_to_srgb(lerp(g1, g2, t)),
        _linear_to_srgb(lerp(b1, b2, t)),
    )


def _rgbf_to_lin(c: RGBF) -> RGBF:
    return (_srgb_to_linear(c[0]), _srgb_to_linear(c[1]), _srgb_to_linear(c[2]))


def catmull_rom_linear_rgbf(p0: RGBF, p1: RGBF, p2: RGBF, p3: RGBF, u: float) -> RGBF:
    """C1-continuous cyclic Catmull-Rom spline in linear light for liquid non-stop LED gradients."""
    u = max(0.0, min(1.0, u))
    u2 = u * u
    u3 = u2 * u
    l0, l1, l2, l3 = _rgbf_to_lin(p0), _rgbf_to_lin(p1), _rgbf_to_lin(p2), _rgbf_to_lin(p3)
    out = []
    for k in range(3):
        v = 0.5 * (
            2.0 * l1[k]
            + (-l0[k] + l2[k]) * u
            + (2.0 * l0[k] - 5.0 * l1[k] + 4.0 * l2[k] - l3[k]) * u2
            + (-l0[k] + 3.0 * l1[k] - 3.0 * l2[k] + l3[k]) * u3
        )
        out.append(_linear_to_srgb(max(0.0, min(1.0, v))))
    return (out[0], out[1], out[2])


def lerp_rgb(c1: RGB, c2: RGB, t: float) -> RGB:
    """Perceptually smooth integer RGB lerp (backed by OKLab)."""
    f = lerp_oklab_rgbf((c1[0] / 255.0, c1[1] / 255.0, c1[2] / 255.0), (c2[0] / 255.0, c2[1] / 255.0, c2[2] / 255.0), t)
    return rgbf_to_rgb(f)


def sample_palette_rgbf(palette: List[RGBF], pos: float) -> RGBF:
    if not palette:
        return (1.0, 1.0, 1.0)
    n = len(palette)
    if n == 1:
        return palette[0]
    pos = pos % 1.0
    scaled = pos * n
    idx = int(math.floor(scaled)) % n
    frac = scaled - math.floor(scaled)
    if n >= 3:
        return catmull_rom_linear_rgbf(
            palette[(idx - 1) % n],
            palette[idx],
            palette[(idx + 1) % n],
            palette[(idx + 2) % n],
            frac,
        )
    smooth = 0.5 - 0.5 * math.cos(frac * math.pi)
    return lerp_oklab_rgbf(palette[idx], palette[(idx + 1) % n], smooth)


def evaluate_timeline_float(scene: dict, elapsed: float) -> RGBF:
    steps = scene.get("steps") or []
    n = len(steps)
    if n == 0:
        return (1.0, 1.0, 1.0)
    if n == 1:
        return hex_to_rgbf(steps[0].get("color", "#ffffff"))

    speed = max(0.05, float(scene.get("speed", 1.0)))
    durations = [max(0.08, float(s.get("duration", 1.5))) / speed for s in steps]
    total = sum(durations)
    t = elapsed % total

    acc = 0.0
    idx = 0
    local_t = 0.0
    for i, d in enumerate(durations):
        if t < acc + d or i == n - 1:
            idx = i
            local_t = (t - acc) / d
            break
        acc += d

    cur = steps[idx]
    nxt = steps[(idx + 1) % n]
    c1 = hex_to_rgbf(cur.get("color", "#ffffff"))
    c2 = hex_to_rgbf(nxt.get("color", "#ffffff"))
    trans = cur.get("transition", "flow")

    if trans == "step":
        return c1
    if trans == "flow":
        if n >= 3:
            p0 = hex_to_rgbf(steps[(idx - 1) % n].get("color", "#ffffff"))
            p3 = hex_to_rgbf(steps[(idx + 2) % n].get("color", "#ffffff"))
            return catmull_rom_linear_rgbf(p0, c1, c2, p3, local_t)
        s = 0.5 - 0.5 * math.cos(local_t * math.pi)
        return lerp_oklab_rgbf(c1, c2, s)
    if trans == "linear":
        return lerp_oklab_rgbf(c1, c2, local_t)
    if trans == "ease":
        e = 4 * local_t ** 3 if local_t < 0.5 else 1 - ((-2 * local_t + 2) ** 3) / 2
        return lerp_oklab_rgbf(c1, c2, e)
    if trans == "pulse":
        if local_t < 0.5:
            k = 0.5 - 0.5 * math.cos((1.0 - local_t * 2.0) * math.pi)
            return (c1[0] * k, c1[1] * k, c1[2] * k)
        k = 0.5 - 0.5 * math.cos(((local_t - 0.5) * 2.0) * math.pi)
        return (c2[0] * k, c2[1] * k, c2[2] * k)

    # "smooth": cosine interpolation in OKLab
    s = 0.5 - 0.5 * math.cos(local_t * math.pi)
    return lerp_oklab_rgbf(c1, c2, s)


def evaluate_timeline(scene: dict, elapsed: float) -> RGB:
    return rgbf_to_rgb(evaluate_timeline_float(scene, elapsed))


class ProceduralState:
    def __init__(self) -> None:
        self.fire_level: float = 0.65
        self.fire_target: float = 0.7
        self.fire_next: float = 0.0
        self.storm_flash: float = 0.0
        self.storm_next: float = 1.5
        self.sparkle_val: float = 0.0
        self.sparkle_next: float = 0.4


def evaluate_generator_float(scene: dict, elapsed: float, dt: float, st: ProceduralState) -> RGBF:
    engine = scene.get("engine", "rainbow")
    speed = max(0.05, float(scene.get("speed", 1.0)))
    intensity = max(0.05, min(1.0, float(scene.get("intensity", 0.8))))
    palette_hex = scene.get("palette") or ["#ff0022", "#0048ff"]
    palette = [hex_to_rgbf(c) for c in palette_hex]
    t = elapsed * speed

    if engine == "rainbow":
        hue = (t * 0.065) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 0.92 * intensity + 0.08, 1.0)
        return (r, g, b)

    if engine == "aurora":
        w1 = 0.5 + 0.5 * math.sin(t * 0.32)
        w2 = 0.5 + 0.5 * math.sin(t * 0.19 + 1.7)
        pos = (w1 * 0.65 + w2 * 0.35 + t * 0.022) % 1.0
        base = sample_palette_rgbf(palette, pos)
        shimmer = 0.76 + 0.24 * (0.5 + 0.5 * math.sin(t * 0.95 + math.sin(t * 0.41)))
        k = lerp(1.0, shimmer, intensity)
        return (base[0] * k, base[1] * k, base[2] * k)

    if engine == "lava":
        # Ultra-hypnotic organic lava-lamp drift using multi-harmonic waves
        pos = (0.5 + 0.28 * math.sin(t * 0.23) + 0.22 * math.sin(t * 0.14 + 2.1) + t * 0.018) % 1.0
        base = sample_palette_rgbf(palette, pos)
        swell = 0.78 + 0.22 * (0.5 + 0.5 * math.sin(t * 0.48 + 0.7))
        k = lerp(1.0, swell, intensity)
        return (base[0] * k, base[1] * k, base[2] * k)

    if engine == "ocean":
        # Deep rolling wave cadence
        wave = (0.5 + 0.5 * math.sin(t * 0.42 + 0.4 * math.sin(t * 0.18)))
        pos = (wave * 0.75 + t * 0.015) % 1.0
        base = sample_palette_rgbf(palette, pos)
        crest = 0.72 + 0.28 * (wave ** 1.6)
        k = lerp(1.0, crest, intensity)
        return (base[0] * k, base[1] * k, base[2] * k)

    if engine == "fire":
        if elapsed >= st.fire_next:
            st.fire_target = random.uniform(0.36, 1.0)
            st.fire_next = elapsed + random.uniform(0.06, 0.24) / speed
        st.fire_level += (st.fire_target - st.fire_level) * min(1.0, dt * 10.0 * speed)
        flicker = st.fire_level + 0.07 * math.sin(t * 11.0) * intensity
        flicker = max(0.20, min(1.0, flicker))
        c = sample_palette_rgbf(palette, max(0.0, min(0.999, flicker * 0.9)))
        k = lerp(0.55, 1.0, flicker)
        return (c[0] * k, c[1] * k, c[2] * k)

    if engine == "candle":
        wave = (
            0.55 * math.sin(t * 2.9)
            + 0.30 * math.sin(t * 6.8 + 1.1)
            + 0.15 * math.sin(t * 14.3 + 2.3)
        )
        k = max(0.48, min(1.0, 0.84 + 0.16 * wave * intensity))
        c = lerp_oklab_rgbf(palette[0], palette[-1], 0.5 + 0.5 * wave)
        return (c[0] * k, c[1] * k, c[2] * k)

    if engine == "storm":
        if elapsed >= st.storm_next:
            st.storm_flash = random.uniform(0.75, 1.0)
            if random.random() < 0.45:
                st.storm_next = elapsed + random.uniform(0.10, 0.26)
            else:
                st.storm_next = elapsed + random.uniform(1.4, 5.0) / speed
        st.storm_flash = max(0.0, st.storm_flash - dt * 6.0)
        bg_pos = 0.5 + 0.5 * math.sin(t * 0.28)
        c_bg = lerp_oklab_rgbf(palette[0], palette[min(1, len(palette) - 1)], bg_pos)
        c_bolt = palette[-1] if len(palette) >= 3 else (0.88, 0.94, 1.0)
        flash = (st.storm_flash ** 1.5) * intensity
        return lerp_oklab_rgbf(c_bg, c_bolt, flash)

    if engine == "breathe":
        phase = (t / 8.0) % 1.0
        breath = (0.5 - 0.5 * math.cos(phase * 2.0 * math.pi)) ** 1.35
        cycle_idx = int(t // 8.0)
        c = palette[cycle_idx % len(palette)]
        min_l = lerp(0.38, 0.08, intensity)
        k = lerp(min_l, 1.0, breath)
        return (c[0] * k, c[1] * k, c[2] * k)

    if engine == "heartbeat":
        # Realistic double cardiac beat (lub-dub ... pause) at ~64 BPM
        cycle = (t * 0.92) % 1.0
        b1 = math.exp(-((cycle - 0.14) / 0.042) ** 2)
        b2 = 0.72 * math.exp(-((cycle - 0.30) / 0.055) ** 2)
        pulse = max(0.0, min(1.0, (b1 + b2) * intensity))
        c_bg = palette[0]
        c_hi = palette[-1] if len(palette) >= 2 else (1.0, 0.04, 0.22)
        return lerp_oklab_rgbf(c_bg, c_hi, pulse)

    if engine == "sparkle":
        if elapsed >= st.sparkle_next:
            st.sparkle_val = random.uniform(0.55, 1.0)
            st.sparkle_next = elapsed + random.uniform(0.18, 0.80) / speed
        st.sparkle_val = max(0.0, st.sparkle_val - dt * 4.5)
        c_base = sample_palette_rgbf(palette[: max(1, len(palette) - 1)], (t * 0.07) % 1.0)
        c_spark = palette[-1]
        return lerp_oklab_rgbf(c_base, c_spark, st.sparkle_val * intensity)

    return sample_palette_rgbf(palette, (t * 0.09) % 1.0)


def evaluate_generator(scene: dict, elapsed: float, dt: float, st: ProceduralState) -> RGB:
    return rgbf_to_rgb(evaluate_generator_float(scene, elapsed, dt, st))


def kelvin_to_rgbf(kelvin: int) -> RGBF:
    temp = max(1000, min(12000, kelvin)) / 100.0
    if temp <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(max(1.0, temp)) - 161.1195681661
        b = 0.0 if temp <= 19 else 138.5177312231 * math.log(temp - 10.0) - 305.0447927307
    else:
        r = 329.698727446 * ((temp - 60.0) ** -0.1332047592)
        g = 288.1221695283 * ((temp - 60.0) ** -0.0755148492)
        b = 255.0
    return (
        max(0.0, min(1.0, r / 255.0)),
        max(0.0, min(1.0, g / 255.0)),
        max(0.0, min(1.0, b / 255.0)),
    )


def kelvin_to_rgb(kelvin: int) -> RGB:
    return rgbf_to_rgb(kelvin_to_rgbf(kelvin))


class EffectRunner:
    """Runs active software scene at drift-free 50 FPS (1ms Windows timer) with OKLab float32 precision."""

    def __init__(self, on_rgb_float: Callable[[float, float, float], None], fps: float = 50.0):
        self._on_rgb_float = on_rgb_float
        self._fps = fps
        self._lock = threading.Lock()
        self._scene: Optional[dict] = None
        self._running = False
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = ProceduralState()
        self._speed_override: Optional[float] = None
        self._start_ts: float = 0.0

    def start(self, scene: dict, speed_override: Optional[float] = None) -> None:
        with self._lock:
            self._scene = dict(scene)
            self._speed_override = speed_override
            self._state = ProceduralState()
            self._start_ts = time.perf_counter()
            if self._running:
                return
            self._running = True
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._loop, name="LeeeedEffects", daemon=True)
            self._thread.start()

    def update_scene(self, scene: dict) -> None:
        with self._lock:
            self._scene = dict(scene)

    def set_speed(self, speed: float) -> None:
        with self._lock:
            self._speed_override = max(0.05, min(5.0, float(speed)))

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._scene = None
            self._stop_evt.set()

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _loop(self) -> None:
        timer_ok = _win_timer_begin()
        try:
            interval = 1.0 / self._fps
            last_ts = time.perf_counter()
            next_tick = last_ts
            while not self._stop_evt.is_set():
                now = time.perf_counter()
                dt = max(0.001, min(0.2, now - last_ts))
                last_ts = now

                with self._lock:
                    if not self._running or self._scene is None:
                        break
                    scene = self._scene
                    if self._speed_override is not None:
                        scene = {**scene, "speed": self._speed_override}
                    elapsed = now - self._start_ts
                    st = self._state

                if scene.get("type") == "generator":
                    r_f, g_f, b_f = evaluate_generator_float(scene, elapsed, dt, st)
                else:
                    r_f, g_f, b_f = evaluate_timeline_float(scene, elapsed)

                try:
                    self._on_rgb_float(r_f, g_f, b_f)
                except Exception:
                    pass

                next_tick += interval
                sleep_for = next_tick - time.perf_counter()
                if sleep_for < -interval * 2:
                    next_tick = time.perf_counter()
                elif sleep_for > 0:
                    self._stop_evt.wait(sleep_for)
        finally:
            if timer_ok:
                _win_timer_end()
