"""Live integration test for LuminaLED 2.0 (Wi-Fi remote, UDP discovery, 16-band FFT, BLE)."""
import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lumina.api import LuminaController
from lumina.music_studio import MusicStudio
from lumina.storage import Storage


def main():
    ctrl = LuminaController()
    time.sleep(0.3)

    wifi_info = ctrl.get_wifi_info()
    print("[OK] Wi-Fi Remote:", wifi_info)
    assert wifi_info["enabled"]
    port = wifi_info["port"]

    ping = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=3).read())
    assert ping["app"] == "leeeed" and str(ping["version"]).startswith("4.")
    print("[OK] HTTP /api/ping:", ping["app"], ping["version"], ping["host"], ping["url"])

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/call",
        data=json.dumps({"method": "test_calibration_color", "args": ["blue"]}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=3).read())
    assert resp["ok"] and resp["result"]["live_hex"] == "#0000ff"
    print("[OK] HTTP /api/call test_calibration_color:", resp["result"]["live_hex"])

    state = dict(ctrl.get_full_state()["music_studio"])
    preset = {"name": "  Ночной микс  ", "channels": state["channels"]}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/call",
        data=json.dumps({"method": "edit_studio_preset", "args": [preset]}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=3).read())
    assert resp["ok"] and resp["result"]["presets"] == {"Ночной микс": state["channels"]}
    assert "error" in ctrl.edit_studio_preset(preset)
    state.pop("presets")
    state["channels"] = {**state["channels"], "kick": {"color": "#223344", "gain": 0.3}}
    ctrl.configure_music_studio(state)
    ctrl.storage.flush()
    reloaded = MusicStudio(Storage().data["music_studio"]).config
    assert reloaded["channels"]["kick"]["color"] == "#223344"
    assert reloaded["presets"]["Ночной микс"] == preset["channels"]
    assert ctrl.edit_studio_preset({"name": "Ночной микс", "channels": None}) == {"presets": {}}
    print("[OK] Saved presets survive studio edits and settings reload")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2.0)
    sock.sendto(b"LUMINA_DISCOVER", ("127.0.0.1", 18478))
    data, _ = sock.recvfrom(1024)
    sock.close()
    disc = json.loads(data.decode())
    assert disc["app"] == "leeeed" and disc["port"] == 18477
    print("[OK] UDP Discovery:", disc)

    ctrl.preview_sunrise()
    assert ctrl.automation.get_state()["alarm_running"] is True
    ctrl.set_solid_color("#ff0022")
    assert ctrl.automation.get_state()["alarm_running"] is False
    print("[OK] Sunrise preview cancels cleanly on color change")

    ctrl.start_audio()
    time.sleep(0.6)
    at = ctrl.get_live_tick()["audio_telemetry"]
    assert len(at.get("bands", [])) == 16, at
    print("[OK] 16-band WASAPI FFT:", len(at["bands"]), "bands, device:", at.get("device"))

    test_mac = os.environ.get("LEEEED_TEST_MAC", "").strip()
    if test_mac:
        res = ctrl.connect_device(test_mac, "ELK-BLEDOM")
        print("[OK] Live BLE connect:", res["connected"], res["name"])
        if res["connected"]:
            ctrl.start_hardware_mode(0x8A)
            ctrl.set_brightness(30)
            assert ctrl._hw_brightness_dirty is True
            ctrl.start_scene("new_year_gradient")
            assert ctrl._hw_brightness_dirty is False
            time.sleep(0.8)
            print("[OK] HW brightness reset + live streaming packets:", ctrl.get_live_tick()["ble"]["packets_sent"])
    else:
        print("[SKIP] Live BLE test (set LEEEED_TEST_MAC=XX:XX:XX:XX:XX:XX to test hardware)")

    ctrl.shutdown()
    print("ALL V2.0 BACKEND & LIVE TESTS PASSED!")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="leeeed-integration-") as profile:
        with patch.dict(os.environ, {"APPDATA": profile}):
            main()
