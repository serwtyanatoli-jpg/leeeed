import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lumina.api import LuminaController
from lumina.wifi_server import ALLOWED_METHODS
from lumina.yandex_music import AutoStyle, YandexMusic, is_yandex, cover_colors


class MusicTests(unittest.TestCase):
    def test_only_yandex(self):
        self.assertTrue(is_yandex("ru.yandex.desktop.music"))
        self.assertTrue(is_yandex(r"C:\Apps\Яндекс Музыка.exe"))
        for source in ("Spotify.exe", "browser.exe", "ru.yandex.desktop.music.fake", "music.exe"):
            self.assertFalse(is_yandex(source))
        self.assertNotIn("yandex_music", ALLOWED_METHODS)

    def test_palette(self):
        img = Image.new("RGB", (40, 40))
        gray = cover_colors(img)
        img.paste("red", (0, 0, 4, 4))
        colors = cover_colors(img)
        self.assertEqual(len(set(colors)), 3)
        self.assertNotEqual(gray, colors)
        self.assertTrue(colors[0].startswith("#d2"))
        for color in colors:
            self.assertRegex(color, "^#[a-f0-9]{6}$")

    def test_style_and_tempo(self):
        a = AutoStyle()
        for i in range(31):
            a.step(i / 10, .7, .1, .5, .2, i % 5 == 0, False, 0)
        self.assertEqual((a.bpm, a.style), (120, "kick_invert"))
        for i in range(31, 61):
            a.step(i / 10, 0, 0, 0, 0, False, False, 0)
        self.assertEqual((a.bpm, a.style), (0, "kick_invert"))
        for i in range(61, 91):
            a.step(i / 10, 0, 0, 0, 0, False, False, 0)
        self.assertEqual(a.style, "energy_glow")

    def test_sections(self):
        for expected, sub, snare, heat in (
            ("kick_snare", .1, True, 0), ("sub_808", .9, False, 0), ("drop_rush", .3, False, .8)
        ):
            a = AutoStyle()
            for i in range(31):
                a.step(i / 10, .5, sub, .3, .2, i % 5 == 0, snare and i % 5 == 2, heat)
            self.assertEqual(a.style, expected)

    def test_track_changes_and_local_pins(self):
        ym = YandexMusic()
        storage = SimpleNamespace(data={}, save_debounced=Mock())
        controller = SimpleNamespace(audio=SimpleNamespace(yandex=ym, is_running=lambda: False), storage=storage)
        def request(**args):
            return LuminaController.yandex_music(controller, args)
        request(mode="auto")
        ym.track = dict(key="a", playing=True, art="jpeg", title="private title")
        self.assertTrue(ym.active())
        ym.analysis.bpm = 120
        self.assertEqual(request(key="a", pin="sub_808")["pin"], "sub_808")
        self.assertNotIn("art", request(known="a"))
        self.assertNotIn("private title", str(storage.data))
        ym.track = dict(key="b", playing=True)
        ym.active()
        self.assertEqual(ym.analysis.bpm, 0)
        self.assertFalse(request(key="a", pin="kick_only")["pin"])
        self.assertEqual(ym.pins, {"a": "sub_808"})
        ym.track = dict(key="a", playing=False)
        self.assertIsNone(ym.active())
        request(key="a", pin="")
        self.assertEqual(ym.pins, {})
        request(mode="off")
        self.assertEqual(ym.track, {})


if __name__ == "__main__":
    unittest.main()
