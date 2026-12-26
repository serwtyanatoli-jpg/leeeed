"""Local LAN Wi-Fi Remote Control HTTP + UDP Discovery Server for LuminaLED PC."""
from __future__ import annotations

import json
import logging
import mimetypes
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, List, Optional

from . import __version__

log = logging.getLogger("lumina.wifi")

DISCOVERY_PORT = 18478

ALLOWED_METHODS = {
    "get_full_state",
    "get_live_tick",
    "scan_devices",
    "connect_device",
    "disconnect_device",
    "reset_bluetooth_radio",
    "hard_reset_bluetooth",
    "get_ble_log",
    "clear_ble_log",
    "open_log_folder",
    "set_power",
    "toggle_power",
    "set_solid_color",
    "set_kelvin",
    "set_brightness",
    "set_favorite_colors",
    "start_scene",
    "preview_scene_live",
    "stop_scene_preview",
    "toggle_favorite_scene",
    "set_scene_speed",
    "save_scene",
    "delete_scene",
    "reset_default_scenes",
    "export_scenes",
    "import_scenes",
    "start_hardware_mode",
    "set_hardware_speed",
    "list_monitors",
    "start_ambilight",
    "toggle_ambilight",
    "configure_ambilight",
    "apply_ambilight_preset",
    "list_audio_devices",
    "start_audio",
    "toggle_audio",
    "configure_audio",
    "configure_music_studio",
    "edit_studio_preset",
    "connect_studio_strip",
    "get_studio_links",
    "music_capture",
    "start_circadian",
    "get_circadian_curve",
    "start_sleep_timer",
    "cancel_sleep_timer",
    "configure_alarm",
    "preview_sunrise",
    "cancel_sunrise",
    "send_hardware_timer",
    "update_calibration",
    "test_calibration_color",
    "set_hardware_pin_sequence",
    "update_settings",
    "set_hotkey_scenes",
    "set_ble_fps",
    "set_transition_ms",
    "set_ui_theme",
    "pick_screen_color",
    "get_wifi_info",
    # Studio 4.0: PC Telemetry, Reactive Input, Live Weather, Pomodoro, Alerts, Idle, Multi-App Profiles, Alice, HUD
    "start_pc_monitor",
    "configure_pc_monitor",
    "start_reactive",
    "configure_reactive",
    "start_weather",
    "configure_weather",
    "refresh_weather",
    "start_pomodoro",
    "pause_pomodoro",
    "skip_pomodoro",
    "stop_pomodoro",
    "configure_pomodoro",
    "configure_alerts",
    "trigger_light_alert",
    "configure_idle",
    "configure_app_profiles",
    "get_alice_config",
    "configure_alice",
    "regenerate_alice_token",
    "test_alice_command",
    "toggle_overlay",
}


def get_local_ips() -> List[str]:
    ips: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        primary = s.getsockname()[0]
        s.close()
        if primary and not primary.startswith("127."):
            ips.append(primary)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


