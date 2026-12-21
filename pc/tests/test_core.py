"""Unit tests for LuminaLED protocol, effects, calibration, and default scenes."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from types import SimpleNamespace
import numpy as np

from lumina import protocol
from lumina.audio_sync import AUDIO_PALETTES, AUDIO_REACTION_MODES, AudioDspProcessor
from lumina.ble_manager import BleManager, _extract_winrt_adv_meta, compute_adaptive_fps_ceiling
from lumina.circadian import compute_circadian_rgb, compute_sunrise_rgb
from lumina.effects import ProceduralState, evaluate_generator, evaluate_timeline, kelvin_to_rgb


def test_protocol_packets():
    assert protocol.cmd_power(True) == bytes.fromhex("7e0404010001ff00ef")
    assert protocol.cmd_power(False) == bytes.fromhex("7e0404000000ff00ef")
    assert protocol.cmd_color(255, 16, 128) == bytes.fromhex("7e070503ff108010ef")
    assert protocol.cmd_brightness(75) == bytes.fromhex("7e04014bffffff00ef")
    assert protocol.cmd_mode(0x8A) == bytes.fromhex("7e05038a03ffff00ef")
    assert protocol.cmd_mode(10) == bytes.fromhex("7e05038a03ffff00ef")
    assert protocol.cmd_mode_speed(50) == bytes.fromhex("7e040232ffffff00ef")
    assert protocol.cmd_pin_sequence("GRB") == bytes.fromhex("7e0681020103ff00ef")
    assert protocol.is_supported_device("ELK-BLEDOM       ")
    assert protocol.is_supported_device("Bledom")
    assert protocol.is_encrypted_device("ELK-*BLEDOM")
    assert not protocol.is_encrypted_device("ELK-BLEDOM")

    # Verify encryption wraps command bytes 1, 3, 4 into 21 bytes, leaves color (5) untouched
    assert len(protocol.encode_for_device(protocol.cmd_power(True), encrypted=True)) == 21
    assert len(protocol.encode_for_device(protocol.cmd_brightness(50), encrypted=True)) == 21
    assert len(protocol.encode_for_device(protocol.cmd_mode(0x8A), encrypted=True)) == 21
    assert len(protocol.encode_for_device(protocol.cmd_color(10, 20, 30), encrypted=True)) == 9


def test_calibration():
    cal = protocol.ColorCalibration(gamma=2.0, r_gain=1.0, g_gain=1.0, b_gain=1.0, channel_order="GRB")
    out = cal.apply(255, 0, 128, brightness_0_100=100)
    assert out[0] == 0 and out[1] == 255 and 55 <= out[2] <= 80, out
    assert cal.apply(255, 255, 255, brightness_0_100=0) == (0, 0, 0)


def test_all_default_scenes():
    scenes_path = Path(__file__).resolve().parents[2] / "shared" / "default_scenes.json"
    scenes = json.loads(scenes_path.read_text(encoding="utf-8"))
    assert len(scenes) >= 12
    st = ProceduralState()
    for sc in scenes:
        for t in (0.0, 0.5, 2.3, 7.8, 15.1):
            if sc["type"] == "generator":
                r, g, b = evaluate_generator(sc, t, 0.04, st)
            else:
                r, g, b = evaluate_timeline(sc, t)
            assert 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255, (sc["id"], r, g, b)


def test_kelvin_circadian_sunrise():
    for k in (1800, 2700, 4000, 6500, 8000):
        r, g, b = kelvin_to_rgb(k)
        assert 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255
    r, g, b, bri = compute_circadian_rgb()
    assert 0 <= r <= 255 and 10 <= bri <= 100
    for p in (0.0, 0.25, 0.5, 0.75, 1.0):
        sr, sg, sb = compute_sunrise_rgb(p)
        assert 0 <= sr <= 255 and 0 <= sg <= 255 and 0 <= sb <= 255


def test_multi_protocol_and_winrt_meta():
    # Expanded BLE strip discovery & protocols
    assert protocol.is_supported_device("Triones-A1B2")
    assert protocol.is_supported_device("HappyLighting-12")
    assert protocol.is_supported_device("ihoment_H6159_1234")
    assert protocol.is_supported_device("BJ_LED_M")
    assert protocol.is_supported_device("duoCo StripX")
    assert protocol.is_supported_device("", ["0000ffd5-0000-1000-8000-00805f9b34fb"])
    assert protocol.detect_protocol_hint("QHM-1234") == "triones"
    assert protocol.detect_protocol_hint("ihoment_H6159") == "govee"
    assert protocol.detect_protocol_hint("BJ_LED_M") == "bjled"

    # Triones packets
    assert protocol.cmd_color(255, 16, 128, proto="triones") == bytes.fromhex("56ff108000f0aa")
    assert protocol.cmd_power(True, proto="triones") == bytes.fromhex("cc2333")
    assert protocol.cmd_power(False, proto="triones") == bytes.fromhex("cc2433")
    assert protocol.encode_for_device(protocol.cmd_power(True, proto="triones"), encrypted=True, proto="triones") == bytes.fromhex("cc2333")

    # Govee 20-byte XOR packets
    gp = protocol.cmd_color(10, 20, 30, proto="govee")
    assert len(gp) == 20 and gp[0] == 0x33 and gp[1] == 0x05 and gp[2] == 0x02
    xor_chk = 0
    for b in gp[:19]:
        xor_chk ^= b
    assert gp[19] == xor_chk

    # BJ-LED packets
    assert protocol.cmd_color(10, 20, 30, proto="bjled") == bytes([0x69, 0x96, 0x05, 0x02, 10, 20, 30])
    assert protocol.cmd_power(True, proto="bjled") == bytes([0x69, 0x96, 0x02, 0x01, 0x01])

    # WinRT advertisement metadata extractor: random connectable vs non-connectable Apple beacon vs SCAN_RESPONSE-only
    adv_random = SimpleNamespace(bluetooth_address_type=1, is_connectable=True, advertisement_type=SimpleNamespace(name="CONNECTABLE_UNDIRECTED"))
    dev_random = SimpleNamespace(details=SimpleNamespace(adv=adv_random, scan=None))
    m1 = _extract_winrt_adv_meta(dev_random, SimpleNamespace(manufacturer_data={}))
    assert m1["address_type"] == "random" and m1["connectable"] is True

    adv_beacon = SimpleNamespace(bluetooth_address_type=1, is_connectable=False, advertisement_type=SimpleNamespace(name="NON_CONNECTABLE_UNDIRECTED"))
    dev_beacon = SimpleNamespace(details=SimpleNamespace(adv=adv_beacon, scan=None))
    m2 = _extract_winrt_adv_meta(dev_beacon, SimpleNamespace(manufacturer_data={0x004C: b"\x02\x15"}))
    assert m2["connectable"] is False and m2["mfg_label"] == "Apple"

    scan_only = SimpleNamespace(bluetooth_address_type=0, is_connectable=False, advertisement_type=SimpleNamespace(name="SCAN_RESPONSE"))
    dev_scan = SimpleNamespace(details=SimpleNamespace(adv=None, scan=scan_only))
    m3 = _extract_winrt_adv_meta(dev_scan, SimpleNamespace(manufacturer_data={}))
    assert m3["address_type"] == "public" and m3["connectable"] is None


def test_audio_dsp_12_modes_and_kick_snare():
    assert len(AUDIO_REACTION_MODES) == 12
    assert len(AUDIO_PALETTES) >= 10
    sr = 48000
    hop = 512
    t_hop = np.arange(hop, dtype=np.float32) / sr

    # 1. Verify volume-invariant KICK detection at BOTH loud (0.8) and quiet (0.08) amplitude
    for amp in (0.8, 0.08):
        dsp = AudioDspProcessor(sample_rate=sr, fft_size=2048)
        now = 1.0
        # Warmup silence
        for _ in range(10):
            dsp.push_mono_samples(np.zeros(hop, dtype=np.float32))
            dsp.step(True, now, react_mode="kick_only", min_floor=0.0)
            now += hop / sr
        # Inject crisp 65 Hz kick drum burst
        max_kick = 0.0
        peak_red = 0
        for step_i in range(6):
            sig = (amp * np.sin(2.0 * np.pi * 65.0 * (t_hop + step_i * hop / sr))).astype(np.float32)
            dsp.push_mono_samples(sig)
            rgb, telem = dsp.step(True, now, react_mode="kick_only", palette_id="new_year", min_floor=0.0)
            max_kick = max(max_kick, float(telem["kick"]))
            peak_red = max(peak_red, rgb[0])
            now += hop / sr
        assert max_kick >= 0.9, f"Kick not detected at amp={amp}: max_kick={max_kick}"
        assert peak_red >= 150, f"kick_only didn't flash red at amp={amp}: peak_red={peak_red}"

    # 2. Verify kick_only ignores pure 4 kHz high tone (no false kick flash!)
    dsp_hi = AudioDspProcessor(sample_rate=sr, fft_size=2048)
    now = 1.0
    for step_i in range(20):
        sig = (0.5 * np.sin(2.0 * np.pi * 4000.0 * (t_hop + step_i * hop / sr))).astype(np.float32)
        dsp_hi.push_mono_samples(sig)
        rgb, telem = dsp_hi.step(True, now, react_mode="kick_only", min_floor=0.0)
        assert float(telem["kick"]) == 0.0
        assert max(rgb) <= 5
        now += hop / sr

    # 3. Verify kick_snare fires High/Blue on snare snap (3.2 kHz burst)
    dsp_sn = AudioDspProcessor(sample_rate=sr, fft_size=2048)
    now = 1.0
    for _ in range(10):
        dsp_sn.push_mono_samples(np.zeros(hop, dtype=np.float32))
        dsp_sn.step(True, now, react_mode="kick_snare", min_floor=0.0)
        now += hop / sr
    max_snare = 0.0
    peak_blue = 0
    for step_i in range(6):
        sig = (0.6 * np.sin(2.0 * np.pi * 3200.0 * (t_hop + step_i * hop / sr))).astype(np.float32)
        dsp_sn.push_mono_samples(sig)
        rgb, telem = dsp_sn.step(True, now, react_mode="kick_snare", palette_id="new_year", min_floor=0.0)
        max_snare = max(max_snare, float(telem["snare"]))
        peak_blue = max(peak_blue, rgb[2])
        now += hop / sr
    assert max_snare >= 0.9, f"Snare not detected: {max_snare}"
    assert peak_blue >= 140, f"kick_snare didn't flash blue on snare: {peak_blue}"

    # 4. Smoke-test ALL 12 reaction modes across kick + snare + vocal + silence
    for mode in AUDIO_REACTION_MODES:
        dsp = AudioDspProcessor(sample_rate=sr, fft_size=2048)
        now = 1.0
        for step_i in range(18):
            sig = (
                0.4 * np.sin(2.0 * np.pi * 60.0 * (t_hop + step_i * hop / sr))
                + 0.25 * np.sin(2.0 * np.pi * 850.0 * (t_hop + step_i * hop / sr))
                + 0.2 * np.sin(2.0 * np.pi * 8500.0 * (t_hop + step_i * hop / sr))
            ).astype(np.float32)
            dsp.push_mono_samples(sig)
            rgb, telem = dsp.step(True, now, react_mode=mode, palette_id="phonk")
            assert all(0 <= c <= 255 for c in rgb), (mode, rgb)
            assert len(telem["bands"]) == 16
            for k in ("bass", "mid", "high", "kick", "snare", "hat", "drop"):
                assert k in telem
            now += hop / sr


def test_yandex_smart_home_endpoints():
    import urllib.error
    import urllib.request
    from lumina.alice_bridge import AliceBridge
    from lumina.wifi_server import WifiRemoteServer

    class _DummyCtrl:
        power = True
        mode = "solid"
        brightness = 80
        current_rgb = (255, 0, 64)
        solid_rgb = (255, 0, 64)
        active_scene_id = None
        ble = SimpleNamespace(connected=False, device_name="ELK-BLEDOM")
        def get_full_state(self): return {}
        def get_live_tick(self): return {}
        def set_power(self, on): self.power = bool(on)
        def set_brightness(self, b): self.brightness = int(b)
        def set_solid_color(self, hx): pass
        def set_kelvin(self, k): pass
        def start_scene(self, sid): self.active_scene_id = sid

    ctrl = _DummyCtrl()
    ctrl.alice = AliceBridge(ctrl)
    srv = WifiRemoteServer(ctrl, Path(__file__).resolve().parents[1] / "web", port=18499)
    srv.start()
    try:
        base = "http://127.0.0.1:18499"
        # HEAD /yandex/v1.0
        req = urllib.request.Request(f"{base}/yandex/v1.0", method="HEAD")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200
        # POST /yandex/v1.0/user/unlink (and double-slash variant)
        for p in ("/yandex/v1.0/user/unlink", "/yandex//v1.0/user/unlink/"):
            req = urllib.request.Request(f"{base}{p}", data=b"", headers={"X-Request-Id": "r-123"}, method="POST")
            with urllib.request.urlopen(req, timeout=3) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode())
                assert data["request_id"] == "r-123"
        # GET /yandex/v1.0/user/devices with valid Bearer
        req = urllib.request.Request(
            f"{base}/yandex/v1.0/user/devices",
            headers={"Authorization": f"Bearer {ctrl.alice.token}", "X-Request-Id": "r-dev"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode())
            assert data["request_id"] == "r-dev" and len(data["payload"]["devices"]) >= 1
    finally:
        srv.stop()


def test_ble_resilience_v42():
    import asyncio
    # Weak RSSI adaptive FPS ceiling prevents Realtek RTL8761B TX queue drops
    assert compute_adaptive_fps_ceiling(50, None) == 50
    assert compute_adaptive_fps_ceiling(50, -72) == 50
    assert compute_adaptive_fps_ceiling(50, -85) == 40
    assert compute_adaptive_fps_ceiling(50, -90) == 35
    assert compute_adaptive_fps_ceiling(30, -92) == 30

    # Verify Watchdog resumes cleanly if BT reset fails to immediately reconnect (Bug #2 regression test)
    bm = BleManager()
    try:
        bm.device_address = "BE:37:3E:00:1C:D2"
        bm.device_name = "ELK-BLEDOM"
        bm.auto_reconnect = True
        st = bm.get_status()
        assert "gatt_deadlock" in st and "can_hard_reset_bt" in st and "adapter_name" in st

        watchdog_started = {"called": False}

        async def fake_cycle():
            return True, "ok"

        async def fake_connect(*_a, **_kw):
            return bm.get_status()

        def fake_ensure(initial_immediate: bool = False):
            watchdog_started["called"] = True

        bm._do_radio_cycle_locked = fake_cycle  # type: ignore[method-assign]
        bm._connect_locked = fake_connect  # type: ignore[method-assign]
        bm._ensure_watchdog_running = fake_ensure  # type: ignore[method-assign]

        # The simulated radio must also be available on CI hosts without WinRT.
        with patch("lumina.ble_manager._HAS_WINRT_RADIO", True):
            fut = asyncio.run_coroutine_threadsafe(bm._reset_bt_async(reconnect_after=True), bm._loop)
            res = fut.result(timeout=5.0)
        assert res["ok"] is True
        assert watchdog_started["called"] is True, "Watchdog MUST resume after failed post-reset reconnect!"
    finally:
        bm.shutdown()


def test_bt_adapter_parsing_and_hard_reset_v421():
    from lumina.ble_manager import (
        build_hard_reset_ps1,
        parse_hard_reset_output,
        parse_pnputil_bt_adapters,
        parse_winrt_device_id_to_pnp_instance_id,
    )

    assert (
        parse_winrt_device_id_to_pnp_instance_id(
            r"\\?\USB#VID_0BDA&PID_8771#00E04C239987#{92383b0e-f90e-4ac9-8d44-8c2d0d0ebda2}"
        )
        == r"USB\VID_0BDA&PID_8771\00E04C239987"
    )
    assert parse_winrt_device_id_to_pnp_instance_id(r"\\?\BTH#MS_BTHBRB#7&1#{1234}") == ""
    assert parse_winrt_device_id_to_pnp_instance_id("") == ""

    sample_pnputil = """
