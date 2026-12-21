"""Smart PC Studio 4.0 engines:
- PcTelemetryEngine (NVML GPU temp/load + Win32 CPU load -> 50 FPS thermal glow)
- ReactiveInputEngine (Keyboard & Mouse reactive 50 FPS lighting, zero key logging)
- LiveWeatherEngine (Open-Meteo live city weather & sunrise/sunset atmospheric lighting)
- SmartPcWatcher (Telegram/Discord/Steam/WhatsApp light alerts, Idle Dim, Multi-App profiles)
- PomodoroManager (Focus 25 / Break 5 light-guided Pomodoro cycles)
"""
from __future__ import annotations

import colorsys
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import logging
import math
import random
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from .circadian import get_foreground_process_name
from .effects import _win_timer_begin, _win_timer_end, hex_to_rgbf, lerp_oklab_rgbf, rgb_to_hex, rgbf_to_rgb

log = logging.getLogger("leeeed.smart")

try:
    from pynput import keyboard as pynput_kb, mouse as pynput_mouse
except Exception:
    pynput_kb = None  # type: ignore[assignment]
    pynput_mouse = None  # type: ignore[assignment]


# ==================== WIN32 HELPERS (IDLE, FULLSCREEN, CPU, NVML, WINDOWS) ====================

class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def get_idle_seconds() -> float:
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
            return elapsed_ms / 1000.0
    except Exception:
        pass
    return 0.0