class WifiRemoteServer:
    """Exposes LuminaController over local LAN HTTP so Android/browsers can control PC features."""

    def __init__(self, controller: Any, web_dir: Path, port: int = 18477):
        self._ctrl = controller
        self._web_dir = web_dir
        self.port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._http_thread: Optional[threading.Thread] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_thread: Optional[threading.Thread] = None
        self._running = False
        self.last_error = ""

    def is_running(self) -> bool:
        return self._running

    def get_info(self) -> dict:
        ips = get_local_ips()
        primary = ips[0] if ips else "127.0.0.1"
        return {
            "enabled": self._running,
            "port": self.port,
            "host": socket.gethostname(),
            "ips": ips,
            "url": f"http://{primary}:{self.port}",
            "last_error": self.last_error,
        }

    def start(self) -> dict:
        if self._running:
            return self.get_info()
        ctrl = self._ctrl
        web_dir = self._web_dir
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _send_json(self, payload: Any, code: int = 200) -> None:
                try:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):
                    pass

            def _send_html(self, html: str, code: int = 200) -> None:
                try:
                    body = html.encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):
                    pass

            def do_HEAD(self) -> None:
                # Yandex Smart Home periodic health check sends HEAD /yandex/v1.0
                self.send_response(200)
                self.end_headers()

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Request-Id")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
                self.end_headers()

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = "/" + "/".join(p for p in parsed.path.split("/") if p)
                q = urllib.parse.parse_qs(parsed.query)

                # Yandex Smart Home health check & OAuth2 Authorize
                if path in ("/yandex", "/yandex/v1.0"):
                    self._send_json({"status": "ok", "app": "leeeed", "version": __version__})
                    return
                if path == "/yandex/oauth/authorize":
                    self._send_html(ctrl.alice.render_oauth_page(q))
                    return
                if path == "/yandex/v1.0/user/devices":
                    if not ctrl.alice.verify_bearer(self.headers.get("Authorization", "")):
                        self._send_json({"error": "Unauthorized"}, 401)
                        return
                    req_id = self.headers.get("X-Request-Id", "req-devices")
                    self._send_json(ctrl.alice.handle_yandex_devices(req_id))
                    return
                if path == "/hook":
                    code, payload = ctrl.alice.handle_webhook(q)
                    self._send_json(payload, code)
                    return

                if path == "/api/ping":
                    info = server_ref.get_info()
                    info["app"] = "leeeed"
                    info["version"] = __version__
                    info["device_name"] = ctrl.ble.device_name or "ELK-BLEDOM"
                    info["ble_connected"] = ctrl.ble.connected
                    self._send_json(info)
                    return
                if path == "/api/state":
                    self._send_json(ctrl.get_full_state())
                    return
                if path == "/api/tick":
                    self._send_json(ctrl.get_live_tick())
                    return

                # Serve web UI for any browser on the LAN
                rel = "index.html" if path in ("/", "") else path.lstrip("/")
                target = (web_dir / rel).resolve()
                if not str(target).startswith(str(web_dir.resolve())) or not target.is_file():
                    self.send_error(404)
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                data = target.read_bytes()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", (ctype or "application/octet-stream") + "; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):
                    pass

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = "/" + "/".join(p for p in parsed.path.split("/") if p)
                q = urllib.parse.parse_qs(parsed.query)
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""

                if path == "/yandex/oauth/token":
                    code, payload = ctrl.alice.exchange_oauth_token(raw, self.headers.get("Content-Type", ""))
                    self._send_json(payload, code)
                    return

                if path in ("/yandex/v1.0/user/unlink", "/yandex/v1.0/user/devices/unlink"):
                    req_id = self.headers.get("X-Request-Id", "req-unlink")
                    if ctrl.alice.verify_bearer(self.headers.get("Authorization", "")):
                        ctrl.alice._record("Алиса API", "Аккаунт отвязан от Яндекс Умного дома")
                    self._send_json({"request_id": req_id}, 200)
                    return

                if path in ("/yandex/v1.0/user/devices/query", "/yandex/v1.0/user/devices/action"):
                    if not ctrl.alice.verify_bearer(self.headers.get("Authorization", "")):
                        self._send_json({"error": "Unauthorized"}, 401)
                        return
                    req_id = self.headers.get("X-Request-Id", "req-yandex")
                    try:
                        body = json.loads(raw) if raw else {}
                    except Exception:
                        body = {}
                    if path.endswith("/query"):
                        self._send_json(ctrl.alice.handle_yandex_query(req_id, body))
                    else:
                        self._send_json(ctrl.alice.handle_yandex_action(req_id, body))
                    return

                if path == "/hook":
                    if raw and not q.get("cmd"):
                        try:
                            j = json.loads(raw)
                            for k, v in j.items():
                                q[k] = [str(v)]
                        except Exception:
                            pass
                    code, payload = ctrl.alice.handle_webhook(q)
                    self._send_json(payload, code)
                    return

                if path == "/api/show":
                    if self.client_address[0] in ("127.0.0.1", "::1"):
                        shown = ctrl.request_show_window() if hasattr(ctrl, "request_show_window") else False
                        self._send_json({"ok": True, "shown": shown})
                    else:
                        self._send_json({"error": "Forbidden"}, 403)
                    return

                if path != "/api/call":
                    self.send_error(404)
                    return
                try:
                    body = json.loads(raw) if raw else {}
                    method = str(body.get("method", ""))
                    args = body.get("args", [])
                    if method not in ALLOWED_METHODS or not hasattr(ctrl, method):
                        self._send_json({"error": f"Unknown method: {method}"}, 400)
                        return
                    fn = getattr(ctrl, method)
                    result = fn(*args) if isinstance(args, list) else fn()
                    self._send_json({"ok": True, "result": result})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 500)

        try:
            self._httpd = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
            self._httpd.daemon_threads = True
            self._running = True
            self.last_error = ""
            self._http_thread = threading.Thread(target=self._httpd.serve_forever, name="LuminaWifiHTTP", daemon=True)
            self._http_thread.start()
            self._start_udp_responder()
            log.info("Wi-Fi Remote Server started on port %d", self.port)
        except Exception as exc:
            self.last_error = str(exc)
            self._running = False
            log.warning("Wi-Fi Remote Server failed: %s", exc)
        return self.get_info()

    def _start_udp_responder(self) -> None:
        def udp_loop() -> None:
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("", DISCOVERY_PORT))
                sock.settimeout(1.0)
                self._udp_sock = sock
                while self._running:
                    try:
                        data, addr = sock.recvfrom(512)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if b"LUMINA_DISCOVER" in data or b"LEEEED_DISCOVER" in data:
                        ips = get_local_ips()
                        reply = json.dumps(
                            {
                                "app": "leeeed",
                                "version": __version__,
                                "host": socket.gethostname(),
                                "ip": ips[0] if ips else "",
                                "port": self.port,
                                "ble_connected": self._ctrl.ble.connected,
                                "device_name": self._ctrl.ble.device_name or "ELK-BLEDOM",
                            },
                            ensure_ascii=False,
                        ).encode("utf-8")
                        try:
                            sock.sendto(reply, addr)
                        except Exception:
                            pass
            except Exception as exc:
                log.debug("UDP discovery bind note: %s", exc)
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass

        self._udp_thread = threading.Thread(target=udp_loop, name="LuminaWifiUDP", daemon=True)
        self._udp_thread.start()

    def stop(self) -> dict:
        self._running = False
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except Exception:
                pass
            self._udp_sock = None
        return self.get_info()
