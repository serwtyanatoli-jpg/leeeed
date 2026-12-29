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
from lumina.cymbal_detail import CymbalDetail
from lumina.effects import ProceduralState, evaluate_generator, evaluate_timeline, kelvin_to_rgb
from lumina.music_studio import MusicStudio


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
    assert len(scenes) >= 41
    assert len({scene["id"] for scene in scenes}) == len(scenes)
    for sc in scenes:
        st = ProceduralState()
        for t in (0.0, 0.5, 2.3, 7.8, 15.1):
            if sc["type"] == "generator":
                r, g, b = evaluate_generator(sc, t, 0.04, st)
            else:
                r, g, b = evaluate_timeline(sc, t)
            assert 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255, (sc["id"], r, g, b)


def test_scene_continuity_and_upgrade():
    from tempfile import TemporaryDirectory
    from lumina.storage import Storage, _load_default_scenes

    scenes = _load_default_scenes()
    for scene in scenes:
        state = ProceduralState()
        previous = None
        for frame in range(1500):
            elapsed = frame / 25
            if scene["type"] == "generator":
                color = evaluate_generator(scene, elapsed, 0.04, state)
            else:
                color = evaluate_timeline(scene, elapsed)
            if previous is not None:
                assert max(abs(a - b) for a, b in zip(previous, color)) <= 20, scene["id"]
            previous = color

    custom = {"id": "imported", "name": "Моя"}
    edited = {**scenes[0], "description": "3 цветовых узлов", "speed": 0.2}
    obsolete = {**scenes[1], "speed": 4.0}
    with TemporaryDirectory() as root, patch("lumina.storage._config_dir", return_value=Path(root)):
        config = {"config_version": 4, "scenes": [custom, edited, obsolete]}
        (Path(root) / "config.json").write_text(json.dumps(config), encoding="utf-8")
        store = Storage()
        assert store.get_scenes() == [custom, edited, *scenes[1:]]
        store.save()
        assert Storage().get_scenes() == store.get_scenes()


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


def test_spectrum_and_sub_isolation():
    from lumina.audio_sync import BAND_EDGES

    for rate in (44100, 48000, 96000):
        hop = 512
        for index, (lo, hi) in enumerate(zip(BAND_EDGES, BAND_EDGES[1:])):
            dsp = AudioDspProcessor(rate)
            frequency = (lo + hi) / 2
            t = np.arange(int(rate * 0.4)) / rate
            signal = 0.3 * np.sin(2 * np.pi * frequency * t)
            for start in range(0, len(signal) - hop, hop):
                dsp.push_mono_samples(signal[start:start + hop])
                _, tick = dsp.step(True, 1 + start / rate)
            assert np.argmax(tick["bands"]) == index, (rate, frequency, tick["bands"])
            assert max(tick["bands"]) > 0.75
            assert sum(value > 0.8 for value in tick["bands"]) <= 2

        for amp in (0.045, 0.45):
            levels = {}
            for frequency in (32, 50, 80, 110, 150, 220):
                dsp = AudioDspProcessor(rate)
                peaks = []
                for i in range(-10, int(rate * 1.3 / hop)):
                    t = (np.arange(hop) + i * hop) / rate
                    signal = amp * np.sin(2 * np.pi * frequency * t) * np.clip(t / 0.1, 0, 1)
                    dsp.push_mono_samples(signal)
                    rgb, tick = dsp.step(True, 1 + t[0], react_mode="sub_808", min_floor=0)
                    if t[0] > 0.30:
                        assert tick["kick"] < 0.1, (rate, frequency, tick)
                    if t[0] > 0.70:
                        peaks.append(max(rgb))
                        if frequency < 92:
                            assert tick["sub"] > 0.8, (rate, frequency, tick["sub"])
                        else:
                            assert tick["sub"] < 0.1, (rate, frequency, tick["sub"])
                levels[frequency] = np.mean(peaks)
            assert levels[50] > 140
            assert levels[110] < levels[50] * 0.5
            assert max(levels[150], levels[220]) < levels[50] * 0.15

        # A continuous sweep must move across the low bands without gaps or jumps.
        t = np.arange(rate * 4) / rate
        sweep = 0.4 * np.sin(2 * np.pi * (20 * t + 0.5 * (230 / 4) * t ** 2))
        dsp = AudioDspProcessor(rate)
        winners = []
        for start in range(0, len(sweep) - hop, hop):
            dsp.push_mono_samples(sweep[start:start + hop])
            _, tick = dsp.step(True, 1 + start / rate)
            if start / rate > 0.2:
                winners.append(int(np.argmax(tick["bands"])))
        assert sorted(set(winners)) == list(range(6)), (rate, set(winners))
        assert np.all(np.diff(winners) >= 0)