Instance ID:                BTH\\MS_BTHBRB\\7&155ac7c&0&1
Device Description:         Microsoft Bluetooth Enumerator

Instance ID:                USB\\VID_0BDA&PID_8771\\00E04C239987
Device Description:         Realtek Bluetooth 5.0 Adapter
Class Name:                 Bluetooth
"""
    parsed_pnp = parse_pnputil_bt_adapters(sample_pnputil)
    assert len(parsed_pnp) == 1
    assert parsed_pnp[0][0] == r"USB\VID_0BDA&PID_8771\00E04C239987"
    assert "Realtek" in parsed_pnp[0][1]

    rep_ok = parse_hard_reset_output(
        "\ufeffADAPTER_COUNT=1\nRESET_OK=USB\\VID_0BDA&PID_8771\\00E04C239987|Realtek Bluetooth 5.0 Adapter|OK\nBTHSERV=Running\n"
    )
    assert rep_ok["adapter_count"] == 1
    assert len(rep_ok["reset_ok"]) == 1
    assert rep_ok["bthserv"] == "Running"

    rep_empty = parse_hard_reset_output("ADAPTER_COUNT=0\nBTHSERV=Running\n")
    assert rep_empty["adapter_count"] == 0
    assert len(rep_empty["reset_ok"]) == 0

    ps_seeded = build_hard_reset_ps1(
        [(r"USB\VID_0BDA&PID_8771\00E04C239987", "Realtek Bluetooth 5.0 Adapter")],
        r"C:\Temp\out.txt",
    )
    assert "pnputil /disable-device" in ps_seeded
    assert "pnputil /enable-device" in ps_seeded
    assert "Start-Sleep -Seconds 3" in ps_seeded
    assert r"USB\VID_0BDA&PID_8771\00E04C239987" in ps_seeded

    ps_empty = build_hard_reset_ps1([], r"C:\Temp\out.txt")
    assert "Get-PnpDevice -Class Bluetooth" in ps_empty


if __name__ == "__main__":
    test_protocol_packets()
    test_calibration()
    test_all_default_scenes()
    test_kelvin_circadian_sunrise()
    test_multi_protocol_and_winrt_meta()
    test_audio_dsp_12_modes_and_kick_snare()
    test_yandex_smart_home_endpoints()
    test_ble_resilience_v42()
    test_bt_adapter_parsing_and_hard_reset_v421()
    print("ALL UNIT TESTS PASSED!")
