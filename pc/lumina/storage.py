"""Persistent settings, scenes, calibration, and Windows autostart storage for LuminaLED v2."""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List

try:
    import winreg
except Exception:
    winreg = None  # type: ignore[assignment]

DEFAULT_SCENES_PATH = Path(__file__).resolve().parents[2] / "shared" / "default_scenes.json"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "leeeed"


def get_config_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) / "LuminaLED" if appdata else Path.home() / ".luminaled"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _config_dir() -> Path:
    return get_config_dir()


def get_log_path() -> Path:
    return get_config_dir() / "leeeed.log"


def _load_default_scenes() -> List[dict]:
    candidates = [
        DEFAULT_SCENES_PATH,
        Path(__file__).resolve().parent / "default_scenes.json",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, Path(meipass) / "shared" / "default_scenes.json")

    for p in candidates:
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
    return []


def get_windows_autostart() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except Exception:
        return False


def set_windows_autostart(enabled: bool) -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}"'
                else:
                    pyw = Path(sys.executable).with_name("pythonw.exe")
                    runner = pyw if pyw.exists() else Path(sys.executable)
                    run_py = Path(__file__).resolve().parents[1] / "run.py"
                    cmd = f'"{runner}" "{run_py}"'
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        return get_windows_autostart()
    except Exception:
        return False


DEFAULT_CONFIG: Dict[str, Any] = {
    "config_version": 5,
    "last_device_address": "",
    "last_device_name": "",
    "auto_connect": True,
    "auto_reconnect": True,
    "auto_bt_reset": False,
    "minimize_to_tray": True,
    "hotkeys_enabled": True,
    "auto_off_on_lock": False,
    "wifi_remote_enabled": True,
    "wifi_remote_port": 18477,
    "ble_fps": 50,
    "transition_ms": 360,
    "ui_theme": "obsidian_signal",
    "favorite_scene_ids": [
        "new_year_gradient",
        "rouge_room",
        "passion_night",
        "sunny_day",
        "deep_space",
        "lava_lamp",
    ],
    "hotkey_scene_ids": [
        "new_year_gradient",
        "new_year_red_blue",
        "new_year_dawn",
        "fireplace",
        "aurora",
    ],
    "brightness": 100,
    "last_color": "#ff1e42",
    "favorite_colors": [
        "#ff0026",
        "#0048ff",
        "#00e5ff",
        "#00e676",
        "#ffaa00",
        "#9d00ff",
        "#ff0099",
        "#ffe4b5",
    ],
    "calibration": {
        "gamma": 1.75,
        "soft_toe": 0.055,
        "r_gain": 1.0,
        "g_gain": 1.0,
        "b_gain": 1.0,
        "channel_order": "RGB",
    },
    "alarm": {
        "enabled": False,
        "time": "07:30",
        "duration_min": 15,
        "days_mask": 127,
    },
    "ambilight": {
        "monitor_index": 1,
        "mode": "vibrant",
        "zone": "full",
        "smoothing": 0.68,
        "saturation_boost": 1.35,
        "min_brightness": 0.04,
        "black_threshold": 0.04,
        "ignore_taskbar": True,
        "fps": 15,
    },
    "audio": {
        "band_gains": [1.0] * 16,
        "kick_gain": 1.0,
        "snare_gain": 1.0,
        "hat_gain": 1.0,
        "ride_gain": 1.0,
        "crash_gain": 1.0,
        "sub_kick": True,
        "palette_id": "new_year",
        "sensitivity": 1.35,
        "smoothing": 0.42,
        "min_floor": 0.08,
        "reaction_mode": "bass_punch",
        "delay_ms": 0,
        "silence_return": True,
        "silence_color": "#1a1438",
        "use_palette_colors": True,
        "custom_bass": "#ff0026",
        "custom_mid": "#8c00ff",
        "custom_high": "#00b7ff",
    },
    "auto_apps": {
        "enabled": False,
        "ambilight_apps": ["vlc.exe", "mpv.exe", "mpc-hc64.exe", "cyberpunk2077.exe", "cs2.exe", "dota2.exe"],
    },
    "pc_monitor": {
        "metric": "gpu_temp",
        "cool_temp": 40,
        "hot_temp": 82,
        "pulse_hot": True,
    },
    "reactive": {
        "style": "neon_wave",
        "base_color": "#161038",
        "accent_color": "#00e5ff",
        "sensitivity": 1.0,
        "decay": 0.88,
        "react_keyboard": True,
        "react_mouse": True,
    },
    "weather": {
        "city": "",
    },
    "pomodoro": {
        "work_min": 25,
        "break_min": 5,
        "cycles": 4,
    },
    "alerts": {
        "enabled": False,
        "pulses": 2,
        "apps": {
            "telegram": {"name": "Telegram", "enabled": True, "color": "#00aaff"},
            "discord": {"name": "Discord", "enabled": True, "color": "#7c5cff"},
            "steam": {"name": "Steam", "enabled": False, "color": "#00e5ff"},
            "whatsapp": {"name": "WhatsApp", "enabled": False, "color": "#00e676"},
        },
    },
    "idle": {
        "enabled": False,
        "minutes": 10,
        "dim_level": 15,
        "skip_fullscreen": True,
    },
    "app_profiles": {
        "enabled": False,
        "rules": [
            {"id": "rule_media", "name": "Игры и кино → Ambilight", "enabled": True, "apps": ["vlc.exe", "mpv.exe", "mpc-hc64.exe", "cyberpunk2077.exe", "cs2.exe", "dota2.exe"], "action": "ambilight", "value": ""},
            {"id": "rule_music", "name": "Музыка → Цветомузыка", "enabled": False, "apps": ["spotify.exe", "yandexmusic.exe", "aimp.exe", "foobar2000.exe"], "action": "audio", "value": ""},
            {"id": "rule_work", "name": "Работа → Глубокий фокус", "enabled": False, "apps": ["code.exe", "pycharm64.exe", "idea64.exe", "devenv.exe"], "action": "scene", "value": "deep_focus"},
        ],
    },
    "alice": {
        "device_name": "Подсветка",
        "room_name": "Комната",
        "token": "",
        "expose_mode_switches": True,
        "public_url": "",
        "mqtt_enabled": False,
        "mqtt_host": "",
        "mqtt_port": 1883,
        "mqtt_tls": False,
        "mqtt_user": "",
        "mqtt_password": "",
        "mqtt_prefix": "leeeed",
    },
}