def test_snare_click_and_simultaneous_hat():
    # The same bright snare, with or without a simultaneous high hat.
    for rate in (44100, 48000, 96000):
        hop = round(rate * 512 / 48000)
        for add_hat in (False, True):
            dsp = AudioDspProcessor(rate)
            hits = {"snare": 0, "hat": 0}
            for i in range(24):
                t = np.maximum(0, ((i - 5) * hop + np.arange(hop)) / rate)
                signal = 0.45 * np.sin(2 * np.pi * 3200 * t) + 0.16 * np.sin(2 * np.pi * 7200 * t)
                if add_hat:
                    signal += 0.16 * np.sin(2 * np.pi * 12000 * t)
                dsp.push_mono_samples(signal * np.exp(-50 * t))
                _, tick = dsp.step(True, 1 + i * hop / rate)
                for key in hits:
                    hits[key] += tick[key] == 1
            assert hits == {"snare": 1, "hat": int(add_hat)}, (rate, add_hat, hits)


def test_quiet_drum_rolls():
    # 16th notes at 150 BPM, including ghost notes after strong accents.
    for rate in (44100, 48000, 96000):
        hop = round(rate * 512 / 48000)
        time = np.arange(rate * 2) / rate
        for drum in ("hat", "snare"):
            dsp = AudioDspProcessor(rate)
            signal = 0.45 * np.sin(2 * np.pi * 50 * time)
            expected = 0.35 + np.arange(12) * 0.1
            for i, start in enumerate(expected):
                t = np.maximum(0, time - start)
                amp = 0.30 if i % 4 == 0 else 0.045
                if drum == "hat":
                    pulse = np.sin(2 * np.pi * 8700 * t)
                else:
                    pulse = 0.55 * np.sin(2 * np.pi * 220 * t) + 0.45 * np.sin(2 * np.pi * 3200 * t)
                signal += amp * pulse * np.exp(-60 * t)
            hits = {"hat": [], "snare": []}
            for start in range(0, len(signal) - hop, hop):
                dsp.push_mono_samples(signal[start:start + hop])
                _, tick = dsp.step(True, 1 + start / rate)
                for key in hits:
                    if tick[key] == 1:
                        hits[key].append((start + hop) / rate)
            other = "snare" if drum == "hat" else "hat"
            assert not hits[other], (rate, drum, hits)
            assert len(hits[drum]) == len(expected), (rate, drum, hits)
            assert all(0 <= actual - onset <= 0.05 for actual, onset in zip(hits[drum], expected))

    # Neither a sustained note nor a low noise floor should pulse between hits.
    rng = np.random.default_rng(42)
    dsp = AudioDspProcessor(48000)
    for i in range(160):
        t = (i * 512 + np.arange(512)) / 48000
        samples = 0.0004 * rng.standard_normal(512)
        if i >= 60:
            samples += 0.25 * np.sin(2 * np.pi * 440 * t) * np.clip((t - 0.64) / 0.1, 0, 1)
        dsp.push_mono_samples(samples)
        _, tick = dsp.step(True, 1 + t[0])
        assert tick["hat"] == tick["snare"] == 0, (i, tick)



def test_cymbal_settings_roundtrip():
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    from pathlib import Path
    from lumina.audio_sync import AudioSyncEngine
    from lumina.storage import Storage

    with TemporaryDirectory() as root, patch("lumina.storage._config_dir", return_value=Path(root)):
        # Simulate an existing profile with only a hat control.
        storage = Storage()
        audio = storage.data["audio"]
        audio.pop("ride_gain")
        audio.pop("crash_gain")
        audio["hat_gain"] = 0.8
        storage.save()
        storage = Storage()
        audio = storage.data["audio"]
        assert audio["ride_gain"] == audio["crash_gain"] == 1
        with patch("threading.Thread.start"):
            engine = AudioSyncEngine(lambda *_: None)
        engine.configure(**audio)
        engine.configure(ride_gain=1.35, crash_gain=0.0)
        audio.update(engine.get_config())
        storage.save()
        restored = Storage().data["audio"]
        assert (restored["hat_gain"], restored["ride_gain"], restored["crash_gain"]) == (0.8, 1.35, 0.0)


