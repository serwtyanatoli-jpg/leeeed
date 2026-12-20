"""Yandex Alice integration for leeeed 4.0:
1. Official Yandex Smart Home v1.0 Skill Backend + OAuth2 Account Linking (private skill on dialogs.yandex.ru)
2. Simple Token-Protected HTTP Webhooks (/hook?token=... for Domovenok Kuzya / Shortcuts)
3. Built-in MQTT Client Bridge (WQTT.RU / Mosquitto — zero tunnels or port forwarding needed!)
"""
from __future__ import annotations

import collections
import colorsys
import datetime
import json
import logging
import secrets
import threading
import time
import urllib.parse
from typing import Any, Deque, Dict, List, Optional, Tuple

log = logging.getLogger("leeeed.alice")

try:
    import paho.mqtt.client as mqtt  # type: ignore

    _HAS_MQTT = True
except Exception:
    mqtt = None  # type: ignore[assignment]
    _HAS_MQTT = False


# Maps official Yandex Smart Home `color_scene` IDs directly to leeeed's curated scenes!
YANDEX_SCENE_MAP: Dict[str, str] = {
    "romance": "rouge_room",
    "party": "liquid_plasma",
    "sunset": "blush_sunset",
    "sunrise": "new_year_dawn",
    "candle": "candle_date",
    "ocean": "ocean_breeze",
    "garland": "christmas_garland",
    "reading": "reading_warm",
    "night": "after_midnight",
    "neon": "neon_rain",
    "lava_lamp": "lava_lamp",
    "fantasy": "deep_space",
    "jungle": "enchanted_fireflies",
    "alarm": "heartbeat_pulse",
    "rest": "evening_cozy",
    "siren": "new_year_red_blue",
}


def _parse_any_color(raw: str) -> Optional[str]:
    """Parses #RRGGBB, RRGGBB, 'R,G,B', 24-bit int, or JSON {r,g,b}/{h,s,v} into #rrggbb."""
    s = (raw or "").strip()
    if not s:
        return None
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if "r" in obj and "g" in obj and "b" in obj:
                return f"#{int(obj['r'])&255:02x}{int(obj['g'])&255:02x}{int(obj['b'])&255:02x}"
            if "h" in obj and "s" in obj:
                h = float(obj["h"]) / 360.0
                sv = float(obj["s"]) / 100.0
                vv = float(obj.get("v", 100)) / 100.0
                r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, sv)), max(0.0, min(1.0, vv)))
                return f"#{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"
        except Exception:
            return None
    if s.startswith("#") and len(s) == 7:
        try:
            int(s[1:], 16)
            return s.lower()
        except ValueError:
            return None
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return "#" + s.lower()
    if "," in s:
        parts = [p.strip() for p in s.split(",")]
        if len(parts) == 3:
            try:
                a, b, c = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
                return f"#{max(0,min(255,a)):02x}{max(0,min(255,b)):02x}{max(0,min(255,c)):02x}"
            except Exception:
                pass
    if s.isdigit():
        val = int(s)
        r = (val >> 16) & 255
        g = (val >> 8) & 255
        b = val & 255
        return f"#{r:02x}{g:02x}{b:02x}"
    return None