class Storage:
    def __init__(self) -> None:
        self.path = _config_dir() / "config.json"
        self._lock = threading.Lock()
        self._save_timer: threading.Timer | None = None
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        defaults = _load_default_scenes()
        cfg["scenes"] = defaults
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                prev_ver = int(saved.get("config_version", 2))
                for k, v in saved.items():
                    if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                        cfg[k].update(v)
                    else:
                        cfg[k] = v
                if not cfg.get("scenes"):
                    cfg["scenes"] = defaults
                if prev_ver < 4:
                    cfg["favorite_scene_ids"] = list(DEFAULT_CONFIG["favorite_scene_ids"])
                    if cfg["calibration"].get("gamma") == 1.9:
                        cfg["calibration"]["gamma"] = 1.75
                    if cfg["ambilight"].get("fps") == 20:
                        cfg["ambilight"]["fps"] = 15
                    if cfg["audio"].get("reaction_mode") == "wave":
                        cfg["audio"]["reaction_mode"] = "bass_punch"
                if prev_ver < 5 and defaults:
                    stock = {scene["id"]: scene for scene in defaults}
                    custom = []
                    for scene in cfg["scenes"]:
                        preset = stock.get(scene.get("id"))
                        if preset is None:
                            custom.append(scene)
                        elif (scene.get("name") != preset["name"]
                              or scene.get("description") == "Свой генератор эффекта"
                              or str(scene.get("description")).endswith(" цветовых узлов")):
                            # The editor can save a modified template under its original ID.
                            stock[scene["id"]] = scene
                    cfg["scenes"] = custom + list(stock.values())
                    cfg["config_version"] = 5
            except Exception:
                pass
        return cfg

    def save(self) -> None:
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._write_now()

    def save_debounced(self, delay: float = 0.45) -> None:
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
            self._save_timer = threading.Timer(delay, self._write_debounced)
            self._save_timer.daemon = True
            self._save_timer.start()

    def _write_debounced(self) -> None:
        with self._lock:
            self._save_timer = None
            self._write_now()

    def save_for_update(self) -> None:
        """Do not close the app for an update if its settings cannot be saved."""
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._write_now(strict=True)

    def _write_now(self, *, strict: bool = False) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            if strict:
                raise

    def flush(self) -> None:
        self.save()

    def get_scenes(self) -> List[dict]:
        return list(self.data.get("scenes", []))

    def upsert_scene(self, scene: dict) -> List[dict]:
        scenes = self.get_scenes()
        sid = scene.get("id")
        replaced = False
        for i, s in enumerate(scenes):
            if s.get("id") == sid:
                scenes[i] = scene
                replaced = True
                break
        if not replaced:
            scenes.insert(0, scene)
        self.data["scenes"] = scenes
        self.save()
        return scenes

    def delete_scene(self, scene_id: str) -> List[dict]:
        scenes = [s for s in self.get_scenes() if s.get("id") != scene_id]
        self.data["scenes"] = scenes
        self.save()
        return scenes

    def reset_default_scenes(self) -> List[dict]:
        defaults = _load_default_scenes()
        existing_ids = {s["id"] for s in self.get_scenes()}
        scenes = self.get_scenes()
        for d in defaults:
            if d["id"] not in existing_ids:
                scenes.append(d)
        self.data["scenes"] = scenes
        self.save()
        return scenes

    def export_scenes_json(self) -> str:
        return json.dumps(self.get_scenes(), ensure_ascii=False, indent=2)

    def import_scenes_json(self, raw_json: str) -> List[dict]:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            raise ValueError("Ожидался JSON-массив сцен или объект сцены")
        scenes = self.get_scenes()
        by_id = {s.get("id"): idx for idx, s in enumerate(scenes)}
        for sc in parsed:
            if not isinstance(sc, dict) or not sc.get("name"):
                continue
            sid = sc.get("id") or f"import_{abs(hash(sc['name'])) % 100000}"
            sc["id"] = sid
            if sid in by_id:
                scenes[by_id[sid]] = sc
            else:
                scenes.insert(0, sc)
        self.data["scenes"] = scenes
        self.save()
        return scenes
