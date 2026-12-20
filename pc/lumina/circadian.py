"""Circadian lighting, weekday sunrise alarm, sleep fade-out timer, and PC lock automation."""
from __future__ import annotations

import ctypes
import datetime
import logging
import threading
import time
from typing import Callable, List, Optional, Tuple

from .effects import kelvin_to_rgb, lerp, lerp_rgb, rgb_to_hex

log = logging.getLogger("leeeed.circadian")


def get_foreground_process_name() -> str:
    """Zero-overhead Win32 query for the active foreground window's executable name."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                full = buf.value
                return full.rsplit("\\", 1)[-1].lower()
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def get_circadian_curve_points() -> List[dict]:
    """Returns 25 hourly sample points (0..24h) for the interactive 24h SVG circadian curve."""
    out = []
    for h in range(25):
        dt = datetime.datetime(2026, 1, 1, min(23, h), 59 if h == 24 else 0)
        r, g, b, bri = compute_circadian_rgb(dt)
        out.append({"hour": h, "hex": rgb_to_hex(r, g, b), "brightness": bri})
    return out


def is_workstation_locked() -> bool:
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x0100)
        if not hdesk:
            return True
        user32.CloseDesktop(hdesk)
        return False
    except Exception:
        return False


def compute_circadian_rgb(now: Optional[datetime.datetime] = None) -> Tuple[int, int, int, int]:
    if now is None:
        now = datetime.datetime.now()
    hour = now.hour + now.minute / 60.0
    points = [
        (0.0, 2000, 18),
        (5.5, 2000, 15),
        (7.5, 3200, 65),
        (10.0, 5400, 95),
        (14.5, 6000, 100),
        (17.5, 4500, 88),
        (20.0, 3000, 68),
        (22.5, 2200, 38),
        (24.0, 2000, 18),
    ]
    k_val, b_val = 4000.0, 80.0
    for i in range(len(points) - 1):
        h0, k0, b0 = points[i]
        h1, k1, b1 = points[i + 1]
        if h0 <= hour <= h1:
            t = (hour - h0) / max(0.001, h1 - h0)
            k_val = lerp(k0, k1, t)
            b_val = lerp(b0, b1, t)
            break
    r, g, b = kelvin_to_rgb(int(round(k_val)))
    return r, g, b, int(round(b_val))


def compute_sunrise_rgb(progress_0_1: float) -> Tuple[int, int, int]:
    p = max(0.0, min(1.0, progress_0_1))
    stops = [
        (0.00, (22, 4, 2)),
        (0.20, (120, 18, 6)),
        (0.45, (230, 75, 16)),
        (0.70, (255, 155, 58)),
        (0.90, (255, 218, 155)),
        (1.00, (255, 244, 224)),
    ]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if p0 <= p <= p1:
            t = (p - p0) / max(0.001, p1 - p0)
            return lerp_rgb(c0, c1, t)
    return stops[-1][1]


class AutomationManager:
    def __init__(
        self,
        on_rgb: Callable[[int, int, int, Optional[int]], None],
        on_power: Callable[[bool], None],
        on_restore: Callable[[], None],
        is_circadian_active: Callable[[], bool],
        on_auto_app: Optional[Callable[[bool, str], None]] = None,
    ):
        self._on_rgb = on_rgb
        self._on_power = on_power
        self._on_restore = on_restore
        self._is_circadian_active = is_circadian_active
        self._on_auto_app = on_auto_app

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()

        self._sleep_end_ts: Optional[float] = None
        self._sleep_duration_s: float = 0.0
        self._sleep_start_brightness: int = 100

        self.alarm_enabled: bool = False
        self.alarm_time: str = "07:30"
        self.alarm_duration_min: int = 15
        self.alarm_days_mask: int = 127  # bit0=Mon .. bit6=Sun
        self._alarm_active_start_ts: Optional[float] = None
        self._preview_duration_s: Optional[int] = None
        self._alarm_last_triggered_date: str = ""

        self.auto_off_on_lock: bool = False
        self._was_locked: bool = False
        self._paused_by_lock: bool = False

        self.auto_apps_enabled: bool = False
        self.ambilight_apps: List[str] = []
        self._auto_app_active: Optional[str] = None

        self._thread = threading.Thread(target=self._loop, name="LeeeedAutomation", daemon=True)
        self._thread.start()

    def start_sleep_timer(self, minutes: float, current_brightness: int) -> dict:
        with self._lock:
            secs = max(10.0, float(minutes) * 60.0)
            self._sleep_duration_s = secs
            self._sleep_end_ts = time.time() + secs
            self._sleep_start_brightness = max(5, min(100, int(current_brightness)))
        return self.get_state()

    def cancel_sleep_timer(self) -> dict:
        with self._lock:
            self._sleep_end_ts = None
            self._sleep_duration_s = 0.0
        return self.get_state()

    def configure_alarm(self, enabled: bool, time_str: str, duration_min: int, days_mask: int = 127) -> dict:
        with self._lock:
            self.alarm_enabled = bool(enabled)
            self.alarm_time = str(time_str or "07:30")
            self.alarm_duration_min = max(1, min(60, int(duration_min)))
            self.alarm_days_mask = int(days_mask) & 0x7F or 0x7F
            if not self.alarm_enabled:
                self._alarm_active_start_ts = None
                self._preview_duration_s = None
        return self.get_state()

    def trigger_sunrise_preview(self, duration_sec: int = 20) -> dict:
        with self._lock:
            self._alarm_active_start_ts = time.time()
            self._preview_duration_s = max(5, int(duration_sec))
        return self.get_state()

    def cancel_sunrise(self) -> None:
        with self._lock:
            self._alarm_active_start_ts = None
            self._preview_duration_s = None

    def set_auto_lock(self, enabled: bool) -> dict:
        with self._lock:
            self.auto_off_on_lock = bool(enabled)
            if not enabled:
                self._paused_by_lock = False
        return self.get_state()

    def configure_auto_apps(self, enabled: bool, apps: List[str]) -> dict:
        with self._lock:
            self.auto_apps_enabled = bool(enabled)
            self.ambilight_apps = [str(a).strip().lower() for a in apps if str(a).strip()]
            if not enabled:
                self._auto_app_active = None
        return self.get_state()

    def get_state(self) -> dict:
        with self._lock:
            now = time.time()
            sleep_rem = max(0, int(round(self._sleep_end_ts - now))) if self._sleep_end_ts else 0
            return {
                "sleep_active": self._sleep_end_ts is not None and sleep_rem > 0,
                "sleep_remaining_sec": sleep_rem,
                "alarm_enabled": self.alarm_enabled,
                "alarm_time": self.alarm_time,
                "alarm_duration_min": self.alarm_duration_min,
                "alarm_days_mask": self.alarm_days_mask,
                "alarm_running": self._alarm_active_start_ts is not None,
                "auto_off_on_lock": self.auto_off_on_lock,
                "auto_apps_enabled": self.auto_apps_enabled,
                "ambilight_apps": list(self.ambilight_apps),
                "auto_app_active": self._auto_app_active,
            }

    def _loop(self) -> None:
        last_circadian_emit = 0.0
        last_app_check = 0.0

        while not self._stop_evt.is_set():
            now_ts = time.time()
            now_dt = datetime.datetime.now()

            with self._lock:
                auto_lock = self.auto_off_on_lock
                auto_apps = self.auto_apps_enabled
                app_list = list(self.ambilight_apps)

            if auto_apps and app_list and self._on_auto_app and (now_ts - last_app_check) >= 2.5:
                last_app_check = now_ts
                fg = get_foreground_process_name()
                matched = fg if fg in app_list else None
                if matched and self._auto_app_active is None:
                    self._auto_app_active = matched
                    try:
                        self._on_auto_app(True, matched)
                    except Exception:
                        pass
                elif not matched and self._auto_app_active is not None:
                    prev = self._auto_app_active
                    self._auto_app_active = None
                    try:
                        self._on_auto_app(False, prev)
                    except Exception:
                        pass
            if auto_lock:
                locked = is_workstation_locked()
                if locked and not self._was_locked:
                    self._was_locked = True
                    self._paused_by_lock = True
                    try:
                        self._on_power(False)
                    except Exception:
                        pass
                elif not locked and self._was_locked:
                    self._was_locked = False
                    if self._paused_by_lock:
                        self._paused_by_lock = False
                        try:
                            self._on_power(True)
                            self._on_restore()
                        except Exception:
                            pass

            sleep_action: Optional[Tuple[str, int]] = None
            with self._lock:
                if self._sleep_end_ts is not None:
                    rem = self._sleep_end_ts - now_ts
                    if rem <= 0:
                        self._sleep_end_ts = None
                        sleep_action = ("off", 0)
                    else:
                        frac = max(0.0, min(1.0, rem / max(1.0, self._sleep_duration_s)))
                        new_b = max(1, int(round(self._sleep_start_brightness * frac)))
                        sleep_action = ("dim", new_b)

            if sleep_action:
                kind, val = sleep_action
                if kind == "off":
                    try:
                        self._on_power(False)
                    except Exception:
                        pass
                else:
                    try:
                        self._on_rgb(-1, -1, -1, val)
                    except Exception:
                        pass

            with self._lock:
                if self.alarm_enabled and self._alarm_active_start_ts is None:
                    day_bit = 1 << now_dt.weekday()  # Mon=0 -> bit 1, Sun=6 -> bit 64
                    if (self.alarm_days_mask & day_bit) != 0:
                        today = now_dt.strftime("%Y-%m-%d")
                        cur_hm = now_dt.strftime("%H:%M")
                        if cur_hm == self.alarm_time and self._alarm_last_triggered_date != today:
                            self._alarm_last_triggered_date = today
                            self._alarm_active_start_ts = now_ts
                            self._preview_duration_s = None
                            try:
                                self._on_power(True)
                            except Exception:
                                pass

                alarm_start = self._alarm_active_start_ts
                alarm_dur = (
                    float(self._preview_duration_s)
                    if self._preview_duration_s is not None
                    else float(self.alarm_duration_min) * 60.0
                )

            if alarm_start is not None:
                prog = (now_ts - alarm_start) / max(1.0, alarm_dur)
                r, g, b = compute_sunrise_rgb(prog)
                try:
                    self._on_rgb(r, g, b, 100)
                except Exception:
                    pass
                if prog >= 1.0:
                    with self._lock:
                        self._alarm_active_start_ts = None
                        self._preview_duration_s = None
            elif self._is_circadian_active() and (now_ts - last_circadian_emit) >= 4.0:
                last_circadian_emit = now_ts
                r, g, b, bri = compute_circadian_rgb(now_dt)
                try:
                    self._on_rgb(r, g, b, bri)
                except Exception:
                    pass

            self._stop_evt.wait(0.6)

    def shutdown(self) -> None:
        self._stop_evt.set()