def test_cymbal_separation():
    channels = ("hat", "ride", "crash")
    for rate in (44100, 48000, 96000):
        hop = 1024 if rate == 96000 else 512
        t = np.arange(64 * hop) / rate - 0.32

        def band(lo, hi):
            # Deterministic multisine with quadratic phases, also used on Android.
            freqs = range(lo, hi, 83)
            return sum(np.sin(2 * np.pi * f * t + np.pi * i * i / len(freqs))
                       for i, f in enumerate(freqs)) / np.sqrt(len(freqs))

        signals = (
            np.sin(2 * np.pi * 8700 * t),
            band(7000, 12500) + 0.35 * band(3800, 4900),
            (band(6000, 12000) + 1.4 * band(3500, 5300) + 1.5 * band(500, 1450))
            * np.clip(t / 0.05, 0, 1),
        )
        for name, signal, decay in zip(channels, signals, (70, 7, 4)):
            pcm = signal * 0.065 * (t >= 0) * (t < 0.14) * np.exp(-np.maximum(0, t) * decay)
            for enabled in (True, False):
                dsp = AudioDspProcessor(rate)
                hits = []
                for i in range(0, len(pcm), hop):
                    dsp.push_mono_samples(pcm[i:i + hop].astype(np.float32))
                    _, tick = dsp.step(True, 1 + i / rate, react_mode="vocal_spark",
                                       **{name + "_gain": float(enabled)})
                    for key in channels:
                        if tick[key] == 1:
                            hits.append(key)
                            assert 0 <= t[i] + hop / rate <= 0.05
                assert hits == ([name] if enabled else []), (rate, name, enabled, hits)


def test_drum_onsets_and_controls():
    for rate in (44100, 48000, 96000):
        hop = round(rate * 512 / 48000)
        dsp = AudioDspProcessor(rate)
        t = np.arange(rate * 2) / rate
        # A sustained sub, a harmonic voice-like tone and three descending drum attacks.
        mix = 0.16 * np.sin(2 * np.pi * 40 * t) + 0.1 * np.sin(2 * np.pi * 330 * t)
        expected = (0.4, 0.85, 1.4)
        for onset in expected:
            phase = np.maximum(0, t - onset)
            mix += 0.65 * np.exp(-phase * 20) * np.sin(2 * np.pi * (60 * phase + 1.5 * (1 - np.exp(-50 * phase))))
        kicks = []
        for start in range(0, len(mix) - hop, hop):
            dsp.push_mono_samples(mix[start:start + hop])
            _, tick = dsp.step(True, 1 + start / rate)
            if start / rate > 0.25 and tick["kick"] == 1:
                kicks.append((start + hop) / rate)
        assert len(kicks) == len(expected), (rate, kicks)
        assert all(0 <= actual - onset <= 0.05 for actual, onset in zip(kicks, expected))
        for i in range(18):
            rgb, tick = dsp.step(False, 3.0 + i * 0.04, react_mode="sub_808", min_floor=0)
        assert max(rgb) == 0 and max(tick["bands"]) < 0.01

    # Transient controls must independently mute flash and solo output.
    for frequency, drum in ((65, "kick"), (3200, "snare"), (8900, "hat")):
        for enabled in (False, True):
            dsp = AudioDspProcessor()
            hits = set()
            for i in range(10):
                t = (np.arange(512) + i * 512) / 48000
                dsp.push_mono_samples(0.5 * np.sin(2 * np.pi * frequency * t))
                _, tick = dsp.step(True, 1 + t[0], **{drum + "_gain": float(enabled)})
                hits.update(key for key in ("kick", "snare", "hat") if tick[key] == 1)
            assert hits == ({drum} if enabled else set()), (frequency, enabled, hits)

    for include_kick in (True, False):
        dsp = AudioDspProcessor()
        signal = 0.7 * np.sin(2 * np.pi * 65 * np.arange(512) / 48000)
        dsp.push_mono_samples(signal)
        rgb, tick = dsp.step(True, 1, react_mode="sub_808", min_floor=0, sub_kick=include_kick)
        assert tick["kick"] == 1
        assert (max(rgb) > 10) == include_kick

    dsp = AudioDspProcessor()
    for i in range(45):
        t = (np.arange(512) + i * 512) / 48000
        dsp.push_mono_samples(0.5 * np.sin(2 * np.pi * 50 * t))
        gains = [1.0] * 16
        if i >= 35:
            gains[1] = 0.0
        rgb, tick = dsp.step(True, 1 + t[0], solo_band=1, band_gains=gains)
        if i == 30:
            assert max(rgb) > 180
    assert max(rgb) < 3 and tick["bands"][1] < 0.005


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


