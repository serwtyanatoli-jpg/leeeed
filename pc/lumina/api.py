"""Central controller and JS-Python bridge API for leeeed 3.0 PC."""
from __future__ import annotations

from . import __version__

import datetime
import logging
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from . import protocol
from .alice_bridge import AliceBridge
from .ambilight import AmbilightEngine, pick_pixel_under_cursor
from .audio_sync import AUDIO_REACTION_MODES, AudioSyncEngine
from .ble_manager import BleManager
from .circadian import AutomationManager, compute_circadian_rgb, get_circadian_curve_points
from .music_studio import MAC, MusicStudio
from .smart_pc import (
    LiveWeatherEngine,
    PcTelemetryEngine,
    PomodoroManager,
    ReactiveInputEngine,
    SmartPcWatcher,
)
from .effects import (
    EffectRunner,
    RGBF,
    _win_timer_begin,
    _win_timer_end,
    hex_to_rgb,
    hex_to_rgbf,
    kelvin_to_rgb,
    lerp_oklab_rgbf,
    rgb_to_hex,
    rgbf_to_rgb,
    scene_speed,
)
from .storage import Storage, get_config_dir, get_log_path, get_windows_autostart, set_windows_autostart
from .wifi_server import WifiRemoteServer

log = logging.getLogger("leeeed.api")


def _resolve_web_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "web"
    return Path(__file__).resolve().parents[1] / "web"