def is_foreground_fullscreen() -> bool:
    """True when an active app (game/movie/YouTube) covers the entire monitor (ignores desktop/shell)."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls, 128)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False
        rect = wt.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        # Compare against monitor containing the window
        hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint32),
                ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT),
                ("dwFlags", ctypes.c_uint32),
            ]
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            m = mi.rcMonitor
            return (
                rect.left <= m.left + 4
                and rect.top <= m.top + 4
                and rect.right >= m.right - 4
                and rect.bottom >= m.bottom - 4
            )
    except Exception:
        pass
    return False


class _CpuLoadSampler:
    def __init__(self) -> None:
        self._prev: Optional[Tuple[int, int, int]] = None

    @staticmethod
    def _ft_to_int(ft: _FILETIME) -> int:
        return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

    def sample(self) -> float:
        try:
            idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return 0.0
            cur = (self._ft_to_int(idle), self._ft_to_int(kernel), self._ft_to_int(user))
            prev = self._prev
            self._prev = cur
            if prev is None:
                return 0.0
            d_idle = cur[0] - prev[0]
            d_kern = cur[1] - prev[1]
            d_user = cur[2] - prev[2]
            total = d_kern + d_user
            if total <= 0:
                return 0.0
            busy = max(0, total - d_idle)
            return max(0.0, min(100.0, (busy / total) * 100.0))
        except Exception:
            return 0.0


class _NvmlSampler:
    """Zero-subprocess NVIDIA GPU temperature & utilization reader via nvml.dll."""

    def __init__(self) -> None:
        self._nvml = None
        self._handle = None
        self.gpu_name: str = ""
        self._init()

    def _init(self) -> None:
        try:
            nv = ctypes.CDLL("nvml.dll")
            if nv.nvmlInit_v2() != 0:
                return
            handle = ctypes.c_void_p()
            if nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                return
            self._nvml = nv
            self._handle = handle
            buf = ctypes.create_string_buffer(96)
            if nv.nvmlDeviceGetName(handle, buf, 96) == 0:
                self.gpu_name = buf.value.decode("utf-8", errors="ignore").strip()
        except Exception:
            self._nvml = None
            self._handle = None

    @property
    def available(self) -> bool:
        return self._nvml is not None and self._handle is not None

    def sample(self) -> Tuple[Optional[int], Optional[int]]:
        if not self.available:
            return None, None
        temp_val: Optional[int] = None
        util_val: Optional[int] = None
        try:
            temp = ctypes.c_uint(0)
            if self._nvml.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(temp)) == 0:
                temp_val = int(temp.value)
            class _UTIL(ctypes.Structure):
                _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]
            u = _UTIL()
            if self._nvml.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(u)) == 0:
                util_val = int(u.gpu)
        except Exception:
            pass
        return temp_val, util_val


# ==================== 1. PC TELEMETRY GLOW (CPU / GPU THERMAL) ====================

class PcTelemetryEngine:
    """Maps real-time NVIDIA GPU temperature / GPU load / CPU load to a silky 50 FPS thermal gradient."""

    def __init__(self, on_rgb_float: Callable[[float, float, float], None]) -> None:
        self._on_rgb_float = on_rgb_float
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False

        self.metric: str = "gpu_temp"  # gpu_temp | gpu_load | cpu_load | auto
        self.cool_temp: float = 40.0
        self.hot_temp: float = 82.0
        self.pulse_hot: bool = True

        self._cpu = _CpuLoadSampler()
        self._nvml = _NvmlSampler()
        self.telemetry: dict = {
            "cpu_pct": 0.0,
            "gpu_temp": None,
            "gpu_pct": None,
            "gpu_name": self._nvml.gpu_name,
            "has_gpu": self._nvml.available,
            "level": 0.0,
            "hex": "#00d4ff",
        }

    def configure(self, **kwargs) -> dict:
        with self._lock:
            if "metric" in kwargs and kwargs["metric"] in ("gpu_temp", "gpu_load", "cpu_load", "auto"):
                self.metric = str(kwargs["metric"])
            if "cool_temp" in kwargs:
                self.cool_temp = max(25.0, min(65.0, float(kwargs["cool_temp"])))
            if "hot_temp" in kwargs:
                self.hot_temp = max(self.cool_temp + 10.0, min(100.0, float(kwargs["hot_temp"])))
            if "pulse_hot" in kwargs:
                self.pulse_hot = bool(kwargs["pulse_hot"])
        return self.get_config()

    def get_config(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "metric": self.metric,
                "cool_temp": self.cool_temp,
                "hot_temp": self.hot_temp,
                "pulse_hot": self.pulse_hot,
                "telemetry": dict(self.telemetry),
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def sample_once(self) -> dict:
        cpu = round(self._cpu.sample(), 1)
        g_temp, g_pct = self._nvml.sample()
        with self._lock:
            self.telemetry["cpu_pct"] = cpu
            self.telemetry["gpu_temp"] = g_temp
            self.telemetry["gpu_pct"] = g_pct
            self.telemetry["gpu_name"] = self._nvml.gpu_name
            self.telemetry["has_gpu"] = self._nvml.available
            return dict(self.telemetry)

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._loop, name="LeeeedPcTelemetry", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)
        self._thread = None

    @staticmethod
    def _thermal_color(level: float) -> Tuple[float, float, float]:
        # 0.0 -> icy cyan, 0.35 -> emerald, 0.68 -> warm amber, 1.0 -> crimson
        stops = [
            (0.00, (0.00, 0.84, 1.00)),
            (0.35, (0.00, 0.90, 0.48)),
            (0.68, (1.00, 0.66, 0.05)),
            (1.00, (1.00, 0.06, 0.16)),
        ]
        lv = max(0.0, min(1.0, level))
        for i in range(len(stops) - 1):
            p0, c0 = stops[i]
            p1, c1 = stops[i + 1]
            if p0 <= lv <= p1:
                u = (lv - p0) / max(1e-4, p1 - p0)
                return lerp_oklab_rgbf(c0, c1, u)
        return stops[-1][1]

    def _loop(self) -> None:
        timer_ok = _win_timer_begin()
        self._cpu.sample()
        cur_rgb = (0.0, 0.84, 1.0)
        target_level = 0.0
        smooth_level = 0.0
        last_sample = 0.0
        t0 = time.perf_counter()
        try:
            next_t = t0
            interval = 1.0 / 50.0
            while not self._stop_evt.is_set():
                now = time.perf_counter()
                if now - last_sample >= 0.65:
                    last_sample = now
                    cpu = round(self._cpu.sample(), 1)
                    g_temp, g_pct = self._nvml.sample()
                    with self._lock:
                        metric = self.metric
                        cool_t = self.cool_temp
                        hot_t = self.hot_temp
                    if metric == "gpu_temp" and g_temp is not None:
                        target_level = max(0.0, min(1.0, (g_temp - cool_t) / max(1.0, hot_t - cool_t)))
                    elif metric == "gpu_load" and g_pct is not None:
                        target_level = max(0.0, min(1.0, g_pct / 100.0))
                    elif metric == "auto":
                        lv_cpu = cpu / 100.0
                        lv_gpu = ((g_temp - cool_t) / max(1.0, hot_t - cool_t)) if g_temp is not None else 0.0
                        target_level = max(0.0, min(1.0, max(lv_cpu, lv_gpu)))
                    else:
                        target_level = max(0.0, min(1.0, cpu / 100.0))

                    with self._lock:
                        self.telemetry["cpu_pct"] = cpu
                        self.telemetry["gpu_temp"] = g_temp
                        self.telemetry["gpu_pct"] = g_pct
                        self.telemetry["level"] = round(target_level, 3)

                smooth_level += (target_level - smooth_level) * 0.08
                base_rgb = self._thermal_color(smooth_level)
                with self._lock:
                    pulse_hot = self.pulse_hot
                if pulse_hot and smooth_level > 0.82:
                    # Gentle urgent breathing when GPU/CPU is running hot
                    p = 0.72 + 0.28 * (0.5 + 0.5 * math.sin((now - t0) * 5.2))
                    base_rgb = (base_rgb[0] * p, base_rgb[1] * p, base_rgb[2] * p)

                cur_rgb = lerp_oklab_rgbf(cur_rgb, base_rgb, 0.16)
                hx = rgb_to_hex(*rgbf_to_rgb(cur_rgb))
                with self._lock:
                    self.telemetry["hex"] = hx
                self._on_rgb_float(*cur_rgb)

                next_t += interval
                rem = next_t - time.perf_counter()
                if rem > 0:
                    self._stop_evt.wait(rem)
                elif rem < -0.06:
                    next_t = time.perf_counter()
        finally:
            if timer_ok:
                _win_timer_end()


# ==================== 2. REACTIVE KEYBOARD / MOUSE ENGINE ====================

class ReactiveInputEngine:
    """Turns keystrokes & mouse clicks into buttery 50 FPS light waves (zero key logging)."""

    def __init__(self, on_rgb_float: Callable[[float, float, float], None]) -> None:
        self._on_rgb_float = on_rgb_float
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._kb_listener = None
        self._mouse_listener = None
        self._running = False

        self.style: str = "neon_wave"  # neon_wave | cyber_pulse | gamer_hit
        self.base_color: str = "#161038"
        self.accent_color: str = "#00e5ff"
        self.sensitivity: float = 1.0
        self.decay: float = 0.88  # 0.78 (snappy) .. 0.96 (long glow)
        self.react_keyboard: bool = True
        self.react_mouse: bool = True

        self._energy: float = 0.0
        self._hue: float = 0.58
        self._hit_count: int = 0

    def configure(self, **kwargs) -> dict:
        with self._lock:
            if "style" in kwargs and kwargs["style"] in ("neon_wave", "cyber_pulse", "gamer_hit"):
                self.style = str(kwargs["style"])
            if "base_color" in kwargs and isinstance(kwargs["base_color"], str):
                self.base_color = kwargs["base_color"]
            if "accent_color" in kwargs and isinstance(kwargs["accent_color"], str):
                self.accent_color = kwargs["accent_color"]
            if "sensitivity" in kwargs:
                self.sensitivity = max(0.3, min(2.0, float(kwargs["sensitivity"])))
            if "decay" in kwargs:
                self.decay = max(0.75, min(0.96, float(kwargs["decay"])))
            if "react_keyboard" in kwargs:
                self.react_keyboard = bool(kwargs["react_keyboard"])
            if "react_mouse" in kwargs:
                self.react_mouse = bool(kwargs["react_mouse"])
        return self.get_config()

    def get_config(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "style": self.style,
                "base_color": self.base_color,
                "accent_color": self.accent_color,
                "sensitivity": self.sensitivity,
                "decay": self.decay,
                "react_keyboard": self.react_keyboard,
                "react_mouse": self.react_mouse,
                "hit_count": self._hit_count,
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _inject(self, strength: float, hue_step: float) -> None:
        with self._lock:
            self._energy = min(1.0, self._energy + strength * self.sensitivity)
            self._hue = (self._hue + hue_step) % 1.0
            self._hit_count += 1

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._energy = 0.25
            self._stop_evt.clear()
        if pynput_kb is not None:
            try:
                self._kb_listener = pynput_kb.Listener(
                    on_press=lambda _k: self._inject(0.42, 0.045) if self.react_keyboard else None
                )
                self._kb_listener.daemon = True
                self._kb_listener.start()
            except Exception as exc:
                log.warning("Reactive keyboard listener error: %s", exc)
        if pynput_mouse is not None:
            try:
                self._mouse_listener = pynput_mouse.Listener(
                    on_click=lambda _x, _y, _b, pressed: self._inject(0.68, 0.11) if (pressed and self.react_mouse) else None
                )
                self._mouse_listener.daemon = True
                self._mouse_listener.start()
            except Exception as exc:
                log.warning("Reactive mouse listener error: %s", exc)
        self._thread = threading.Thread(target=self._loop, name="LeeeedReactive", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_evt.set()
        for lst in (self._kb_listener, self._mouse_listener):
            if lst is not None:
                try:
                    lst.stop()
                except Exception:
                    pass
        self._kb_listener = None
        self._mouse_listener = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)
        self._thread = None

    def _loop(self) -> None:
        timer_ok = _win_timer_begin()
        cur_rgb = hex_to_rgbf(self.base_color)
        try:
            interval = 1.0 / 50.0
            next_t = time.perf_counter()
            while not self._stop_evt.is_set():
                with self._lock:
                    style = self.style
                    base_c = hex_to_rgbf(self.base_color)
                    acc_c = hex_to_rgbf(self.accent_color)
                    e = self._energy
                    self._energy *= self.decay
                    h = self._hue

                if style == "neon_wave":
                    neon = colorsys.hsv_to_rgb(h, 0.92, 0.28 + 0.72 * min(1.0, e))
                    target = lerp_oklab_rgbf(base_c, neon, min(1.0, 0.25 + e * 0.95))
                elif style == "gamer_hit":
                    hot = colorsys.hsv_to_rgb((0.97 - e * 0.14) % 1.0, 0.96, min(1.0, 0.14 + e * 0.95))
                    target = lerp_oklab_rgbf(base_c, hot, min(1.0, e * 1.15))
                else:
                    # cyber_pulse: calm base color -> vivid accent flash on key/click
                    target = lerp_oklab_rgbf(base_c, acc_c, min(1.0, e))

                cur_rgb = lerp_oklab_rgbf(cur_rgb, target, 0.32)
                self._on_rgb_float(*cur_rgb)

                next_t += interval
                rem = next_t - time.perf_counter()
                if rem > 0:
                    self._stop_evt.wait(rem)
                elif rem < -0.06:
                    next_t = time.perf_counter()
        finally:
            if timer_ok:
                _win_timer_end()


# ==================== 3. LIVE WEATHER ENGINE (OPEN-METEO, NO API KEY) ====================

_WMO_RU = {
    0: ("Ясно", "clear"),
    1: ("Преимущественно ясно", "clear"),
    2: ("Переменная облачность", "cloudy"),
    3: ("Пасмурно", "cloudy"),
    45: ("Туман", "fog"),
    48: ("Изморозь", "fog"),
    51: ("Лёгкая морось", "rain"),
    53: ("Морось", "rain"),
    55: ("Сильная морось", "rain"),
    61: ("Небольшой дождь", "rain"),
    63: ("Дождь", "rain"),
    65: ("Сильный ливень", "rain"),
    66: ("Ледяной дождь", "rain"),
    67: ("Сильный ледяной дождь", "rain"),
    71: ("Небольшой снег", "snow"),
    73: ("Снегопад", "snow"),
    75: ("Сильный снегопад", "snow"),
    77: ("Снежная крупа", "snow"),
    80: ("Ливневый дождь", "rain"),
    81: ("Сильный ливень", "rain"),
    82: ("Шквальный ливень", "rain"),
    85: ("Снежные заряды", "snow"),
    86: ("Метель", "snow"),
    95: ("Гроза", "storm"),
    96: ("Гроза с градом", "storm"),
    99: ("Сильная гроза с градом", "storm"),
}


class LiveWeatherEngine:
    """Fetches real city weather + astronomical sunrise/sunset via Open-Meteo (free, zero API key)."""

    def __init__(self, on_rgb_float: Callable[[float, float, float], None]) -> None:
        self._on_rgb_float = on_rgb_float
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False

        self.city: str = ""
        self.lat: Optional[float] = None
        self.lon: Optional[float] = None
        self.state: dict = {
            "city": "",
            "temp_c": None,
            "condition": "clear",
            "description": "Нажмите «Обновить погоду»",
            "is_day": True,
            "golden_hour": False,
            "sunrise": "",
            "sunset": "",
            "updated_at": "",
            "error": "",
        }
        self._last_fetch: float = 0.0

    def configure(self, city: Optional[str] = None) -> dict:
        if city is not None:
            clean = str(city).strip()
            with self._lock:
                if clean != self.city:
                    self.city = clean
                    self.lat = None
                    self.lon = None
                    self._last_fetch = 0.0
        return self.get_config()

    def get_config(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "city": self.city,
                "state": dict(self.state),
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @staticmethod
    def _http_json(url: str, timeout: float = 6.0) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "leeeed/4.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def refresh_now(self) -> dict:
        with self._lock:
            city_q = self.city
            lat, lon = self.lat, self.lon

        try:
            resolved_city = city_q
            if lat is None or lon is None:
                if city_q:
                    q = urllib.parse.quote(city_q)
                    geo = self._http_json(
                        f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=ru&format=json"
                    )
                    results = geo.get("results") or []
                    if not results:
                        raise RuntimeError(f"Город «{city_q}» не найден")
                    lat = float(results[0]["latitude"])
                    lon = float(results[0]["longitude"])
                    resolved_city = str(results[0].get("name") or city_q)
                else:
                    # Auto-detect approximate city by IP
                    ipinfo = self._http_json("http://ip-api.com/json/?lang=ru&fields=status,city,lat,lon")
                    if ipinfo.get("status") != "success":
                        raise RuntimeError("Укажите город вручную")
                    lat = float(ipinfo["lat"])
                    lon = float(ipinfo["lon"])
                    resolved_city = str(ipinfo.get("city") or "Ваш город")

            fc = self._http_json(
                f"https://api.open-meteo.com/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}"
                "&current=temperature_2m,weather_code,is_day,cloud_cover&daily=sunrise,sunset&timezone=auto&forecast_days=1"
            )
            cur = fc.get("current") or {}
            daily = fc.get("daily") or {}
            wcode = int(cur.get("weather_code", 0))
            desc, cond = _WMO_RU.get(wcode, ("Переменно", "cloudy"))
            is_day = bool(cur.get("is_day", 1))
            temp_c = cur.get("temperature_2m")
            sunrise_s = (daily.get("sunrise") or [""])[0]
            sunset_s = (daily.get("sunset") or [""])[0]

            golden = False
            try:
                now_local = datetime.datetime.now()
                for stamp in (sunrise_s, sunset_s):
                    if stamp and "T" in stamp:
                        dt = datetime.datetime.fromisoformat(stamp)
                        if abs((now_local - dt).total_seconds()) <= 45 * 60:
                            golden = True
            except Exception:
                pass

            with self._lock:
                self.lat = lat
                self.lon = lon
                self.city = resolved_city
                self._last_fetch = time.time()
                self.state = {
                    "city": resolved_city,
                    "temp_c": round(float(temp_c), 1) if temp_c is not None else None,
                    "condition": cond,
                    "description": desc,
                    "is_day": is_day,
                    "golden_hour": golden,
                    "sunrise": sunrise_s[-5:] if len(sunrise_s) >= 5 else "",
                    "sunset": sunset_s[-5:] if len(sunset_s) >= 5 else "",
                    "updated_at": datetime.datetime.now().strftime("%H:%M"),
                    "error": "",
                }
        except Exception as exc:
            log.warning("Weather refresh failed: %s", exc)
            with self._lock:
                self.state["error"] = str(exc)
        return self.get_config()

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._loop, name="LeeeedWeather", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _loop(self) -> None:
        timer_ok = _win_timer_begin()
        cur_rgb = (0.3, 0.5, 0.8)
        flash = 0.0
        next_flash = time.perf_counter() + 3.0
        t0 = time.perf_counter()

        # Async initial fetch if stale
        if time.time() - self._last_fetch > 600:
            threading.Thread(target=self.refresh_now, daemon=True).start()

        try:
            interval = 1.0 / 50.0
            next_t = time.perf_counter()
            while not self._stop_evt.is_set():
                if time.time() - self._last_fetch > 900:
                    self._last_fetch = time.time()
                    threading.Thread(target=self.refresh_now, daemon=True).start()

                now = time.perf_counter()
                t = now - t0
                with self._lock:
                    cond = self.state.get("condition", "clear")
                    is_day = bool(self.state.get("is_day", True))
                    golden = bool(self.state.get("golden_hour", False))

                wave = 0.5 + 0.5 * math.sin(t * 0.55)
                wave2 = 0.5 + 0.5 * math.sin(t * 1.15 + 1.4)

                if cond == "storm":
                    base = lerp_oklab_rgbf((0.03, 0.07, 0.24), (0.09, 0.18, 0.45), wave)
                    if now >= next_flash:
                        flash = 1.0
                        next_flash = now + random.uniform(2.5, 7.5)
                    flash *= 0.82
                    target = lerp_oklab_rgbf(base, (0.86, 0.94, 1.0), min(1.0, flash))
                elif cond == "rain":
                    base = lerp_oklab_rgbf((0.04, 0.14, 0.44), (0.06, 0.34, 0.68), wave)
                    if now >= next_flash:
                        flash = 0.55
                        next_flash = now + random.uniform(0.6, 2.2)
                    flash *= 0.88
                    target = lerp_oklab_rgbf(base, (0.25, 0.86, 1.0), flash)
                elif cond == "snow":
                    base = lerp_oklab_rgbf((0.45, 0.72, 1.0), (0.78, 0.90, 1.0), wave)
                    if now >= next_flash:
                        flash = 0.5
                        next_flash = now + random.uniform(0.5, 1.8)
                    flash *= 0.88
                    target = lerp_oklab_rgbf(base, (1.0, 1.0, 1.0), flash)
                elif golden:
                    target = lerp_oklab_rgbf((1.0, 0.36, 0.16), (1.0, 0.64, 0.32), wave)
                elif cond in ("cloudy", "fog"):
                    if is_day:
                        target = lerp_oklab_rgbf((0.68, 0.78, 0.92), (0.84, 0.88, 0.96), wave)
                    else:
                        target = lerp_oklab_rgbf((0.12, 0.16, 0.32), (0.20, 0.25, 0.42), wave)
                else:
                    # Clear sky
                    if is_day:
                        target = lerp_oklab_rgbf((1.0, 0.92, 0.78), (0.86, 0.95, 1.0), wave * 0.5 + wave2 * 0.5)
                    else:
                        target = lerp_oklab_rgbf((0.07, 0.05, 0.28), (0.18, 0.10, 0.48), wave)

                cur_rgb = lerp_oklab_rgbf(cur_rgb, target, 0.12)
                self._on_rgb_float(*cur_rgb)

                next_t += interval
                rem = next_t - time.perf_counter()
                if rem > 0:
                    self._stop_evt.wait(rem)
                elif rem < -0.06:
                    next_t = time.perf_counter()
        finally:
            if timer_ok:
                _win_timer_end()


# ==================== 4. POMODORO FOCUS LIGHT MANAGER ====================

class PomodoroManager:
    """Light-guided Pomodoro timer: Focus daylight -> 60s warm amber cue -> relaxing Ocean break."""

    def __init__(
        self,
        on_phase_color: Callable[[Tuple[float, float, float]], None],
        on_alert: Callable[[str, int], None],
    ) -> None:
        self._on_phase_color = on_phase_color
        self._on_alert = on_alert
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.work_min: int = 25
        self.break_min: int = 5
        self.total_cycles: int = 4

        self.running: bool = False
        self.paused: bool = False
        self.phase: str = "idle"  # idle | work | warning | break | done
        self.cycle: int = 1
        self.remaining_sec: int = 25 * 60
        self._phase_end_ts: float = 0.0

    def configure(self, work_min: int = 25, break_min: int = 5, cycles: int = 4) -> dict:
        with self._lock:
            self.work_min = max(1, min(90, int(work_min)))
            self.break_min = max(1, min(30, int(break_min)))
            self.total_cycles = max(1, min(12, int(cycles)))
            if not self.running:
                self.remaining_sec = self.work_min * 60
        return self.get_state()

    def start(self) -> dict:
        with self._lock:
            if self.paused and self.running:
                self.paused = False
                self._phase_end_ts = time.time() + self.remaining_sec
                return self.get_state()
            self.running = True
            self.paused = False
            self.cycle = 1
            self.phase = "work"
            self.remaining_sec = self.work_min * 60
            self._phase_end_ts = time.time() + self.remaining_sec
            self._stop_evt.clear()
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="LeeeedPomodoro", daemon=True)
                self._thread.start()
        return self.get_state()

    def pause(self) -> dict:
        with self._lock:
            if self.running and not self.paused:
                self.paused = True
                self.remaining_sec = max(1, int(round(self._phase_end_ts - time.time())))
            elif self.running and self.paused:
                self.paused = False
                self._phase_end_ts = time.time() + self.remaining_sec
        return self.get_state()

    def skip(self) -> dict:
        with self._lock:
            if self.running:
                self._phase_end_ts = time.time() - 1.0
        return self.get_state()

    def stop(self) -> dict:
        with self._lock:
            self.running = False
            self.paused = False
            self.phase = "idle"
            self.remaining_sec = self.work_min * 60
            self._stop_evt.set()
        return self.get_state()

    def get_state(self) -> dict:
        with self._lock:
            rem = self.remaining_sec
            if self.running and not self.paused:
                rem = max(0, int(round(self._phase_end_ts - time.time())))
            return {
                "running": self.running,
                "paused": self.paused,
                "phase": self.phase,
                "cycle": self.cycle,
                "total_cycles": self.total_cycles,
                "work_min": self.work_min,
                "break_min": self.break_min,
                "remaining_sec": rem,
            }

    def _loop(self) -> None:
        t0 = time.perf_counter()
        while not self._stop_evt.is_set():
            with self._lock:
                if not self.running:
                    break
                if self.paused:
                    paused = True
                    phase = self.phase
                else:
                    paused = False
                    rem = self._phase_end_ts - time.time()
                    self.remaining_sec = max(0, int(round(rem)))
                    if rem <= 0:
                        if self.phase in ("work", "warning"):
                            self.phase = "break"
                            self._phase_end_ts = time.time() + self.break_min * 60
                            self.remaining_sec = self.break_min * 60
                            threading.Thread(target=self._on_alert, args=("#00e5ff", 2), daemon=True).start()
                        elif self.phase == "break":
                            if self.cycle >= self.total_cycles:
                                self.running = False
                                self.phase = "done"
                                threading.Thread(target=self._on_alert, args=("#00e676", 3), daemon=True).start()
                                break
                            self.cycle += 1
                            self.phase = "work"
                            self._phase_end_ts = time.time() + self.work_min * 60
                            self.remaining_sec = self.work_min * 60
                            threading.Thread(target=self._on_alert, args=("#eef6ff", 2), daemon=True).start()
                    elif self.phase == "work" and rem <= 60.0 and self.work_min >= 2:
                        self.phase = "warning"
                    phase = self.phase

            if not paused:
                wave = 0.5 + 0.5 * math.sin((time.perf_counter() - t0) * 0.7)
                if phase == "work":
                    c = lerp_oklab_rgbf((0.86, 0.93, 1.0), (0.96, 0.98, 1.0), wave)
                elif phase == "warning":
                    c = lerp_oklab_rgbf((1.0, 0.62, 0.14), (1.0, 0.80, 0.34), wave)
                else:  # break
                    c = lerp_oklab_rgbf((0.02, 0.68, 0.88), (0.12, 0.92, 0.76), wave)
                self._on_phase_color(c)
            self._stop_evt.wait(0.1)


# ==================== 5. SMART PC WATCHER (ALERTS + IDLE DIM + MULTI-APP PROFILES) ====================

DEFAULT_ALERT_APPS = {
    "telegram": {"name": "Telegram", "enabled": True, "color": "#00aaff", "procs": ["telegram.exe", "ayugram.exe", "kotatogram.exe"]},
    "discord": {"name": "Discord", "enabled": True, "color": "#7c5cff", "procs": ["discord.exe", "discordptb.exe", "discordcanary.exe"]},
    "steam": {"name": "Steam", "enabled": False, "color": "#00e5ff", "procs": ["steamwebhelper.exe", "steam.exe"]},
    "whatsapp": {"name": "WhatsApp", "enabled": False, "color": "#00e676", "procs": ["whatsapp.exe"]},
}

DEFAULT_APP_RULES = [
    {"id": "rule_media", "name": "Игры и кино → Ambilight", "enabled": True, "apps": ["vlc.exe", "mpv.exe", "mpc-hc64.exe", "cyberpunk2077.exe", "cs2.exe", "dota2.exe"], "action": "ambilight", "value": ""},
    {"id": "rule_music", "name": "Музыка → Цветомузыка", "enabled": False, "apps": ["spotify.exe", "yandexmusic.exe", "aimp.exe", "foobar2000.exe"], "action": "audio", "value": ""},
    {"id": "rule_work", "name": "Работа → Глубокий фокус", "enabled": False, "apps": ["code.exe", "pycharm64.exe", "idea64.exe", "devenv.exe"], "action": "scene", "value": "deep_focus"},
]

_UNREAD_RE = re.compile(r"(?:\((\d+)\)|\[(\d+)\]|•\s*(\d+))")


def _scan_messenger_unread() -> Dict[str, int]:
    """Fast <0.4ms Win32 top-level window title scan to detect unread message count deltas."""
    counts: Dict[str, int] = {}
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

        proc_to_key: Dict[str, str] = {}
        for key, meta in DEFAULT_ALERT_APPS.items():
            for p in meta["procs"]:
                proc_to_key[p] = key

        title_buf = ctypes.create_unicode_buffer(256)
        path_buf = ctypes.create_unicode_buffer(512)

        def cb(hwnd, _lp):
            if not user32.IsWindowVisible(hwnd):
                return True
            tlen = user32.GetWindowTextW(hwnd, title_buf, 256)
            if tlen <= 0:
                return True
            title = title_buf.value
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            hproc = kernel32.OpenProcess(0x1000, False, pid.value)
            if not hproc:
                return True
            try:
                sz = ctypes.c_ulong(512)
                if not kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(sz)):
                    return True
                exe = path_buf.value.rsplit("\\", 1)[-1].lower()
            finally:
                kernel32.CloseHandle(hproc)

            app_key = proc_to_key.get(exe)
            if not app_key:
                return True

            m = _UNREAD_RE.search(title)
            if m:
                val = int(next(g for g in m.groups() if g is not None))
            elif title.startswith("•") or "• " in title:
                val = 1
            else:
                val = 0
            counts[app_key] = max(counts.get(app_key, 0), val)
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
    except Exception:
        pass
    return counts


class SmartPcWatcher:
    """Monitors Windows messenger alerts, PC idle dim, and multi-app lighting profiles."""

    def __init__(
        self,
        on_alert: Callable[[str, int], None],
        on_idle_change: Callable[[bool, int], None],
        on_profile_match: Callable[[Optional[dict]], None],
    ) -> None:
        self._on_alert = on_alert
        self._on_idle_change = on_idle_change
        self._on_profile_match = on_profile_match

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()

        # Light Alerts config
        self.alerts_enabled: bool = False
        self.alert_pulses: int = 2
        self.alert_apps: Dict[str, dict] = {
            k: {"name": v["name"], "enabled": v["enabled"], "color": v["color"]}
            for k, v in DEFAULT_ALERT_APPS.items()
        }
        self._prev_unread: Dict[str, int] = {}
        self._last_alert_ts: Dict[str, float] = {}

        # Idle Dim config
        self.idle_enabled: bool = False
        self.idle_minutes: int = 10
        self.idle_dim_level: int = 15  # 0 = turn off, 1..50 = dim to %
        self.idle_skip_fullscreen: bool = True
        self._is_idle: bool = False

        # Multi-App Profiles
        self.profiles_enabled: bool = False
        self.app_rules: List[dict] = [dict(r) for r in DEFAULT_APP_RULES]
        self._active_rule_id: Optional[str] = None

        self._thread = threading.Thread(target=self._loop, name="LeeeedSmartWatcher", daemon=True)
        self._thread.start()

    def configure_alerts(self, cfg: dict) -> dict:
        with self._lock:
            if "enabled" in cfg:
                self.alerts_enabled = bool(cfg["enabled"])
            if "pulses" in cfg:
                self.alert_pulses = max(1, min(4, int(cfg["pulses"])))
            if "apps" in cfg and isinstance(cfg["apps"], dict):
                for k, v in cfg["apps"].items():
                    if k in self.alert_apps and isinstance(v, dict):
                        if "enabled" in v:
                            self.alert_apps[k]["enabled"] = bool(v["enabled"])
                        if "color" in v and isinstance(v["color"], str):
                            self.alert_apps[k]["color"] = v["color"]
        return self.get_state()["alerts"]

    def configure_idle(self, cfg: dict) -> dict:
        with self._lock:
            if "enabled" in cfg:
                self.idle_enabled = bool(cfg["enabled"])
                if not self.idle_enabled and self._is_idle:
                    self._is_idle = False
                    threading.Thread(target=self._on_idle_change, args=(False, 100), daemon=True).start()
            if "minutes" in cfg:
                self.idle_minutes = max(1, min(120, int(cfg["minutes"])))
            if "dim_level" in cfg:
                self.idle_dim_level = max(0, min(60, int(cfg["dim_level"])))
            if "skip_fullscreen" in cfg:
                self.idle_skip_fullscreen = bool(cfg["skip_fullscreen"])
        return self.get_state()["idle"]

    def configure_profiles(self, cfg: dict) -> dict:
        with self._lock:
            if "enabled" in cfg:
                self.profiles_enabled = bool(cfg["enabled"])
                if not self.profiles_enabled and self._active_rule_id is not None:
                    self._active_rule_id = None
                    threading.Thread(target=self._on_profile_match, args=(None,), daemon=True).start()
            if "rules" in cfg and isinstance(cfg["rules"], list):
                cleaned: List[dict] = []
                for idx, r in enumerate(cfg["rules"][:12]):
                    if not isinstance(r, dict):
                        continue
                    apps_raw = r.get("apps", [])
                    if isinstance(apps_raw, str):
                        apps = [a.strip().lower() for a in apps_raw.split(",") if a.strip()]
                    else:
                        apps = [str(a).strip().lower() for a in apps_raw if str(a).strip()]
                    cleaned.append({
                        "id": str(r.get("id") or f"rule_{idx}"),
                        "name": str(r.get("name") or f"Профиль {idx + 1}"),
                        "enabled": bool(r.get("enabled", True)),
                        "apps": apps,
                        "action": str(r.get("action") or "ambilight"),
                        "value": str(r.get("value") or ""),
                    })
                self.app_rules = cleaned
        return self.get_state()["profiles"]

    def get_state(self) -> dict:
        with self._lock:
            return {
                "alerts": {
                    "enabled": self.alerts_enabled,
                    "pulses": self.alert_pulses,
                    "apps": {k: dict(v) for k, v in self.alert_apps.items()},
                },
                "idle": {
                    "enabled": self.idle_enabled,
                    "minutes": self.idle_minutes,
                    "dim_level": self.idle_dim_level,
                    "skip_fullscreen": self.idle_skip_fullscreen,
                    "is_idle": self._is_idle,
                },
                "profiles": {
                    "enabled": self.profiles_enabled,
                    "rules": [dict(r) for r in self.app_rules],
                    "active_rule_id": self._active_rule_id,
                },
            }

    def _loop(self) -> None:
        last_alert_poll = 0.0
        last_prof_poll = 0.0
        while not self._stop_evt.is_set():
            now = time.time()
            with self._lock:
                a_en = self.alerts_enabled
                a_pulses = self.alert_pulses
                a_apps = {k: dict(v) for k, v in self.alert_apps.items()}
                i_en = self.idle_enabled
                i_sec = self.idle_minutes * 60.0
                i_lvl = self.idle_dim_level
                i_skip_fs = self.idle_skip_fullscreen
                p_en = self.profiles_enabled
                p_rules = [dict(r) for r in self.app_rules]

            # 1. Messenger Light Alerts (every 1.0s)
            if a_en and now - last_alert_poll >= 1.0:
                last_alert_poll = now
                cur = _scan_messenger_unread()
                for app_key, count in cur.items():
                    prev = self._prev_unread.get(app_key, count)
                    self._prev_unread[app_key] = count
                    app_cfg = a_apps.get(app_key)
                    if app_cfg and app_cfg.get("enabled") and count > prev:
                        if now - self._last_alert_ts.get(app_key, 0.0) >= 4.0:
                            self._last_alert_ts[app_key] = now
                            try:
                                res = self._on_alert(str(app_cfg.get("color", "#00aaff")), a_pulses)
                                if not (isinstance(res, dict) and res.get("skipped") == "offline"):
                                    log.info("Light alert triggered by %s (unread %d -> %d)", app_key, prev, count)
                            except Exception:
                                pass
                for k in list(self._prev_unread.keys()):
                    if k not in cur:
                        self._prev_unread[k] = 0

            # 2. Idle Dim (every tick)
            if i_en:
                idle_s = get_idle_seconds()
                fs = is_foreground_fullscreen() if i_skip_fs else False
                want_idle = (idle_s >= i_sec) and not fs
                if want_idle and not self._is_idle:
                    self._is_idle = True
                    log.info("PC idle %.0fs -> dimming to %d%%", idle_s, i_lvl)
                    try:
                        self._on_idle_change(True, i_lvl)
                    except Exception:
                        pass
                elif not want_idle and self._is_idle and idle_s < 3.0:
                    self._is_idle = False
                    log.info("PC activity detected -> restoring brightness")
                    try:
                        self._on_idle_change(False, 100)
                    except Exception:
                        pass

            # 3. Multi-App Profiles (every 2.0s)
            if p_en and p_rules and now - last_prof_poll >= 2.0:
                last_prof_poll = now
                fg = get_foreground_process_name()
                matched_rule = None
                if fg:
                    for r in p_rules:
                        if r.get("enabled") and fg in (r.get("apps") or []):
                            matched_rule = r
                            break
                matched_id = matched_rule["id"] if matched_rule else None
                if matched_id != self._active_rule_id:
                    self._active_rule_id = matched_id
                    try:
                        self._on_profile_match(matched_rule)
                    except Exception:
                        pass

            self._stop_evt.wait(0.8)

    def shutdown(self) -> None:
        self._stop_evt.set()
