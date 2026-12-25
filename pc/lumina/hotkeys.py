"""Windows System Tray icon (pystray) and Global Hotkeys (pynput)."""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional, Tuple

from PIL import Image, ImageDraw

log = logging.getLogger("lumina.desktop")

try:
    import pystray
except Exception:
    pystray = None  # type: ignore[assignment]

try:
    from pynput import keyboard as pynput_kb
except Exception:
    pynput_kb = None  # type: ignore[assignment]


def make_orb_icon(rgb: Tuple[int, int, int] = (0, 210, 255), size: int = 64) -> Image.Image:
    """Draws a glowing neon LED orb icon for the Windows system tray and taskbar."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r, g, b = rgb

    # Soft outer halo
    for step in range(8, 0, -1):
        pad = 2 + (8 - step) * 2
        alpha = int(18 + step * 14)
        draw.ellipse((pad, pad, size - pad, size - pad), fill=(r, g, b, min(255, alpha)))

    # Crisp neon ring & bright core
    draw.ellipse((12, 12, size - 12, size - 12), fill=(r, g, b, 245), outline=(255, 255, 255, 210), width=2)
    hl = (min(255, r + 110), min(255, g + 110), min(255, b + 110), 220)
    draw.ellipse((20, 18, 36, 34), fill=hl)
    return img


class DesktopIntegration:
    """Manages tray icon + global hotkeys cleanly without blocking the UI thread."""

    def __init__(
        self,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        on_toggle_power: Callable[[], None],
        on_quick_scene: Callable[[int], None],
        on_toggle_ambilight: Callable[[], None],
        on_toggle_audio: Callable[[], None],
        on_toggle_overlay: Optional[Callable[[], None]] = None,
    ):
        self._on_show = on_show
        self._on_quit = on_quit
        self._on_toggle_power = on_toggle_power
        self._on_quick_scene = on_quick_scene
        self._on_toggle_ambilight = on_toggle_ambilight
        self._on_toggle_audio = on_toggle_audio
        self._on_toggle_overlay = on_toggle_overlay

        self._tray: Optional["pystray.Icon"] = None
        self._tray_lock = threading.Lock()
        self._tray_ready = False
        self._tray_thread: Optional[threading.Thread] = None
        self._hk_listener = None
        self._hotkeys_enabled = False

    @property
    def tray_available(self) -> bool:
        return self._tray_ready

    def start_tray(self) -> None:
        if pystray is None or self._tray is not None:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem("Открыть leeeed", lambda _i, _m: self._on_show(), default=True),
                pystray.MenuItem("Мини-пульт (Ctrl+Alt+Space)", lambda _i, _m: self._on_toggle_overlay() if self._on_toggle_overlay else None),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Вкл / Выкл ленту (Ctrl+Alt+L)", lambda _i, _m: self._on_toggle_power()),
                pystray.MenuItem("Новогодний градиент (Ctrl+Alt+1)", lambda _i, _m: self._on_quick_scene(0)),
                pystray.MenuItem("Красный ↔ Синий (Ctrl+Alt+2)", lambda _i, _m: self._on_quick_scene(1)),
                pystray.MenuItem("Новогодний рассвет (Ctrl+Alt+3)", lambda _i, _m: self._on_quick_scene(2)),
                pystray.MenuItem("Ambilight под экран (Ctrl+Alt+A)", lambda _i, _m: self._on_toggle_ambilight()),
                pystray.MenuItem("Цветомузыка ПК (Ctrl+Alt+M)", lambda _i, _m: self._on_toggle_audio()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Выход", lambda _i, _m: self._on_quit()),
            )
            tray = pystray.Icon("leeeed", make_orb_icon((255, 30, 86)), "leeeed — Умная подсветка", menu)
            self._tray = tray

            def _setup(icon):
                icon.visible = True
                if self._tray is icon:
                    self._tray_ready = True
                else:
                    icon.stop()

            def _run():
                try:
                    tray.run(_setup)
                finally:
                    self._tray_ready = False

            self._tray_thread = threading.Thread(target=_run, name="LuminaTray", daemon=True)
            self._tray_thread.start()
        except Exception as exc:
            log.warning("Tray start failed: %s", exc)

    def update_tray_color(self, rgb: Tuple[int, int, int]) -> None:
        if not self._tray_ready or self._tray is None:
            return
        if not self._tray_lock.acquire(blocking=False):
            return
        try:
            if self._tray is not None and self._tray_ready:
                self._tray.icon = make_orb_icon(rgb)
        except Exception:
            pass
        finally:
            self._tray_lock.release()

    def set_hotkeys_enabled(self, enabled: bool) -> None:
        if pynput_kb is None:
            return
        if enabled == self._hotkeys_enabled:
            return
        self._stop_hotkeys()
        self._hotkeys_enabled = enabled
        if not enabled:
            return
        try:
            mapping = {
                "<ctrl>+<alt>+l": self._on_toggle_power,
                "<ctrl>+<alt>+1": lambda: self._on_quick_scene(0),
                "<ctrl>+<alt>+2": lambda: self._on_quick_scene(1),
                "<ctrl>+<alt>+3": lambda: self._on_quick_scene(2),
                "<ctrl>+<alt>+4": lambda: self._on_quick_scene(3),
                "<ctrl>+<alt>+5": lambda: self._on_quick_scene(4),
                "<ctrl>+<alt>+a": self._on_toggle_ambilight,
                "<ctrl>+<alt>+m": self._on_toggle_audio,
                "<ctrl>+<alt>+<space>": lambda: self._on_toggle_overlay() if self._on_toggle_overlay else None,
            }
            self._hk_listener = pynput_kb.GlobalHotKeys(mapping)
            self._hk_listener.daemon = True
            self._hk_listener.start()
        except Exception as exc:
            log.warning("Global hotkeys start failed: %s", exc)

    def _stop_hotkeys(self) -> None:
        if self._hk_listener is not None:
            try:
                self._hk_listener.stop()
            except Exception:
                pass
            self._hk_listener = None

    def shutdown(self) -> None:
        self._stop_hotkeys()
        self._tray_ready = False
        with self._tray_lock:
            tray, self._tray = self._tray, None
        if tray is not None:
            tray.stop()
        if self._tray_thread is not None and self._tray_thread is not threading.current_thread():
            self._tray_thread.join(timeout=0.75)