class AliceBridge:
    """Unified Yandex Alice Smart Home + Webhook + MQTT (WQTT.RU) bridge for LuminaController."""

    def __init__(self, controller: Any) -> None:
        self._ctrl = controller
        self._lock = threading.Lock()
        self._history: Deque[dict] = collections.deque(maxlen=30)

        # Config (hydrated from storage)
        self.device_name: str = "Подсветка"
        self.room_name: str = "Комната"
        self.token: str = secrets.token_hex(16)
        self.expose_mode_switches: bool = True
        self.public_url: str = ""  # Optional user's tunnel URL (https://xxx.tuna.am / cloudpub / trycloudflare)

        # OAuth short-lived auth codes
        self._auth_codes: Dict[str, float] = {}

        # MQTT (WQTT.RU / custom broker)
        self.mqtt_enabled: bool = False
        self.mqtt_host: str = ""
        self.mqtt_port: int = 1883
        self.mqtt_tls: bool = False
        self.mqtt_user: str = ""
        self.mqtt_password: str = ""
        self.mqtt_prefix: str = "leeeed"
        self._mqtt_client: Any = None
        self._mqtt_connected: bool = False
        self._mqtt_error: str = ""
        self._last_pub_state: Tuple = ()
        self._pub_stop = threading.Event()
        self._pub_thread: Optional[threading.Thread] = None

    def _record(self, source: str, text: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._history.append({"ts": ts, "source": source, "text": text})
        log.info("[%s] %s", source, text)

    def configure(self, cfg: dict, apply_mqtt: bool = True) -> dict:
        need_mqtt_restart = False
        with self._lock:
            if "device_name" in cfg and str(cfg["device_name"]).strip():
                self.device_name = str(cfg["device_name"]).strip()[:40]
            if "room_name" in cfg and str(cfg["room_name"]).strip():
                self.room_name = str(cfg["room_name"]).strip()[:40]
            if "token" in cfg and str(cfg["token"]).strip():
                self.token = str(cfg["token"]).strip()
            if "expose_mode_switches" in cfg:
                self.expose_mode_switches = bool(cfg["expose_mode_switches"])
            if "public_url" in cfg:
                self.public_url = str(cfg["public_url"] or "").strip().rstrip("/")

            mqtt_keys = ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_tls", "mqtt_user", "mqtt_password", "mqtt_prefix")
            for k in mqtt_keys:
                if k in cfg:
                    old_v = getattr(self, k)
                    if k == "mqtt_port":
                        new_v = max(1, min(65535, int(cfg[k] or 1883)))
                    elif k in ("mqtt_enabled", "mqtt_tls"):
                        new_v = bool(cfg[k])
                    else:
                        new_v = str(cfg[k] or "").strip()
                    if k == "mqtt_prefix" and not new_v:
                        new_v = "leeeed"
                    if new_v != old_v:
                        setattr(self, k, new_v)
                        need_mqtt_restart = True

        if apply_mqtt and need_mqtt_restart:
            self.restart_mqtt()
        return self.get_config()

    def regenerate_token(self) -> str:
        with self._lock:
            self.token = secrets.token_hex(16)
            return self.token

    def get_config(self) -> dict:
        with self._lock:
            base = self.public_url or f"https://YOUR-TUNNEL-URL"
            tok = self.token
            prefix = self.mqtt_prefix
            return {
                "device_name": self.device_name,
                "room_name": self.room_name,
                "token": tok,
                "expose_mode_switches": self.expose_mode_switches,
                "public_url": self.public_url,
                "yandex_urls": {
                    "endpoint": f"{base}/yandex",
                    "auth": f"{base}/yandex/oauth/authorize",
                    "token": f"{base}/yandex/oauth/token",
                    "client_id": "leeeed-alice",
                    "client_secret": tok,
                },
                "webhook_examples": {
                    "on": f"{base}/hook?token={tok}&cmd=on",
                    "off": f"{base}/hook?token={tok}&cmd=off",
                    "rouge": f"{base}/hook?token={tok}&cmd=scene&value=rouge_room",
                    "ambilight": f"{base}/hook?token={tok}&cmd=ambilight",
                    "audio": f"{base}/hook?token={tok}&cmd=audio",
                    "color": f"{base}/hook?token={tok}&cmd=color&value=ff0044",
                },
                "mqtt_available": _HAS_MQTT,
                "mqtt_enabled": self.mqtt_enabled,
                "mqtt_host": self.mqtt_host,
                "mqtt_port": self.mqtt_port,
                "mqtt_tls": self.mqtt_tls,
                "mqtt_user": self.mqtt_user,
                "mqtt_password": self.mqtt_password,
                "mqtt_prefix": prefix,
                "mqtt_connected": self._mqtt_connected,
                "mqtt_error": self._mqtt_error,
                "mqtt_topics": {
                    "power_set": f"{prefix}/power/set",
                    "power_state": f"{prefix}/power",
                    "brightness_set": f"{prefix}/brightness/set",
                    "brightness_state": f"{prefix}/brightness",
                    "color_set": f"{prefix}/color/set",
                    "color_state": f"{prefix}/color",
                    "scene_set": f"{prefix}/scene/set",
                    "mode_set": f"{prefix}/mode/set",
                },
                "history": list(self._history),
            }

    # ==================== YANDEX SMART HOME OAUTH 2.0 ====================

    def render_oauth_page(self, query: Dict[str, List[str]]) -> str:
        redirect_uri = (query.get("redirect_uri") or [""])[0]
        state = (query.get("state") or [""])[0]
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._auth_codes[code] = time.time() + 300.0
            # Prune expired
            now = time.time()
            self._auth_codes = {k: v for k, v in self._auth_codes.items() if v > now}

        sep = "&" if "?" in redirect_uri else "?"
        target = f"{redirect_uri}{sep}code={urllib.parse.quote(code)}&state={urllib.parse.quote(state)}" if redirect_uri else "#"
        return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>leeeed × Яндекс Алиса</title>
<style>
  body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#050608;color:#f3f5fa;font-family:system-ui,-apple-system,sans-serif;padding:20px;}}
  .card{{max-width:400px;width:100%;padding:28px;border-radius:20px;background:#0d1018;border:1px solid rgba(255,255,255,.12);box-shadow:0 24px 60px rgba(0,0,0,.65);text-align:center;}}
  .diodes{{display:inline-flex;gap:8px;padding:10px 16px;border-radius:999px;background:#06080d;border:1px solid rgba(255,255,255,.08);margin-bottom:16px;}}
  .diodes span{{width:10px;height:10px;border-radius:50%;}}
  h1{{margin:0 0 8px;font-size:20px;}} p{{margin:0 0 22px;color:#8e98b0;font-size:14px;line-height:1.5;}}
  a.btn{{display:block;padding:13px 18px;border-radius:12px;background:linear-gradient(135deg,#ff1644,#8c1eff);color:#fff;text-decoration:none;font-weight:700;font-size:15px;}}
</style></head><body><div class="card">
  <div class="diodes">
    <span style="background:#ff1644;box-shadow:0 0 10px #ff1644"></span>
    <span style="background:#b01eff;box-shadow:0 0 10px #b01eff"></span>
    <span style="background:#1c76ff;box-shadow:0 0 10px #1c76ff"></span>
    <span style="background:#00e6ff;box-shadow:0 0 10px #00e6ff"></span>
  </div>
  <h1>Связать leeeed с Алисой</h1>
  <p>Разрешить Яндекс Умному дому управлять вашей светодиодной лентой <strong>{self.device_name}</strong>, яркостью, цветами и сценами на этом ПК?</p>
  <a class="btn" href="{target}">Разрешить доступ</a>
</div></body></html>"""

    def exchange_oauth_token(self, raw_body: str, content_type: str = "") -> Tuple[int, dict]:
        params: Dict[str, str] = {}
        if "application/json" in (content_type or "").lower():
            try:
                params = json.loads(raw_body or "{}")
            except Exception:
                params = {}
        else:
            parsed = urllib.parse.parse_qs(raw_body or "")
            params = {k: v[0] for k, v in parsed.items() if v}

        code = params.get("code", "")
        with self._lock:
            valid = code in self._auth_codes and self._auth_codes[code] > time.time()
            if valid:
                del self._auth_codes[code]
            tok = self.token
        if not valid and params.get("grant_type") != "refresh_token":
            return 400, {"error": "invalid_grant"}
        self._record("Алиса OAuth", "Аккаунт Яндекс Умного дома успешно привязан!")
        return 200, {
            "access_token": tok,
            "refresh_token": tok,
            "token_type": "bearer",
            "expires_in": 315360000,
        }

    def verify_bearer(self, auth_header: str) -> bool:
        if not auth_header:
            return False
        parts = auth_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        with self._lock:
            return secrets.compare_digest(parts[1].strip(), self.token)

    # ==================== YANDEX SMART HOME v1.0 PROTOCOL ====================

    def _current_rgb_int(self) -> int:
        r, g, b = self._ctrl.current_rgb
        return ((int(r) & 255) << 16) | ((int(g) & 255) << 8) | (int(b) & 255)

    def handle_yandex_devices(self, request_id: str) -> dict:
        with self._lock:
            dev_name = self.device_name
            room = self.room_name
            switches = self.expose_mode_switches

        scenes_list = [{"id": sid} for sid in YANDEX_SCENE_MAP.keys()]
        devices: List[dict] = [
            {
                "id": "leeeed-strip",
                "name": dev_name,
                "description": "Светодиодная RGB-лента ELK-BLEDOM через leeeed",
                "room": room,
                "type": "devices.types.light.strip",
                "capabilities": [
                    {"type": "devices.capabilities.on_off", "retrievable": True},
                    {
                        "type": "devices.capabilities.range",
                        "retrievable": True,
                        "parameters": {
                            "instance": "brightness",
                            "unit": "unit.percent",
                            "range": {"min": 1, "max": 100, "precision": 1},
                        },
                    },
                    {
                        "type": "devices.capabilities.color_setting",
                        "retrievable": True,
                        "parameters": {
                            "color_model": "rgb",
                            "temperature_k": {"min": 2000, "max": 6500},
                            "color_scene": {"scenes": scenes_list},
                        },
                    },
                ],
                "device_info": {
                    "manufacturer": "leeeed",
                    "model": "ELK-BLEDOM RGB 4.0",
                    "sw_version": "4.0.0",
                },
            }
        ]
        if switches:
            for sw_id, sw_name, sw_desc in (
                ("leeeed-ambilight", "Режим кино", "DXGI Ambilight по экрану ПК"),
                ("leeeed-audio", "Цветомузыка", "Синхронизация ленты со звуком ПК"),
                ("leeeed-rouge", "Красная комната", "Романтический сценарий Rouge"),
                ("leeeed-weather", "Живая погода", "Подсветка под реальную погоду за окном"),
            ):
                devices.append(
                    {
                        "id": sw_id,
                        "name": sw_name,
                        "description": sw_desc,
                        "room": room,
                        "type": "devices.types.switch",
                        "capabilities": [{"type": "devices.capabilities.on_off", "retrievable": True}],
                        "device_info": {"manufacturer": "leeeed", "model": "Virtual Mode Switch", "sw_version": "4.0.0"},
                    }
                )
        self._record("Алиса API", f"Список устройств синхронизирован ({len(devices)} шт.)")
        return {"request_id": request_id, "payload": {"user_id": "leeeed-owner", "devices": devices}}

    def _query_device_state(self, dev_id: str) -> dict:
        if dev_id == "leeeed-strip":
            return {
                "id": dev_id,
                "capabilities": [
                    {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": bool(self._ctrl.power)}},
                    {
                        "type": "devices.capabilities.range",
                        "state": {"instance": "brightness", "value": int(self._ctrl.brightness)},
                    },
                    {
                        "type": "devices.capabilities.color_setting",
                        "state": {"instance": "rgb", "value": self._current_rgb_int()},
                    },
                ],
            }
        mode_map = {
            "leeeed-ambilight": self._ctrl.power and self._ctrl.mode == "ambilight",
            "leeeed-audio": self._ctrl.power and self._ctrl.mode == "audio",
            "leeeed-rouge": self._ctrl.power and self._ctrl.mode == "scene" and self._ctrl.active_scene_id == "rouge_room",
            "leeeed-weather": self._ctrl.power and self._ctrl.mode == "weather",
        }
        return {
            "id": dev_id,
            "capabilities": [
                {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": bool(mode_map.get(dev_id, False))}}
            ],
        }

    def handle_yandex_query(self, request_id: str, body: dict) -> dict:
        devs = body.get("devices") or []
        return {
            "request_id": request_id,
            "payload": {"devices": [self._query_device_state(str(d.get("id", ""))) for d in devs]},
        }

    def handle_yandex_action(self, request_id: str, body: dict) -> dict:
        req_devs = (body.get("payload") or {}).get("devices") or []
        out_devs: List[dict] = []
        for d in req_devs:
            dev_id = str(d.get("id", ""))
            cap_results: List[dict] = []
            for cap in d.get("capabilities") or []:
                ctype = str(cap.get("type", ""))
                st = cap.get("state") or {}
                inst = str(st.get("instance", ""))
                val = st.get("value")
                rel = bool(st.get("relative", False))
                try:
                    self._execute_yandex_capability(dev_id, ctype, inst, val, rel)
                    cap_results.append({
                        "type": ctype,
                        "state": {"instance": inst, "action_result": {"status": "DONE"}},
                    })
                except Exception as exc:
                    cap_results.append({
                        "type": ctype,
                        "state": {
                            "instance": inst,
                            "action_result": {"status": "ERROR", "error_code": "INTERNAL_ERROR", "error_message": str(exc)},
                        },
                    })
            out_devs.append({"id": dev_id, "capabilities": cap_results})
        return {"request_id": request_id, "payload": {"devices": out_devs}}

    def _execute_yandex_capability(self, dev_id: str, ctype: str, inst: str, val: Any, relative: bool) -> None:
        if dev_id == "leeeed-strip":
            if ctype == "devices.capabilities.on_off" and inst == "on":
                self._ctrl.set_power(bool(val))
                self._record("Алиса", "Включить ленту" if val else "Выключить ленту")
            elif ctype == "devices.capabilities.range" and inst == "brightness":
                new_b = int(self._ctrl.brightness + int(val)) if relative else int(val)
                new_b = max(1, min(100, new_b))
                self._ctrl.set_brightness(new_b)
                self._record("Алиса", f"Яркость {new_b}%")
            elif ctype == "devices.capabilities.color_setting":
                if inst == "rgb":
                    iv = int(val)
                    hx = f"#{(iv>>16)&255:02x}{(iv>>8)&255:02x}{iv&255:02x}"
                    self._ctrl.set_solid_color(hx)
                    self._record("Алиса", f"Цвет {hx.upper()}")
                elif inst == "temperature_k":
                    k = max(1800, min(9000, int(val)))
                    self._ctrl.set_kelvin(k)
                    self._record("Алиса", f"Оттенок белого {k}K")
                elif inst == "scene":
                    sc_id = YANDEX_SCENE_MAP.get(str(val), "new_year_gradient")
                    self._ctrl.start_scene(sc_id)
                    self._record("Алиса", f"Сцена «{val}» → {sc_id}")
        elif ctype == "devices.capabilities.on_off" and inst == "on":
            turn_on = bool(val)
            if dev_id == "leeeed-ambilight":
                if turn_on:
                    self._ctrl.start_ambilight()
                else:
                    self._ctrl.set_solid_color(f"#{self._ctrl.solid_rgb[0]:02x}{self._ctrl.solid_rgb[1]:02x}{self._ctrl.solid_rgb[2]:02x}")
                self._record("Алиса", "Режим кино (Ambilight) ВКЛ" if turn_on else "Режим кино ВЫКЛ")
            elif dev_id == "leeeed-audio":
                if turn_on:
                    self._ctrl.start_audio()
                else:
                    self._ctrl.set_solid_color(f"#{self._ctrl.solid_rgb[0]:02x}{self._ctrl.solid_rgb[1]:02x}{self._ctrl.solid_rgb[2]:02x}")
                self._record("Алиса", "Цветомузыка ВКЛ" if turn_on else "Цветомузыка ВЫКЛ")
            elif dev_id == "leeeed-rouge":
                if turn_on:
                    self._ctrl.start_scene("rouge_room")
                else:
                    self._ctrl.set_power(False)
                self._record("Алиса", "Красная комната ВКЛ" if turn_on else "Красная комната ВЫКЛ")
            elif dev_id == "leeeed-weather":
                if turn_on:
                    self._ctrl.start_weather()
                else:
                    self._ctrl.set_solid_color(f"#{self._ctrl.solid_rgb[0]:02x}{self._ctrl.solid_rgb[1]:02x}{self._ctrl.solid_rgb[2]:02x}")
                self._record("Алиса", "Живая погода ВКЛ" if turn_on else "Живая погода ВЫКЛ")

    # ==================== SIMPLE HTTP WEBHOOK (/hook) ====================

    def handle_webhook(self, query: Dict[str, List[str]]) -> Tuple[int, dict]:
        tok = (query.get("token") or [""])[0]
        with self._lock:
            expected = self.token
        if not tok or not secrets.compare_digest(tok, expected):
            return 403, {"ok": False, "error": "Invalid webhook token"}

        cmd = ((query.get("cmd") or query.get("action") or [""])[0]).strip().lower()
        val = ((query.get("value") or query.get("v") or [""])[0]).strip()
        return 200, self.execute_simple_command("Webhook", cmd, val)

    def execute_simple_command(self, source: str, cmd: str, val: str = "") -> dict:
        c = cmd.strip().lower()
        if c in ("on", "1", "true"):
            self._ctrl.set_power(True)
            self._record(source, "Включить ленту")
        elif c in ("off", "0", "false"):
            self._ctrl.set_power(False)
            self._record(source, "Выключить ленту")
        elif c == "toggle":
            self._ctrl.toggle_power()
            self._record(source, "Переключить питание")
        elif c == "brightness":
            b = max(1, min(100, int(float(val or 100))))
            self._ctrl.set_brightness(b)
            self._record(source, f"Яркость {b}%")
        elif c == "color":
            hx = _parse_any_color(val)
            if hx:
                self._ctrl.set_solid_color(hx)
                self._record(source, f"Цвет {hx.upper()}")
        elif c == "kelvin":
            k = max(1800, min(9000, int(float(val or 4000))))
            self._ctrl.set_kelvin(k)
            self._record(source, f"Белый {k}K")
        elif c == "scene":
            sc_id = YANDEX_SCENE_MAP.get(val.lower(), val)
            self._ctrl.start_scene(sc_id)
            self._record(source, f"Сцена {sc_id}")
        elif c == "ambilight":
            self._ctrl.start_ambilight()
            self._record(source, "DXGI Ambilight")
        elif c == "audio":
            self._ctrl.start_audio()
            self._record(source, "Цветомузыка ПК")
        elif c == "weather":
            self._ctrl.start_weather()
            self._record(source, "Живая погода")
        elif c == "pc_monitor":
            self._ctrl.start_pc_monitor()
            self._record(source, "Пульс ПК (CPU/GPU)")
        elif c == "reactive":
            self._ctrl.start_reactive()
            self._record(source, "Реакция на клавиши")
        elif c == "alert":
            hx = _parse_any_color(val) or "#00aaff"
            self._ctrl.trigger_light_alert(hx, 2)
            self._record(source, f"Световая вспышка {hx.upper()}")
        else:
            return {"ok": False, "error": f"Unknown command: {cmd}"}
        return {"ok": True, "cmd": c, "value": val}

    # ==================== BUILT-IN MQTT CLIENT (WQTT.RU) ====================

    def restart_mqtt(self) -> dict:
        self.stop_mqtt()
        with self._lock:
            enabled = self.mqtt_enabled
            host = self.mqtt_host
            port = self.mqtt_port
            use_tls = self.mqtt_tls
            user = self.mqtt_user
            pw = self.mqtt_password
            prefix = self.mqtt_prefix

        if not enabled or not host:
            return self.get_config()
        if not _HAS_MQTT:
            self._mqtt_error = "Модуль paho-mqtt не установлен"
            return self.get_config()

        try:
            try:
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"leeeed-{secrets.token_hex(4)}")
            except Exception:
                client = mqtt.Client(client_id=f"leeeed-{secrets.token_hex(4)}")

            if user:
                client.username_pw_set(user, pw)
            if use_tls:
                client.tls_set()

            def on_connect(cli, _ud, _flags, reason_code, *_extra):
                ok = str(reason_code) in ("0", "Success") or reason_code == 0
                if ok:
                    self._mqtt_connected = True
                    self._mqtt_error = ""
                    cli.subscribe(f"{prefix}/+/set")
                    self._record("MQTT", f"Подключено к {host}:{port} (топик {prefix}/#)")
                    self._publish_state_now(cli, prefix)
                else:
                    self._mqtt_connected = False
                    self._mqtt_error = f"Брокер отклонил вход ({reason_code})"
                    self._record("MQTT", self._mqtt_error)

            def on_disconnect(_cli, _ud, *_extra):
                self._mqtt_connected = False

            def on_message(_cli, _ud, msg):
                try:
                    topic = str(msg.topic or "")
                    payload = msg.payload.decode("utf-8", errors="ignore").strip()
                    if not topic.startswith(prefix + "/") or not topic.endswith("/set"):
                        return
                    sub = topic[len(prefix) + 1 : -4].lower()
                    if sub == "power":
                        on = payload.lower() in ("1", "on", "true", "yes")
                        self.execute_simple_command("MQTT · Алиса", "on" if on else "off")
                    elif sub == "brightness":
                        self.execute_simple_command("MQTT · Алиса", "brightness", payload)
                    elif sub == "color":
                        self.execute_simple_command("MQTT · Алиса", "color", payload)
                    elif sub == "kelvin":
                        self.execute_simple_command("MQTT · Алиса", "kelvin", payload)
                    elif sub == "scene":
                        self.execute_simple_command("MQTT · Алиса", "scene", payload)
                    elif sub == "mode":
                        self.execute_simple_command("MQTT · Алиса", payload)
                except Exception as exc:
                    log.warning("MQTT message parse error: %s", exc)

            client.on_connect = on_connect
            client.on_disconnect = on_disconnect
            client.on_message = on_message
            client.reconnect_delay_set(min_delay=2, max_delay=30)
            client.connect_async(host, port, keepalive=45)
            client.loop_start()
            self._mqtt_client = client
            self._mqtt_error = ""

            self._pub_stop.clear()
            self._pub_thread = threading.Thread(target=self._mqtt_publish_loop, name="LeeeedMqttPub", daemon=True)
            self._pub_thread.start()
        except Exception as exc:
            self._mqtt_connected = False
            self._mqtt_error = str(exc)
            self._record("MQTT", f"Ошибка подключения: {exc}")
        return self.get_config()

    def _publish_state_now(self, cli: Any, prefix: str) -> None:
        try:
            r, g, b = self._ctrl.current_rgb
            hx = f"#{r:02x}{g:02x}{b:02x}"
            cli.publish(f"{prefix}/power", "1" if self._ctrl.power else "0", retain=True)
            cli.publish(f"{prefix}/brightness", str(int(self._ctrl.brightness)), retain=True)
            cli.publish(f"{prefix}/color", hx, retain=True)
            cli.publish(f"{prefix}/mode", str(self._ctrl.mode), retain=True)
        except Exception:
            pass

    def _mqtt_publish_loop(self) -> None:
        while not self._pub_stop.is_set():
            cli = self._mqtt_client
            if cli is not None and self._mqtt_connected:
                r, g, b = self._ctrl.current_rgb
                snap = (bool(self._ctrl.power), int(self._ctrl.brightness), f"#{r:02x}{g:02x}{b:02x}", str(self._ctrl.mode))
                if snap != self._last_pub_state:
                    self._last_pub_state = snap
                    self._publish_state_now(cli, self.mqtt_prefix)
            self._pub_stop.wait(1.0)

    def stop_mqtt(self) -> None:
        self._pub_stop.set()
        self._mqtt_connected = False
        cli = self._mqtt_client
        self._mqtt_client = None
        if cli is not None:
            try:
                cli.loop_stop()
                cli.disconnect()
            except Exception:
                pass

    def shutdown(self) -> None:
        self.stop_mqtt()