def test_ble_single_advertisement():
    import asyncio
    from unittest.mock import AsyncMock

    dev = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", name="ELK-BLEDOM",
                          details=SimpleNamespace(adv=SimpleNamespace(is_connectable=True, bluetooth_address_type=0)))
    adv = SimpleNamespace(rssi=-74, service_uuids=[protocol.SERVICE_UUID])
    char = SimpleNamespace(uuid="fff3", properties=["write-without-response"])
    miss = (None, None, "", 4000, {})
    hit = (dev, -74, dev.name, 250, {"connectable": True, "address_type": "public"})
    bm = BleManager()
    try:
        bm.device_address = dev.address
        bm.device_name = dev.name
        with patch("lumina.ble_manager._HAS_WINRT_BLE", False), \
                patch("lumina.ble_manager.BleakClient") as client, \
                patch.object(bm, "_pick_write_char", return_value=(char, "elk")), \
                patch.object(bm, "_force_release_bleak_session", new_callable=AsyncMock), \
                patch.object(bm, "_find_device_fast", side_effect=[miss, miss, hit, asyncio.CancelledError]) as find, \
                patch("lumina.ble_manager.asyncio.sleep", new_callable=AsyncMock):
            client.return_value.connect = AsyncMock()
            # Two quick misses, then just one advertisement in passive standby.
            asyncio.run_coroutine_threadsafe(bm._watchdog_loop(), bm._loop).result(timeout=3)
            assert bm.connected and find.await_count == 3
            assert client.call_args.args[0] is dev
            bm.disconnect()

            bm.auto_reconnect = False
            with patch("lumina.ble_manager.BleakScanner.discover", return_value={dev.address: (dev, adv)}):
                assert bm.scan()[0]["address"] == dev.address
            assert bm.connect(dev.address.lower())["connected"]
            assert client.call_args.args[0] is dev and find.await_count == 3
            bm.disconnect()
            find.side_effect = [miss, miss, miss]
            assert not bm.connect(dev.address)["connected"]
            with patch("lumina.ble_manager.BleakScanner.discover", return_value={dev.address: (dev, adv)}):
                bm.scan()
                assert not bm.connect("00:11:22:33:44:55")["connected"]
                bm.scan()
                bm._scan_expires = 0
                assert not bm.connect(dev.address)["connected"]
                assert find.await_count == 6 and client.call_count == 2

                bm.scan()
                client.return_value.connect.side_effect = [OSError("GATT failure"), None]
                find.side_effect = [hit]
                assert bm.connect(dev.address)["connected"]
                assert find.await_count == 7 and client.call_count == 4
                bm.disconnect()
    finally:
        bm.shutdown()