class _SolidTransitionRunner:
    """50 FPS OKLab micro-glider for silky color changes, brightness slides, and power fade-in/out."""

    def __init__(self, on_frame: Callable[[float, float, float, Optional[float]], None]):
        self._on_frame = on_frame
        self._lock = threading.Lock()
        self._token = 0
        self._thread: Optional[threading.Thread] = None

    def cancel(self) -> None:
        with self._lock:
            self._token += 1

    def glide(
        self,
        start_rgb: RGBF,
        end_rgb: RGBF,
        duration_ms: int,
        start_bri: Optional[float] = None,
        end_bri: Optional[float] = None,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        with self._lock:
            self._token += 1
            my_token = self._token

        if duration_ms <= 16:
            self._on_frame(end_rgb[0], end_rgb[1], end_rgb[2], end_bri)
            if on_done:
                on_done()
            return

        def _run() -> None:
            timer_ok = _win_timer_begin()
            try:
                dur_s = max(0.04, duration_ms / 1000.0)
                t0 = time.perf_counter()
                interval = 1.0 / 50.0
                next_t = t0
                while True:
                    with self._lock:
                        if self._token != my_token:
                            return
                    elapsed = time.perf_counter() - t0
                    raw_t = min(1.0, elapsed / dur_s)
                    # Smooth cubic ease-out for responsive, luxurious glide
                    e = 1.0 - (1.0 - raw_t) ** 3
                    c = lerp_oklab_rgbf(start_rgb, end_rgb, e)
                    bri = None
                    if start_bri is not None and end_bri is not None:
                        bri = start_bri + (end_bri - start_bri) * e
                    self._on_frame(c[0], c[1], c[2], bri)
                    if raw_t >= 1.0:
                        break
                    next_t += interval
                    rem = next_t - time.perf_counter()
                    if rem > 0:
                        time.sleep(rem)
                if on_done:
                    with self._lock:
                        if self._token != my_token:
                            return
                    on_done()
            finally:
                if timer_ok:
                    _win_timer_end()

        self._thread = threading.Thread(target=_run, name="LeeeedFade", daemon=True)
        self._thread.start()


class LuminaController:
    """Orchestrates 50 FPS BLE, OKLab effects, zero-freeze DXGI Ambilight, audio sync, and Wi-Fi remote."""

    def __init__(self, on_tray_color: Optional[Callable[[Tuple[int, int, int]], None]] = None):
        self.storage = Storage()
        self._on_tray_color = on_tray_color
        self._lock = threading.Lock()

        cal_cfg = self.storage.data.get("calibration", {})
        self.calibration = protocol.ColorCalibration(
            gamma=float(cal_cfg.get("gamma", 1.75)),
            r_gain=float(cal_cfg.get("r_gain", 1.0)),
            g_gain=float(cal_cfg.get("g_gain", 1.0)),
            b_gain=float(cal_cfg.get("b_gain", 1.0)),
            channel_order=str(cal_cfg.get("channel_order", "RGB")),
            soft_toe=float(cal_cfg.get("soft_toe", 0.055)),
        )

        self.power: bool = True
        self.mode: str = "solid"
        self.brightness: int = int(self.storage.data.get("brightness", 100))
        self.transition_ms: int = int(self.storage.data.get("transition_ms", 360))
        self.solid_rgb: Tuple[int, int, int] = hex_to_rgb(self.storage.data.get("last_color", "#ff1e42"))
        self.current_rgbf: RGBF = (self.solid_rgb[0] / 255.0, self.solid_rgb[1] / 255.0, self.solid_rgb[2] / 255.0)
        self.current_rgb: Tuple[int, int, int] = self.solid_rgb
        self.active_scene_id: Optional[str] = None
        self.active_scene_speed: float = 1.0
        self.active_hw_mode: int = 0x8A
        self.hw_speed: int = 60
        self._hw_brightness_dirty: bool = False
        self._last_tray_update = 0.0
        self._connect_requested = False

        # Crossfade state when entering a dynamic scene / ambilight / audio
        self._xfade_start_ts: float = 0.0
        self._xfade_dur_s: float = 0.0
        self._xfade_from: RGBF = self.current_rgbf
        self._pre_auto_app_mode: Optional[Tuple[str, Optional[str]]] = None
        self._alert_active: bool = False
        self._alert_lock = threading.Lock()
        self._pre_idle_brightness: Optional[int] = None
        self._pre_idle_power: Optional[bool] = None
        self._overlay_toggler: Optional[Callable[[], None]] = None
        self._show_window_cb: Optional[Callable[[], bool]] = None

        self.ble = BleManager(on_connected=self._on_ble_connected)
        self.ble.auto_reconnect = bool(self.storage.data.get("auto_reconnect", True))
        self.ble.auto_bt_reset = bool(self.storage.data.get("auto_bt_reset", False))
        self.ble.set_target_fps(int(self.storage.data.get("ble_fps", 50)))
        self.studio = MusicStudio(self.storage.data.get("music_studio"))
        self._studio_links = {}
        self._studio_link_power = {}
        self._studio_link_lock = threading.RLock()

        self._fader = _SolidTransitionRunner(self._emit_fader_frame)
        self.effects = EffectRunner(on_rgb_float=self._emit_software_rgbf, fps=50.0)
        self.ambilight = AmbilightEngine(on_rgb_float=self._on_screen_frame)
        self.audio = AudioSyncEngine(on_rgb=self._emit_software_rgb, on_frame=self._on_music_frame)
        self.pc_monitor = PcTelemetryEngine(on_rgb_float=self._emit_software_rgbf)
        self.reactive = ReactiveInputEngine(on_rgb_float=self._emit_software_rgbf)
        self.weather = LiveWeatherEngine(on_rgb_float=self._emit_software_rgbf)
        self.pomodoro = PomodoroManager(
            on_phase_color=lambda c: self._emit_software_rgbf(c[0], c[1], c[2]) if self.mode == "pomodoro" else None,
            on_alert=self.trigger_light_alert,
        )

        self.ambilight.configure(**self.storage.data.get("ambilight", {}))
        self.audio.configure(**self.storage.data.get("audio", {}))
        ym = self.audio.yandex
        saved = self.storage.data.get("yandex_music", {})
        if isinstance(saved, dict):
            if saved.get("mode") in ("colors", "auto"):
                ym.mode = saved["mode"]
            if isinstance(saved.get("pins"), dict):
                ym.pins = {k: v for k, v in saved["pins"].items() if v in AUDIO_REACTION_MODES}
        self.pc_monitor.configure(**self.storage.data.get("pc_monitor", {}))
        self.reactive.configure(**self.storage.data.get("reactive", {}))
        self.weather.configure(**self.storage.data.get("weather", {}))
        self.pomodoro.configure(**self.storage.data.get("pomodoro", {}))

        self.automation = AutomationManager(
            on_rgb=self._on_automation_rgb,
            on_power=self.set_power,
            on_restore=self._restore_current_output,
            is_circadian_active=lambda: self.power and self.mode == "circadian",
            on_auto_app=None,  # Handled by upgraded multi-app SmartPcWatcher
        )
        alarm = self.storage.data.get("alarm", {})
        self.automation.configure_alarm(
            enabled=bool(alarm.get("enabled", False)),
            time_str=str(alarm.get("time", "07:30")),
            duration_min=int(alarm.get("duration_min", 15)),
            days_mask=int(alarm.get("days_mask", 127)),
        )
        self.automation.set_auto_lock(bool(self.storage.data.get("auto_off_on_lock", False)))

        self.smart_watcher = SmartPcWatcher(
            on_alert=self.trigger_light_alert,
            on_idle_change=self._on_idle_change,
            on_profile_match=self._on_profile_match,
        )
        self.smart_watcher.configure_alerts(self.storage.data.get("alerts", {}))
        self.smart_watcher.configure_idle(self.storage.data.get("idle", {}))
        # Migrate legacy auto_apps toggle if user had it enabled
        app_prof = dict(self.storage.data.get("app_profiles", {}))
        if not app_prof.get("enabled") and self.storage.data.get("auto_apps", {}).get("enabled"):
            app_prof["enabled"] = True
        self.smart_watcher.configure_profiles(app_prof)

        self.alice = AliceBridge(self)
        alice_cfg = dict(self.storage.data.get("alice", {}))
        self.alice.configure(alice_cfg, apply_mqtt=False)
        if not alice_cfg.get("token"):
            self.storage.data.setdefault("alice", {})["token"] = self.alice.token
            self.storage.save_debounced()
        if self.alice.mqtt_enabled and self.alice.mqtt_host:
            self.alice.restart_mqtt()

        self._hotkey_setter: Optional[Callable[[bool], None]] = None

        port = int(self.storage.data.get("wifi_remote_port", 18477))
        self.wifi = WifiRemoteServer(self, _resolve_web_dir(), port=port)
        if self.storage.data.get("wifi_remote_enabled", True):
            self.wifi.start()

        if self.storage.data.get("auto_connect", True) and self.storage.data.get("last_device_address"):
            threading.Thread(target=self._auto_connect_boot, daemon=True).start()

    def bind_desktop(
        self,
        on_tray_color: Callable[[Tuple[int, int, int]], None],
        set_hotkeys: Callable[[bool], None],
        on_toggle_overlay: Optional[Callable[[], None]] = None,
        on_show_window: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._on_tray_color = on_tray_color
        self._hotkey_setter = set_hotkeys
        self._overlay_toggler = on_toggle_overlay
        self._show_window_cb = on_show_window
        set_hotkeys(bool(self.storage.data.get("hotkeys_enabled", True)))

    def request_show_window(self) -> bool:
        if self._show_window_cb:
            try:
                return self._show_window_cb()
            except Exception:
                pass
        return False

    def _auto_connect_boot(self) -> None:
        time.sleep(0.8)
        if self._connect_requested:
            return
        addr = self.storage.data.get("last_device_address")
        name = self.storage.data.get("last_device_name", "")
        if addr and not self.ble.connected and not self.ble.connecting:
            self.ble.start_background_watchdog(addr, name)

    def _on_ble_connected(self) -> None:
        """Runs automatically on initial connect and every Watchdog auto-reconnect."""
        try:
            if self.ble.device_address:
                self.storage.data["last_device_address"] = self.ble.device_address
                if self.ble.device_name:
                    self.storage.data["last_device_name"] = self.ble.device_name
                self.storage.save_debounced()
            self._sync_controller_time()
            time.sleep(0.06)
            if not self.ble.connected:
                return
            if self.power:
                # Ensure freshly power-cycled strip is awake and hardware brightness is 100% for RGB streaming
                self.ble.send_power(True)
                time.sleep(0.05)
                if self.mode == "hardware_mode":
                    self._hw_brightness_dirty = True
                    self.ble.send_brightness(self.brightness)
                    self.ble.send_mode(self.active_hw_mode)
                    self.ble.send_mode_speed(self.hw_speed)
                else:
                    self._hw_brightness_dirty = False
                    self.ble.send_brightness(100)
                    time.sleep(0.04)
                    if self.mode == "solid":
                        out_r, out_g, out_b = self.calibration.apply_float(
                            self.solid_rgb[0] / 255.0,
                            self.solid_rgb[1] / 255.0,
                            self.solid_rgb[2] / 255.0,
                            float(self.brightness),
                        )
                        self.ble.send_color_fast(out_r, out_g, out_b, force=True)
                    elif self.mode == "circadian":
                        r, g, b, _ = compute_circadian_rgb()
                        out_r, out_g, out_b = self.calibration.apply_float(
                            r / 255.0, g / 255.0, b / 255.0, float(self.brightness)
                        )
                        self.ble.send_color_fast(out_r, out_g, out_b, force=True)
                    else:
                        out_r, out_g, out_b = self.calibration.apply_float(
                            self.current_rgbf[0],
                            self.current_rgbf[1],
                            self.current_rgbf[2],
                            float(self.brightness),
                        )
                        self.ble.send_color_fast(out_r, out_g, out_b, force=True)
            else:
                self.ble.send_power(False)
        except Exception as exc:
            log.warning("Post-connect restore error: %s", exc)

    def _sync_controller_time(self) -> None:
        if self.ble.protocol_name != "elk":
            return
        now = datetime.datetime.now()
        wd = (now.weekday() + 1) % 7
        self.ble.send_command(protocol.cmd_sync_time(now.hour, now.minute, now.second, wd))

    def _begin_crossfade(self, duration_ms: Optional[int] = None) -> None:
        ms = self.transition_ms if duration_ms is None else duration_ms
        if ms > 20:
            self._xfade_from = self.current_rgbf
            self._xfade_start_ts = time.perf_counter()
            self._xfade_dur_s = ms / 1000.0
        else:
            self._xfade_dur_s = 0.0

    def _ensure_software_mode_prep(self, keep_pomodoro: bool = False) -> None:
        self._fader.cancel()
        self.effects.stop()
        self.ambilight.stop()
        self.audio.stop()
        self.studio.reset()
        self.pc_monitor.stop()
        self.reactive.stop()
        self.weather.stop()
        if not keep_pomodoro:
            self.pomodoro.stop()
        self.automation.cancel_sunrise()
        if self._hw_brightness_dirty:
            self._hw_brightness_dirty = False
            self.ble.send_brightness(100)

    def _emit_fader_frame(self, r_f: float, g_f: float, b_f: float, bri_override: Optional[float]) -> None:
        bri = float(self.brightness) if bri_override is None else float(bri_override)
        self.current_rgbf = (r_f, g_f, b_f)
        self.current_rgb = rgbf_to_rgb(self.current_rgbf)
        if self._alert_active:
            return
        out_r, out_g, out_b = self.calibration.apply_float(r_f, g_f, b_f, bri)
        self.ble.send_color_fast(out_r, out_g, out_b)
        if self.power:
            self._emit_studio_links((r_f * 255, g_f * 255, b_f * 255), time.monotonic())
        now = time.monotonic()
        if self._on_tray_color and now - self._last_tray_update > 0.45:
            self._last_tray_update = now
            self._on_tray_color(self.current_rgb)

    def _emit_software_rgbf(self, r_f: float, g_f: float, b_f: float) -> None:
        if not self.power:
            return
        if self._xfade_dur_s > 0.0:
            elapsed = time.perf_counter() - self._xfade_start_ts
            if elapsed < self._xfade_dur_s:
                t = elapsed / self._xfade_dur_s
                e = 1.0 - (1.0 - t) ** 3
                r_f, g_f, b_f = lerp_oklab_rgbf(self._xfade_from, (r_f, g_f, b_f), e)
            else:
                self._xfade_dur_s = 0.0

        now = time.monotonic()
        source = (r_f * 255, g_f * 255, b_f * 255)
        if self.mode != "solid":
            r_f, g_f, b_f = (c / 255 for c in self.studio.limit(source, now))
        self.current_rgbf = (r_f, g_f, b_f)
        self.current_rgb = rgbf_to_rgb(self.current_rgbf)
        if self._alert_active:
            return
        out_r, out_g, out_b = self.calibration.apply_float(r_f, g_f, b_f, float(self.brightness))
        self.ble.send_color_fast(out_r, out_g, out_b)
        self._emit_studio_links(source, now)

        if self._on_tray_color and now - self._last_tray_update > 0.45:
            self._last_tray_update = now
            self._on_tray_color(self.current_rgb)

    def _emit_software_rgb(self, r: int, g: int, b: int) -> None:
        self._emit_software_rgbf(r / 255.0, g / 255.0, b / 255.0)

    def _on_screen_frame(self, r, g, b):
        if self.power and self.mode in ("audio", "ambilight"):
            self.studio.set_screen((r, g, b))
            if self.mode == "ambilight":
                self._emit_software_rgbf(r, g, b)

    def _on_music_frame(self, rgb, telemetry, solo):
        if not self.power or self.mode != "audio":
            return
        now = time.monotonic()
        rgb, levels = self.studio.render(rgb, telemetry, now, solo)
        self._emit_software_rgb(*rgb)
        self.studio.sample(self.current_rgb, levels, now)

    def _emit_studio_links(self, rgb, now):
        with self._studio_link_lock:
            for strip in self.studio.config["strips"]:
                address = strip["address"]
                link = self._studio_links.get(address)
                if link is None or not link.connected:
                    continue
                if not self._studio_link_power.get(address):
                    link.send_power(True)
                    self._studio_link_power[address] = True
                color = self.studio.routed_color(address, strip["role"], strip["delay_ms"],
                                                 rgb, now, self.mode)
                if color is not None:
                    link.send_color_fast(*self.calibration.apply_float(
                        *(c / 255 for c in color), float(self.brightness)))

    def _power_studio_links(self, power):
        with self._studio_link_lock:
            for address, link in self._studio_links.items():
                if link.connected:
                    link.send_power(power)
                    self._studio_link_power[address] = power

    def configure_music_studio(self, config: dict) -> dict:
        before = self.studio.config
        with self._studio_link_lock:
            saved = self.studio.configure(config)
            addresses = {strip["address"] for strip in saved["strips"]}
            removed = [self._studio_links.pop(a) for a in list(self._studio_links) if a not in addresses]
            self._studio_link_power = {a: on for a, on in self._studio_link_power.items() if a in addresses}
            self.storage.data["music_studio"] = saved
            self.storage.save_debounced()
        for link in removed:
            link.shutdown()
        if self.mode == "audio" and self.power and self._studio_uses_screen(before) != self._studio_uses_screen(saved):
            if self._studio_uses_screen(saved):
                self.ambilight.start()
            else:
                self.ambilight.stop()
                self.studio.set_screen(None)
        return saved

    @staticmethod
    def _studio_uses_screen(config):
        return bool(config["screen_mix"] or any(s["role"] == "screen" for s in config["strips"]))

    def edit_studio_preset(self, edit: dict) -> dict:
        if not isinstance(edit, dict) or "channels" not in edit:
            return {"error": "Некорректные настройки пресета"}
        with self._studio_link_lock:
            result = self.studio.edit_preset(edit.get("name"), edit["channels"])
            if "presets" in result:
                self.storage.data["music_studio"] = self.studio.config
                self.storage.save_debounced()
            return result

    def connect_studio_strip(self, address: str) -> dict:
        address = address.upper()
        with self._studio_link_lock:
            strip = next((s for s in self.studio.config["strips"] if s["address"] == address), None)
            if not strip or address == (self.ble.device_address or "").upper():
                return {"error": "Выберите дополнительную ленту"}
            existing = self._studio_links.get(address)
            if existing and (existing.connected or existing.connecting):
                return existing.get_status()
            if existing is None:
                def ready():
                    with self._studio_link_lock:
                        if self._studio_links.get(address) is not link:
                            return
                        link.send_power(self.power)
                        self._studio_link_power[address] = self.power
                        link.send_brightness(100)
                        if self.power:
                            link.send_color_fast(*self.calibration.apply_float(
                                *self.current_rgbf, float(self.brightness)), force=True)
                link = BleManager(on_connected=ready)
                link.auto_bt_reset = False
                link.set_target_fps(30)
                self._studio_links[address] = link
            else:
                link = existing
            link.start_background_watchdog(address, strip["name"])
        return {"connecting": True}

    def get_studio_links(self):
        with self._studio_link_lock:
            return {address: link.get_status() for address, link in self._studio_links.items()}

    def music_capture(self, action):
        if action == "start" and (not self.power or not self.audio.is_running()):
            return {"error": "Включите цветомузыку для записи"}
        return self.studio.capture(action)

    def _on_automation_rgb(self, r: int, g: int, b: int, bri: Optional[int]) -> None:
        if bri is not None:
            self.brightness = max(1, min(100, int(bri)))
        if r >= 0 and g >= 0 and b >= 0:
            self._emit_software_rgbf(r / 255.0, g / 255.0, b / 255.0)
        else:
            if self.mode == "solid":
                self._emit_software_rgb(*self.solid_rgb)
            elif self.mode == "hardware_mode":
                self._hw_brightness_dirty = True
                self.ble.send_brightness(self.brightness)

    def _on_auto_app_trigger(self, entered: bool, proc_name: str) -> None:
        if entered:
            if self.mode != "ambilight":
                self._pre_auto_app_mode = (self.mode, self.active_scene_id)
                log.info("Auto-app matched (%s) -> starting Ambilight", proc_name)
                self.start_ambilight()
        else:
            if self.mode == "ambilight" and self._pre_auto_app_mode is not None:
                prev_mode, prev_scene = self._pre_auto_app_mode
                self._pre_auto_app_mode = None
                log.info("Auto-app exited (%s) -> restoring %s", proc_name, prev_mode)
                if prev_mode == "scene" and prev_scene:
                    self.start_scene(prev_scene)
                elif prev_mode == "circadian":
                    self.start_circadian()
                else:
                    self.set_solid_color(rgb_to_hex(*self.solid_rgb))

    def _on_idle_change(self, is_idle: bool, dim_level: int) -> None:
        if is_idle:
            if not self.power:
                return
            self._pre_idle_brightness = self.brightness
            self._pre_idle_power = self.power
            if dim_level <= 0:
                self.set_power(False)
            elif dim_level < self.brightness:
                self.set_brightness(dim_level)
        else:
            if self._pre_idle_power and not self.power:
                self.set_power(True)
            if self._pre_idle_brightness is not None:
                prev_b = self._pre_idle_brightness
                self._pre_idle_brightness = None
                self.set_brightness(prev_b)
            self._pre_idle_power = None

    def _on_profile_match(self, rule: Optional[dict]) -> None:
        if rule is not None:
            if self._pre_auto_app_mode is None:
                self._pre_auto_app_mode = (self.mode, self.active_scene_id)
            act = str(rule.get("action") or "ambilight")
            val = str(rule.get("value") or "")
            log.info("App profile matched (%s -> %s %s)", rule.get("name"), act, val)
            if act == "ambilight":
                self.start_ambilight()
            elif act == "audio":
                self.start_audio()
            elif act == "weather":
                self.start_weather()
            elif act == "pc_monitor":
                self.start_pc_monitor()
            elif act == "reactive":
                self.start_reactive()
            elif act == "scene" and val:
                self.start_scene(val)
        elif self._pre_auto_app_mode is not None:
            prev_mode, prev_scene = self._pre_auto_app_mode
            self._pre_auto_app_mode = None
            log.info("App profile exited -> restoring %s", prev_mode)
            if prev_mode == "scene" and prev_scene:
                self.start_scene(prev_scene)
            elif prev_mode == "circadian":
                self.start_circadian()
            elif prev_mode == "weather":
                self.start_weather()
            elif prev_mode == "pc_monitor":
                self.start_pc_monitor()
            elif prev_mode == "reactive":
                self.start_reactive()
            else:
                self.set_solid_color(rgb_to_hex(*self.solid_rgb))

    def _restore_current_output(self) -> None:
        if self.mode == "solid":
            target = (self.solid_rgb[0] / 255.0, self.solid_rgb[1] / 255.0, self.solid_rgb[2] / 255.0)
            self._fader.glide((0.0, 0.0, 0.0), target, max(200, self.transition_ms), 0.0, float(self.brightness))
        elif self.mode == "scene" and self.active_scene_id:
            self.start_scene(self.active_scene_id)
        elif self.mode == "ambilight":
            self.start_ambilight()
        elif self.mode == "audio":
            self.start_audio()
        elif self.mode == "circadian":
            self.start_circadian()
        elif self.mode == "weather":
            self.start_weather()
        elif self.mode == "pc_monitor":
            self.start_pc_monitor()
        elif self.mode == "reactive":
            self.start_reactive()
        elif self.mode == "pomodoro":
            self.pomodoro.start()

    # ---------- Public JS Bridge / Wi-Fi API ----------

    def get_full_state(self) -> dict:
        return {
            "app": "leeeed",
            "version": __version__,
            "power": self.power,
            "mode": self.mode,
            "brightness": self.brightness,
            "transition_ms": self.transition_ms,
            "ui_theme": self.storage.data.get("ui_theme", "obsidian_signal"),
            "solid_hex": rgb_to_hex(*self.solid_rgb),
            "live_hex": rgb_to_hex(*self.current_rgb),
            "live_rgb": list(self.current_rgb),
            "active_scene_id": self.active_scene_id,
            "active_scene_speed": self.active_scene_speed,
            "active_hw_mode": self.active_hw_mode,
            "hw_speed": self.hw_speed,
            "ble": self.ble.get_status(),
            "ambilight": self.ambilight.get_config(),
            "audio": self.audio.get_config(),
            "music_studio": self.studio.config,
            "automation": self.automation.get_state(),
            "pc_monitor": self.pc_monitor.get_config(),
            "reactive": self.reactive.get_config(),
            "weather": self.weather.get_config(),
            "pomodoro": self.pomodoro.get_state(),
            "smart": self.smart_watcher.get_state(),
            "alice": self.alice.get_config(),
            "circadian_curve": get_circadian_curve_points(),
            "wifi": self.wifi.get_info(),
            "calibration": {
                "gamma": self.calibration.gamma,
                "soft_toe": self.calibration.soft_toe,
                "r_gain": self.calibration.r_gain,
                "g_gain": self.calibration.g_gain,
                "b_gain": self.calibration.b_gain,
                "channel_order": self.calibration.channel_order,
            },
            "settings": {
                "auto_connect": bool(self.storage.data.get("auto_connect", True)),
                "auto_reconnect": bool(self.storage.data.get("auto_reconnect", True)),
                "auto_bt_reset": bool(self.storage.data.get("auto_bt_reset", False)),
                "minimize_to_tray": bool(self.storage.data.get("minimize_to_tray", True)),
                "hotkeys_enabled": bool(self.storage.data.get("hotkeys_enabled", True)),
                "auto_off_on_lock": bool(self.storage.data.get("auto_off_on_lock", False)),
                "autostart_windows": get_windows_autostart(),
                "wifi_remote_enabled": bool(self.storage.data.get("wifi_remote_enabled", True)),
                "ble_fps": int(self.storage.data.get("ble_fps", 50)),
                "transition_ms": self.transition_ms,
                "ui_theme": self.storage.data.get("ui_theme", "obsidian_signal"),
                "hotkey_scene_ids": list(self.storage.data.get("hotkey_scene_ids", [])),
                "last_device_address": self.storage.data.get("last_device_address", ""),
                "last_device_name": self.storage.data.get("last_device_name", ""),
            },
            "favorite_colors": self.storage.data.get("favorite_colors", []),
            "favorite_scene_ids": self.storage.data.get("favorite_scene_ids", []),
            "scenes": self.storage.get_scenes(),
            "hardware_modes": [{"code": c, "name": n} for c, n in protocol.HARDWARE_MODES],
            "pin_sequences": list(protocol.PIN_SEQUENCES.keys()),
        }

    def get_live_tick(self) -> dict:
        return {
            "power": self.power,
            "mode": self.mode,
            "brightness": self.brightness,
            "active_scene_id": self.active_scene_id,
            "live_hex": rgb_to_hex(*self.current_rgb),
            "live_rgb": list(self.current_rgb),
            "ble": self.ble.get_status(),
            "audio_telemetry": dict(self.audio.telemetry),
            "audio_running": self.audio.is_running(),
            "audio_error": self.audio.last_error,
            "ambilight_running": self.ambilight.is_running(),
            "ambilight_telemetry": self.ambilight.get_telemetry() if self.ambilight.is_running() else None,
            "automation": self.automation.get_state(),
            "pc_monitor_running": self.pc_monitor.is_running(),
            "pc_telemetry": dict(self.pc_monitor.telemetry),
            "reactive_running": self.reactive.is_running(),
            "weather_running": self.weather.is_running(),
            "weather_state": dict(self.weather.state),
            "pomodoro": self.pomodoro.get_state(),
            "idle_active": self.smart_watcher._is_idle,
            "active_profile_id": self.smart_watcher._active_rule_id,
            "mqtt_connected": self.alice._mqtt_connected,
            "alice_history_len": len(self.alice._history),
        }

    # --- BLE ---
    def scan_devices(self, show_all: bool = False) -> List[dict]:
        return self.ble.scan(timeout=5.0, show_all=bool(show_all))

    def connect_device(self, address: str, name: str = "") -> dict:
        if MAC.fullmatch(address.upper()):
            with self._studio_link_lock:
                previous = self._studio_links.pop(address.upper(), None)
                self._studio_link_power.pop(address.upper(), None)
            if previous:
                previous.shutdown()
        self._connect_requested = True
        res = self.ble.connect(address, name, timeout=20.0)
        if res.get("connected"):
            self.storage.data["last_device_address"] = res["address"]
            self.storage.data["last_device_name"] = res["name"]
            self.storage.save()
        return res

    def disconnect_device(self) -> dict:
        return self.ble.disconnect()

    def reset_bluetooth_radio(self) -> dict:
        self._connect_requested = True
        return self.ble.reset_bluetooth_radio(reconnect_after=True)

    def hard_reset_bluetooth(self) -> dict:
        self._connect_requested = True
        return self.ble.hard_reset_bluetooth_usb(reconnect_after=True)

    def get_ble_log(self) -> dict:
        return {
            "events": self.ble.get_events(60),
            "log_path": str(get_log_path()),
        }

    def clear_ble_log(self) -> dict:
        self.ble.clear_events()
        return {"ok": True}

    def open_log_folder(self) -> dict:
        try:
            os.startfile(str(get_config_dir()))
            return {"ok": True, "path": str(get_config_dir())}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_ble_fps(self, fps: int) -> dict:
        applied = self.ble.set_target_fps(int(fps))
        self.storage.data["ble_fps"] = applied
        self.storage.save_debounced()
        return {"ble_fps": applied}

    def set_transition_ms(self, ms: int) -> dict:
        self.transition_ms = max(0, min(1500, int(ms)))
        self.storage.data["transition_ms"] = self.transition_ms
        self.storage.save_debounced()
        return {"transition_ms": self.transition_ms}

    def set_ui_theme(self, theme_id: str) -> dict:
        self.storage.data["ui_theme"] = str(theme_id)
        self.storage.save_debounced()
        return {"ui_theme": self.storage.data["ui_theme"]}

    # --- Power & Solid Color ---
    def set_power(self, on: bool) -> dict:
        want = bool(on)
        self.power = want
        self._power_studio_links(want)
        if not want:
            self.effects.stop()
            self.ambilight.stop()
            self.audio.stop()
            self.pc_monitor.stop()
            self.reactive.stop()
            self.weather.stop()
            self.pomodoro.stop()
            self.automation.cancel_sunrise()
            if self.transition_ms > 20 and self.ble.connected:
                start_c = self.current_rgbf
                self._fader.glide(
                    start_c,
                    (0.0, 0.0, 0.0),
                    min(420, max(180, self.transition_ms)),
                    float(self.brightness),
                    0.0,
                    on_done=lambda: self.ble.send_power(False) if not self.power else None,
                )
            else:
                self._fader.cancel()
                self.ble.send_power(False)
        else:
            self._fader.cancel()
            self.ble.send_power(True)
            threading.Timer(0.06, self._restore_current_output).start()
        return self.get_live_tick()

    def toggle_power(self) -> dict:
        return self.set_power(not self.power)

    def set_solid_color(self, hex_color: str, instant: bool = False) -> dict:
        self._ensure_software_mode_prep()
        self.power = True
        self.mode = "solid"
        self.active_scene_id = None
        r, g, b = hex_to_rgb(hex_color)
        self.solid_rgb = (r, g, b)
        self.storage.data["last_color"] = rgb_to_hex(r, g, b)
        self.storage.save_debounced()
        target = (r / 255.0, g / 255.0, b / 255.0)
        if instant or self.transition_ms <= 20:
            self._emit_fader_frame(target[0], target[1], target[2], None)
        else:
            self._fader.glide(self.current_rgbf, target, self.transition_ms)
        return self.get_live_tick()

    def pick_screen_color(self) -> dict:
        """Grabs the RGB color currently under the mouse cursor (Windows desktop eyedropper)."""
        rgb = pick_pixel_under_cursor()
        if not rgb:
            return {"ok": False}
        hx = rgb_to_hex(*rgb)
        self.set_solid_color(hx)
        return {"ok": True, "hex": hx, "rgb": list(rgb)}

    def set_kelvin(self, kelvin: int) -> dict:
        r, g, b = kelvin_to_rgb(int(kelvin))
        return self.set_solid_color(rgb_to_hex(r, g, b))

    def set_brightness(self, level: int) -> dict:
        self.brightness = max(1, min(100, int(level)))
        self.storage.data["brightness"] = self.brightness
        self.storage.save_debounced()
        if self.power:
            if self.mode == "solid":
                self._fader.cancel()
                self._emit_fader_frame(self.solid_rgb[0] / 255.0, self.solid_rgb[1] / 255.0, self.solid_rgb[2] / 255.0, None)
            elif self.mode == "hardware_mode":
                self._hw_brightness_dirty = True
                self.ble.send_brightness(self.brightness)
            elif self.mode == "circadian":
                r, g, b, _ = compute_circadian_rgb()
                self._emit_software_rgb(r, g, b)
        return self.get_live_tick()

    def set_favorite_colors(self, colors: List[str]) -> List[str]:
        clean = [c for c in colors if isinstance(c, str) and c.startswith("#")][:12]
        self.storage.data["favorite_colors"] = clean
        self.storage.save()
        return clean

    # --- Software Scenes ---
    def start_scene(self, scene_id: str) -> dict:
        scenes = self.storage.get_scenes()
        target = next((s for s in scenes if s.get("id") == scene_id), None)
        if not target:
            return self.get_live_tick()
        self._ensure_software_mode_prep()
        self._begin_crossfade()
        self.power = True
        self.mode = "scene"
        self.active_scene_id = scene_id
        self.active_scene_speed = scene_speed(target, float(target.get("speed", 1.0)))
        self.effects.start(target, speed_override=self.active_scene_speed)
        return self.get_live_tick()

    def preview_scene_live(self, scene: dict) -> dict:
        """Streams an unsaved draft scene directly to the physical strip from the Editor."""
        self._ensure_software_mode_prep()
        self._begin_crossfade(220)
        self.power = True
        self.mode = "scene"
        self.active_scene_id = "__preview__"
        self.active_scene_speed = scene_speed(scene, float(scene.get("speed", 1.0)))
        self.effects.start(scene, speed_override=self.active_scene_speed)
        return self.get_live_tick()

    def stop_scene_preview(self) -> dict:
        if self.active_scene_id == "__preview__":
            return self.set_solid_color(rgb_to_hex(*self.solid_rgb))
        return self.get_live_tick()

    def toggle_favorite_scene(self, scene_id: str) -> List[str]:
        favs = list(self.storage.data.get("favorite_scene_ids", []))
        if scene_id in favs:
            favs.remove(scene_id)
        else:
            favs.insert(0, scene_id)
        self.storage.data["favorite_scene_ids"] = favs[:12]
        self.storage.save()
        return self.storage.data["favorite_scene_ids"]

    def start_quick_scene_by_index(self, idx: int) -> dict:
        pinned = self.storage.data.get("hotkey_scene_ids") or []
        if 0 <= idx < len(pinned) and pinned[idx]:
            scenes = self.storage.get_scenes()
            if any(s.get("id") == pinned[idx] for s in scenes):
                return self.start_scene(pinned[idx])
        scenes = self.storage.get_scenes()
        if 0 <= idx < len(scenes):
            return self.start_scene(scenes[idx]["id"])
        return self.get_live_tick()

    def set_hotkey_scenes(self, scene_ids: List[str]) -> List[str]:
        clean = [str(x) for x in scene_ids[:5]]
        self.storage.data["hotkey_scene_ids"] = clean
        self.storage.save()
        return clean

    def set_scene_speed(self, speed: float) -> dict:
        self.active_scene_speed = self.effects.set_speed(max(0.1, min(4.0, float(speed))))
        return {"speed": self.active_scene_speed}

    def save_scene(self, scene: dict) -> List[dict]:
        if not scene.get("id"):
            scene["id"] = f"custom_{int(time.time() * 1000)}"
        scenes = self.storage.upsert_scene(scene)
        if self.mode == "scene" and self.active_scene_id == scene["id"]:
            self.effects.update_scene(scene)
        return scenes

    def delete_scene(self, scene_id: str) -> List[dict]:
        if self.mode == "scene" and self.active_scene_id == scene_id:
            self.set_solid_color(rgb_to_hex(*self.solid_rgb))
        return self.storage.delete_scene(scene_id)

    def reset_default_scenes(self) -> List[dict]:
        return self.storage.reset_default_scenes()

    def export_scenes(self) -> str:
        return self.storage.export_scenes_json()

    def import_scenes(self, raw_json: str) -> dict:
        try:
            scenes = self.storage.import_scenes_json(raw_json)
            return {"ok": True, "scenes": scenes}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # --- Hardware Controller Modes ---
    def start_hardware_mode(self, mode_code: int) -> dict:
        self._fader.cancel()
        self.effects.stop()
        self.ambilight.stop()
        self.audio.stop()
        self.automation.cancel_sunrise()
        self.power = True
        self.mode = "hardware_mode"
        self.active_scene_id = None
        self.active_hw_mode = int(mode_code)
        self._hw_brightness_dirty = True
        self.ble.send_brightness(self.brightness)
        self.ble.send_mode(self.active_hw_mode)
        self.ble.send_mode_speed(self.hw_speed)
        return self.get_live_tick()

    def set_hardware_speed(self, speed: int) -> dict:
        self.hw_speed = max(0, min(100, int(speed)))
        if self.mode == "hardware_mode":
            self.ble.send_mode_speed(self.hw_speed)
        return {"hw_speed": self.hw_speed}

    # --- Zero-Freeze DXGI Ambilight ---
    def list_monitors(self) -> List[dict]:
        return self.ambilight.list_monitors()

    def start_ambilight(self) -> dict:
        self._ensure_software_mode_prep()
        self._begin_crossfade(260)
        self.power = True
        self.mode = "ambilight"
        self.active_scene_id = None
        self.ambilight.start()
        return self.get_live_tick()

    def toggle_ambilight(self) -> dict:
        if self.mode == "ambilight" and self.ambilight.is_running():
            return self.set_solid_color(rgb_to_hex(*self.solid_rgb))
        return self.start_ambilight()

    def configure_ambilight(self, cfg: dict) -> dict:
        self.ambilight.configure(**cfg)
        self.storage.data["ambilight"].update(cfg)
        self.storage.save_debounced()
        return self.ambilight.get_config()

    def apply_ambilight_preset(self, preset_name: str) -> dict:
        self.ambilight.configure(preset=preset_name)
        cfg = self.ambilight.get_config()
        for k in ("mode", "smoothing", "saturation_boost", "fps", "black_threshold", "min_brightness", "ignore_taskbar"):
            self.storage.data["ambilight"][k] = cfg[k]
        self.storage.save_debounced()
        return cfg

    # --- Audio Sync ---
    def list_audio_devices(self) -> List[dict]:
        return self.audio.list_devices()

    def start_audio(self) -> dict:
        self._ensure_software_mode_prep()
        self.studio.reset(clear_history=True)
        self._begin_crossfade(240)
        self.power = True
        self.mode = "audio"
        self.active_scene_id = None
        self._power_studio_links(True)
        if self._studio_uses_screen(self.studio.config):
            self.ambilight.start()
        self.audio.start()
        return self.get_live_tick()

    def toggle_audio(self) -> dict:
        if self.mode == "audio" and self.audio.is_running():
            return self.set_solid_color(rgb_to_hex(*self.solid_rgb))
        return self.start_audio()

    def yandex_music(self, request: dict) -> dict:
        # Local bridge only. Track information never enters Wi-Fi state or telemetry.
        ym = self.audio.yandex
        if request.get("mode") in ("off", "colors", "auto"):
            ym.configure(request["mode"], self.audio.is_running())
        elif request.get("key") and request["key"] == ym.track.get("key") and "pin" in request:
            pin = request["pin"]
            if pin in AUDIO_REACTION_MODES:
                ym.pins[request["key"]] = pin
            elif pin == "":
                ym.pins.pop(request["key"], None)
        else:
            return ym.status(request.get("known"))
        self.storage.data["yandex_music"] = {"mode": ym.mode, "pins": ym.pins.copy()}
        self.storage.save_debounced()
        return ym.status(request.get("known"))

    def configure_audio(self, cfg: dict) -> dict:
        was_running = self.audio.is_running()
        dev_changed = "device_index" in cfg and cfg["device_index"] != self.audio.device_index
        self.audio.configure(**cfg)
        # Auditioning a band belongs to the current session only.
        config = self.audio.get_config()
        saved = {k: config[k] for k in cfg if k in config and k not in (
            "solo_band", "running", "telemetry", "palettes", "last_error", "active_device_name"
        )}
        if saved:
            self.storage.data["audio"].update(saved)
            self.storage.save_debounced()
        if was_running and dev_changed:
            self.audio.stop()
            self.audio.start()
        return self.audio.get_config()

    # --- Circadian & Timers ---
    def start_circadian(self) -> dict:
        self._ensure_software_mode_prep()
        self.power = True
        self.mode = "circadian"
        self.active_scene_id = None
        r, g, b, bri = compute_circadian_rgb()
        self.brightness = bri
        self._fader.glide(self.current_rgbf, (r / 255.0, g / 255.0, b / 255.0), self.transition_ms)
        return self.get_live_tick()

    def get_circadian_curve(self) -> List[dict]:
        return get_circadian_curve_points()

    def start_sleep_timer(self, minutes: float) -> dict:
        return self.automation.start_sleep_timer(minutes, self.brightness)

    def cancel_sleep_timer(self) -> dict:
        return self.automation.cancel_sleep_timer()

    def configure_alarm(self, enabled: bool, time_str: str, duration_min: int, days_mask: int = 127) -> dict:
        self.storage.data["alarm"] = {
            "enabled": bool(enabled),
            "time": str(time_str),
            "duration_min": int(duration_min),
            "days_mask": int(days_mask),
        }
        self.storage.save()
        return self.automation.configure_alarm(enabled, time_str, duration_min, days_mask)

    def preview_sunrise(self) -> dict:
        self._ensure_software_mode_prep()
        self.power = True
        self.mode = "solid"
        return self.automation.trigger_sunrise_preview(20)

    def cancel_sunrise(self) -> dict:
        self.automation.cancel_sunrise()
        return self.automation.get_state()

    def send_hardware_timer(self, hour: int, minute: int, turn_on: bool, weeks_mask: int, enabled: bool) -> dict:
        self._sync_controller_time()
        pkt = protocol.cmd_hardware_timer(hour, minute, 0, turn_on, weeks_mask, enabled)
        self.ble.send_command(pkt)
        return {"ok": True, "hex": pkt.hex(" ")}

    # --- Calibration & Settings ---
    def update_calibration(self, cal: dict) -> dict:
        self.calibration.gamma = max(0.8, min(3.2, float(cal.get("gamma", self.calibration.gamma))))
        self.calibration.soft_toe = max(0.0, min(0.2, float(cal.get("soft_toe", self.calibration.soft_toe))))
        self.calibration.r_gain = max(0.1, min(1.5, float(cal.get("r_gain", self.calibration.r_gain))))
        self.calibration.g_gain = max(0.1, min(1.5, float(cal.get("g_gain", self.calibration.g_gain))))
        self.calibration.b_gain = max(0.1, min(1.5, float(cal.get("b_gain", self.calibration.b_gain))))
        self.calibration.channel_order = str(cal.get("channel_order", self.calibration.channel_order)).upper()
        self.storage.data["calibration"] = {
            "gamma": self.calibration.gamma,
            "soft_toe": self.calibration.soft_toe,
            "r_gain": self.calibration.r_gain,
            "g_gain": self.calibration.g_gain,
            "b_gain": self.calibration.b_gain,
            "channel_order": self.calibration.channel_order,
        }
        self.storage.save_debounced()
        if self.power and self.mode == "solid":
            self._emit_fader_frame(self.solid_rgb[0] / 255.0, self.solid_rgb[1] / 255.0, self.solid_rgb[2] / 255.0, None)
        return self.storage.data["calibration"]

    def test_calibration_color(self, kind: str) -> dict:
        palette = {"red": "#ff0000", "green": "#00ff00", "blue": "#0000ff", "white": "#ffffff"}
        return self.set_solid_color(palette.get(kind.lower(), "#ffffff"), instant=True)

    def set_hardware_pin_sequence(self, seq_name: str) -> dict:
        self.ble.send_pin_sequence(seq_name)
        return {"ok": True, "sequence": seq_name}

    def get_wifi_info(self) -> dict:
        return self.wifi.get_info()

    # --- Studio 4.0: PC Telemetry, Reactive, Weather, Pomodoro, Alerts, Idle, Multi-App Profiles, Alice, HUD ---

    def start_pc_monitor(self) -> dict:
        self._ensure_software_mode_prep()
        self._begin_crossfade(280)
        self.power = True
        self.mode = "pc_monitor"
        self.active_scene_id = None
        self.pc_monitor.start()
        return self.get_live_tick()

    def configure_pc_monitor(self, cfg: dict) -> dict:
        out = self.pc_monitor.configure(**cfg)
        self.storage.data.setdefault("pc_monitor", {}).update(cfg)
        self.storage.save_debounced()
        return out

    def start_reactive(self) -> dict:
        self._ensure_software_mode_prep()
        self._begin_crossfade(240)
        self.power = True
        self.mode = "reactive"
        self.active_scene_id = None
        self.reactive.start()
        return self.get_live_tick()

    def configure_reactive(self, cfg: dict) -> dict:
        out = self.reactive.configure(**cfg)
        self.storage.data.setdefault("reactive", {}).update(cfg)
        self.storage.save_debounced()
        return out

    def start_weather(self) -> dict:
        self._ensure_software_mode_prep()
        self._begin_crossfade(350)
        self.power = True
        self.mode = "weather"
        self.active_scene_id = None
        self.weather.start()
        return self.get_live_tick()

    def configure_weather(self, city: str) -> dict:
        out = self.weather.configure(city=city)
        self.storage.data.setdefault("weather", {})["city"] = str(city).strip()
        self.storage.save_debounced()
        return out

    def refresh_weather(self) -> dict:
        out = self.weather.refresh_now()
        if out.get("city"):
            self.storage.data.setdefault("weather", {})["city"] = out["city"]
            self.storage.save_debounced()
        return out

    def start_pomodoro(self) -> dict:
        self._ensure_software_mode_prep(keep_pomodoro=True)
        self._begin_crossfade(300)
        self.power = True
        self.mode = "pomodoro"
        self.active_scene_id = None
        self.pomodoro.start()
        return self.get_live_tick()

    def pause_pomodoro(self) -> dict:
        return self.pomodoro.pause()

    def skip_pomodoro(self) -> dict:
        return self.pomodoro.skip()

    def stop_pomodoro(self) -> dict:
        self.pomodoro.stop()
        if self.mode == "pomodoro":
            return self.set_solid_color(rgb_to_hex(*self.solid_rgb))
        return self.get_live_tick()

    def configure_pomodoro(self, work_min: int, break_min: int, cycles: int) -> dict:
        out = self.pomodoro.configure(work_min=work_min, break_min=break_min, cycles=cycles)
        self.storage.data["pomodoro"] = {"work_min": out["work_min"], "break_min": out["break_min"], "cycles": out["total_cycles"]}
        self.storage.save_debounced()
        return out

    def configure_alerts(self, cfg: dict) -> dict:
        out = self.smart_watcher.configure_alerts(cfg)
        self.storage.data["alerts"] = out
        self.storage.save_debounced()
        return out

    def trigger_light_alert(self, color_hex: str = "#00aaff", pulses: int = 2) -> dict:
        """Non-destructive silky alert wave over any running mode — auto-returns smoothly!"""
        if not self.ble.connected:
            return {"ok": False, "skipped": "offline", "color": color_hex, "pulses": pulses}
        def _run() -> None:
            if not self._alert_lock.acquire(blocking=False):
                return
            timer_ok = _win_timer_begin()
            try:
                self._alert_active = True
                target = hex_to_rgbf(color_hex)
                base = self.current_rgbf if self.power else (0.0, 0.0, 0.0)
                n_pulses = max(1, min(4, int(pulses)))
                bri = float(max(65, self.brightness))
                for _ in range(n_pulses):
                    t0 = time.perf_counter()
                    dur = 0.72
                    while True:
                        el = time.perf_counter() - t0
                        if el >= dur:
                            break
                        u = el / dur
                        # Smooth sine bell 0 -> 1 -> 0
                        w = 0.5 - 0.5 * math.cos(2.0 * math.pi * u)
                        c = lerp_oklab_rgbf(base, target, w)
                        or_, og_, ob_ = self.calibration.apply_float(c[0], c[1], c[2], bri)
                        self.ble.send_color_fast(or_, og_, ob_, force=True)
                        time.sleep(0.02)
                # Restore exact current frame smoothly
                if self.power:
                    or_, og_, ob_ = self.calibration.apply_float(
                        self.current_rgbf[0], self.current_rgbf[1], self.current_rgbf[2], float(self.brightness)
                    )
                    self.ble.send_color_fast(or_, og_, ob_, force=True)
                else:
                    self.ble.send_color_fast(0, 0, 0, force=True)
            finally:
                self._alert_active = False
                if timer_ok:
                    _win_timer_end()
                self._alert_lock.release()

        threading.Thread(target=_run, name="LeeeedLightAlert", daemon=True).start()
        return {"ok": True, "color": color_hex, "pulses": pulses}

    def configure_idle(self, cfg: dict) -> dict:
        out = self.smart_watcher.configure_idle(cfg)
        self.storage.data["idle"] = {k: v for k, v in out.items() if k != "is_idle"}
        self.storage.save_debounced()
        return out

    def configure_app_profiles(self, cfg: dict) -> dict:
        out = self.smart_watcher.configure_profiles(cfg)
        self.storage.data["app_profiles"] = {"enabled": out["enabled"], "rules": out["rules"]}
        self.storage.save_debounced()
        return out

    def get_alice_config(self) -> dict:
        return self.alice.get_config()

    def configure_alice(self, cfg: dict) -> dict:
        out = self.alice.configure(cfg, apply_mqtt=True)
        persist_keys = (
            "device_name", "room_name", "token", "expose_mode_switches", "public_url",
            "mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_tls", "mqtt_user", "mqtt_password", "mqtt_prefix",
        )
        self.storage.data["alice"] = {k: out[k] for k in persist_keys if k in out}
        self.storage.save()
        return out

    def regenerate_alice_token(self) -> dict:
        tok = self.alice.regenerate_token()
        self.storage.data.setdefault("alice", {})["token"] = tok
        self.storage.save()
        return self.alice.get_config()

    def test_alice_command(self, cmd: str, value: str = "") -> dict:
        res = self.alice.execute_simple_command("Тест Алисы", cmd, value)
        res["alice"] = self.alice.get_config()
        return res

    def toggle_overlay(self) -> dict:
        if self._overlay_toggler:
            try:
                self._overlay_toggler()
                return {"ok": True}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": False}

    def update_settings(self, cfg: dict) -> dict:
        for key in (
            "auto_connect",
            "auto_reconnect",
            "auto_bt_reset",
            "minimize_to_tray",
            "hotkeys_enabled",
            "auto_off_on_lock",
            "wifi_remote_enabled",
        ):
            if key in cfg:
                self.storage.data[key] = bool(cfg[key])

        if "ble_fps" in cfg:
            applied = self.ble.set_target_fps(int(cfg["ble_fps"]))
            self.storage.data["ble_fps"] = applied
        if "transition_ms" in cfg:
            self.transition_ms = max(0, min(1500, int(cfg["transition_ms"])))
            self.storage.data["transition_ms"] = self.transition_ms
        if "auto_apps_enabled" in cfg or "ambilight_apps" in cfg:
            aa = self.storage.data.setdefault("auto_apps", {"enabled": False, "ambilight_apps": []})
            if "auto_apps_enabled" in cfg:
                aa["enabled"] = bool(cfg["auto_apps_enabled"])
            if "ambilight_apps" in cfg and isinstance(cfg["ambilight_apps"], list):
                aa["ambilight_apps"] = [str(x).strip().lower() for x in cfg["ambilight_apps"] if str(x).strip()]
            self.automation.configure_auto_apps(aa["enabled"], aa["ambilight_apps"])

        if "autostart_windows" in cfg:
            set_windows_autostart(bool(cfg["autostart_windows"]))

        if "wifi_remote_enabled" in cfg:
            if bool(cfg["wifi_remote_enabled"]):
                self.wifi.start()
            else:
                self.wifi.stop()

        self.ble.auto_reconnect = bool(self.storage.data.get("auto_reconnect", True))
        self.ble.auto_bt_reset = bool(self.storage.data.get("auto_bt_reset", False))
        self.automation.set_auto_lock(bool(self.storage.data.get("auto_off_on_lock", False)))
        if self._hotkey_setter:
            self._hotkey_setter(bool(self.storage.data.get("hotkeys_enabled", True)))
        self.storage.save()
        return {
            "auto_connect": bool(self.storage.data.get("auto_connect", True)),
            "auto_reconnect": bool(self.storage.data.get("auto_reconnect", True)),
            "auto_bt_reset": bool(self.storage.data.get("auto_bt_reset", False)),
            "minimize_to_tray": bool(self.storage.data.get("minimize_to_tray", True)),
            "hotkeys_enabled": bool(self.storage.data.get("hotkeys_enabled", True)),
            "auto_off_on_lock": bool(self.storage.data.get("auto_off_on_lock", False)),
            "autostart_windows": get_windows_autostart(),
            "wifi_remote_enabled": self.wifi.is_running(),
            "ble_fps": self.ble._target_fps,
            "transition_ms": self.transition_ms,
            "wifi": self.wifi.get_info(),
        }

    def shutdown(self) -> None:
        self.storage.flush()
        self._fader.cancel()
        self.effects.stop()
        self.ambilight.stop()
        self.audio.shutdown()
        self.pc_monitor.stop()
        self.reactive.stop()
        self.weather.stop()
        self.pomodoro.stop()
        self.smart_watcher.shutdown()
        self.alice.shutdown()
        self.wifi.stop()
        self.automation.shutdown()
        self.ble.shutdown()
        with self._studio_link_lock:
            links = list(self._studio_links.values())
            self._studio_links.clear()
            self._studio_link_power.clear()
        for link in links:
            link.shutdown()