def test_ble_windows_known_strip():
    import asyncio
    from unittest.mock import AsyncMock, Mock

    address = "AA:BB:CC:DD:EE:FF"
    known = SimpleNamespace(bluetooth_address=0xAABBCCDDEEFF, name="ELK-BLEDOM  ", close=Mock())
    char = SimpleNamespace(uuid="fff3", properties=["write-without-response"])
    bm = BleManager()
    try:
        bm.device_address, bm.device_name = address, "ELK-BLEDOM"
        with patch("lumina.ble_manager._HAS_WINRT_BLE", True), \
                patch("lumina.ble_manager.BluetoothLEDevice", create=True) as winrt, \
                patch("lumina.ble_manager.BleakClient") as client, \
                patch.object(bm, "_pick_write_char", return_value=(char, "elk")), \
                patch.object(bm, "_force_release_bleak_session", new_callable=AsyncMock), \
                patch.object(bm, "_find_device_fast", return_value=(None, None, "", 4000, {})) as find, \
                patch("lumina.ble_manager.asyncio.sleep", side_effect=[None, None, asyncio.CancelledError]):
            winrt.from_bluetooth_address_async = AsyncMock(return_value=known)
            client.return_value.connect = AsyncMock()
            asyncio.run_coroutine_threadsafe(bm._watchdog_loop(initial_immediate=True), bm._loop).result(timeout=3)
            assert bm.connected and find.await_count == 1
            assert client.call_args.args[0].address == address and bm.device_rssi is None
            known.close.assert_called_once()
            bm.disconnect()

            bm.auto_reconnect = False
            known.name = "Other device"
            assert not bm.connect(address, "ELK-BLEDOM")["connected"]
            assert client.call_count == 1 and known.close.call_count == 2
            known.name = "ELK-BLEDOM"
            known.bluetooth_address += 1
            assert not bm.connect(address, "ELK-BLEDOM")["connected"]
            assert client.call_count == 1 and known.close.call_count == 3
    finally:
        bm.shutdown()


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


def test_studio_mixing_routing_and_capture():
    studio = MusicStudio({
        "mixer": True, "screen_mix": 0.5,
        "channels": {"kick": {"color": "#ff0000", "release_ms": 100}},
        "night": {"enabled": False, "start": 1320, "end": 420, "brightness": 0.2},
    })
    studio.set_screen((0, 0, 1))
    rgb, raw = studio.render((0, 255, 0), {"kick": 1.0}, 1.0)
    assert rgb == (127.5, 0.0, 127.5)
    studio.capture("start")
    studio.sample(rgb, raw, 1.0)
    assert studio.routed_color("test", "bass", 100, rgb, 1.0, "audio") is None
    rgb, raw = studio.render((0, 255, 0), {}, 1.11)
    studio.sample(rgb, raw, 1.11)
    assert studio.routed_color("test", "bass", 100, rgb, 1.11, "audio") == (255.0, 0.0, 0.0)
    frames = studio.capture("stop")["frames"]
    assert [f[0] for f in frames] == [0, 110]
    assert frames[0][4:7] == [0.0, 1.0, 0.0]
    for i in range(600):
        studio.sample(rgb, raw, 2 + i * 0.021)
    recent = studio.capture("recent")["frames"]
    assert recent[-1][0] <= 10000 and len(recent) < 510
    config = studio.config
    config["night"]["enabled"] = True
    studio.configure(config)
    white = (255, 255, 255)
    assert studio.limit(white, 9.0, minute=12 * 60) == white
    first = studio.limit(white, 10.0, minute=23 * 60)
    late = studio.limit(white, 12.0, minute=3 * 60)
    assert 0 < first[0] < late[0] <= 51


def test_cymbal_tail_details():
    for target, tail, snap, spread in (
        ("closed_hat", 0.01, 0.02, 0.70), ("open_hat", 0.15, 0.04, 0.70), ("crash", 0.18, 0.33, 0.77),
    ):
        analyzer = CymbalDetail()
        assert analyzer.step(1, .01, "hat", .25, .35, .1, spread, 1, 1) is None
        for i in range(1, 5):
            assert analyzer.step(1 + i * .01, .01, None, tail, snap, tail / 2, spread, 1, 1) is None
        assert analyzer.step(1.05, .01, None, tail, snap, tail / 2, spread, 1, 1) == target


if __name__ == "__main__":
    test_protocol_packets()
    test_calibration()
    test_all_default_scenes()
    test_scene_continuity_and_upgrade()
    test_kelvin_circadian_sunrise()
    test_multi_protocol_and_winrt_meta()
    test_audio_dsp_12_modes_and_kick_snare()
    test_spectrum_and_sub_isolation()
    test_drum_onsets_and_controls()
    test_cymbal_separation()
    test_cymbal_settings_roundtrip()
    test_quiet_drum_rolls()
    test_snare_click_and_simultaneous_hat()
    test_yandex_smart_home_endpoints()
    test_ble_single_advertisement()
    test_ble_windows_known_strip()
    test_ble_resilience_v42()
    test_bt_adapter_parsing_and_hard_reset_v421()
    test_studio_mixing_routing_and_capture()
    test_cymbal_tail_details()
    print("ALL UNIT TESTS PASSED!")
