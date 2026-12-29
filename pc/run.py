"""LuminaLED Windows Desktop Application launcher."""
from __future__ import annotations

import ctypes
import faulthandler
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

import webview

from lumina import __version__
from lumina.api import LuminaController
from lumina.updates import WindowsUpdates, confirm_startup
from lumina.hotkeys import DesktopIntegration
from lumina.icon_art import generate_app_ico
from lumina.storage import get_config_dir, get_log_path
from lumina.wifi_server import ALLOWED_METHODS


log = logging.getLogger("leeeed")
_MUTEX_NAME = "Local\\leeeed_SingleInstance_v4"
_SHUTDOWN_EVENT_NAME = "Local\\leeeed_ShuttingDown_v4"
_SHUTDOWN_TIMEOUT = 10.0
_INSTANCE_MUTEX_HANDLE = None
_SHUTDOWN_EVENT_HANDLE = None


class _JsBridge:
    """Flat method-only proxy so pywebview doesn't recursively inspect threads/locks/numpy objects."""

    def __init__(self, controller: LuminaController) -> None:
        self.yandex_music = controller.yandex_music  # Local WebView only.
        for name in ALLOWED_METHODS:
            fn = getattr(controller, name, None)
            if callable(fn):
                setattr(self, name, fn)

def _setup_logging() -> None:
    log_path = get_log_path()
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers: list[logging.Handler] = []
    try:
        fh = logging.handlers.RotatingFileHandler(
            str(log_path),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        handlers.append(fh)
    except Exception:
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        handlers.append(sh)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in handlers:
        root.addHandler(h)

    # Keep noisy third-party loggers tidy while preserving all leeeed & bleak warnings
    logging.getLogger("bleak").setLevel(logging.WARNING)
    logging.getLogger("comtypes").setLevel(logging.WARNING)

    def _excepthook(exc_type, exc_value, exc_tb):
        logging.getLogger("leeeed.crash").critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_excepthook(args):
        logging.getLogger("leeeed.crash").critical(
            "Unhandled thread exception in %s",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    logging.getLogger("leeeed").info("=== leeeed v%s starting (log: %s) ===", __version__, log_path)


def _activate_existing_window() -> bool:
    user32 = ctypes.windll.user32
    hwnd_type = ctypes.c_void_p
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = hwnd_type
    hwnd = user32.FindWindowW(None, "leeeed")
    if not hwnd:
        return False
    user32.SendMessageTimeoutW.argtypes = [
        hwnd_type, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
        ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    # Probe WM_NULL with SMTO_ABORTIFHUNG before asking Windows to show the form.
    if not user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, 250, None):
        return False
    user32.IsIconic.argtypes = [hwnd_type]
    user32.ShowWindowAsync.argtypes = [hwnd_type, ctypes.c_int]
    if not user32.ShowWindowAsync(hwnd, 9 if user32.IsIconic(hwnd) else 5):  # SW_RESTORE / SW_SHOW
        return False
    user32.SetForegroundWindow.argtypes = [hwnd_type]
    user32.SetForegroundWindow(hwnd)
    return True


def _acquire_single_instance_or_activate() -> bool:
    """Keep BLE exclusive and allow an immediate relaunch while the old process exits."""
    global _INSTANCE_MUTEX_HANDLE, _SHUTDOWN_EVENT_HANDLE
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint
    kernel32.ResetEvent.argtypes = [ctypes.c_void_p]

    deadline = time.monotonic() + _SHUTDOWN_TIMEOUT + 1.0
    while True:
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        err = ctypes.get_last_error()
        if not handle:
            log.error("Не удалось создать мьютекс leeeed: Win32 %d", err)
            return False
        if err != 183:  # ERROR_ALREADY_EXISTS
            _INSTANCE_MUTEX_HANDLE = handle
            _SHUTDOWN_EVENT_HANDLE = kernel32.CreateEventW(None, True, False, _SHUTDOWN_EVENT_NAME)
            if _SHUTDOWN_EVENT_HANDLE:
                kernel32.ResetEvent(_SHUTDOWN_EVENT_HANDLE)
            return True

        # A duplicate launch must drop its handle so it cannot keep the mutex alive.
        kernel32.CloseHandle(handle)
        event = kernel32.OpenEventW(0x00100000, False, _SHUTDOWN_EVENT_NAME)  # SYNCHRONIZE
        shutting_down = False
        if event:
            try:
                shutting_down = kernel32.WaitForSingleObject(event, 0) == 0  # WAIT_OBJECT_0
            finally:
                kernel32.CloseHandle(event)
        if not shutting_down and _activate_existing_window():
            log.info("Открыто окно запущенного экземпляра leeeed")
            return False
        if time.monotonic() >= deadline:
            log.warning("Процесс leeeed уже запущен, но его окно недоступно")
            return False
        time.sleep(0.25)


_KEEP_ICONS: list = []


def _set_windows_app_id(app_id: str = "leeeed.SmartLED.App") -> None:
    """Assigns explicit AppUserModelID so Windows 11 taskbar uses our own icon and grouping."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def _resolve_icon_path() -> Path:
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "leeeed.ico")
    candidates.append(Path(__file__).resolve().parent / "leeeed.ico")
    for p in candidates:
        if p.exists() and p.stat().st_size > 1000:
            return p
    cached = get_config_dir() / "leeeed.ico"
    if not cached.exists() or cached.stat().st_size < 1000:
        generate_app_ico(cached)
    return cached


def _apply_win32_window_icon(hwnd: int, ico_path: Path) -> bool:
    """Sets ICON_BIG (taskbar/Alt+Tab) and ICON_SMALL (titlebar) directly via Win32 API."""
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_void_p,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        SM_CXICON = 11
        SM_CYICON = 12
        SM_CXSMICON = 49
        SM_CYSMICON = 50
        GCLP_HICON = -14
        GCLP_HICONSM = -34

        big_w = max(32, int(user32.GetSystemMetrics(SM_CXICON) or 32))
        big_h = max(32, int(user32.GetSystemMetrics(SM_CYICON) or 32))
        sm_w = max(16, int(user32.GetSystemMetrics(SM_CXSMICON) or 16))
        sm_h = max(16, int(user32.GetSystemMetrics(SM_CYSMICON) or 16))

        h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, big_w, big_h, LR_LOADFROMFILE)
        h_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, sm_w, sm_h, LR_LOADFROMFILE)

        set_class_ptr = getattr(user32, "SetClassLongPtrW", user32.SetClassLongW)
        set_class_ptr.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        set_class_ptr.restype = ctypes.c_void_p

        if h_big:
            _KEEP_ICONS.append(h_big)
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
            set_class_ptr(hwnd, GCLP_HICON, h_big)
        if h_small:
            _KEEP_ICONS.append(h_small)
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
            set_class_ptr(hwnd, GCLP_HICONSM, h_small)
        return bool(h_big or h_small)
    except Exception as exc:
        logging.getLogger("leeeed").warning("Win32 icon apply failed: %s", exc)
        return False


def _apply_winforms_icon(window, ico_path: Path) -> None:
    """Non-blocking Form.Icon update on WinForms UI thread so minimize/restore preserves our icon."""
    try:
        form = getattr(window, "native", None)
        if form is None or not getattr(form, "IsHandleCreated", False):
            return
        import System.Drawing as SD  # type: ignore
        import System.Windows.Forms as SWF  # type: ignore

        icon_obj = SD.Icon(str(ico_path))
        _KEEP_ICONS.append(icon_obj)

        def _assign():
            try:
                form.Icon = icon_obj
                form.ShowIcon = True
            except Exception:
                pass

        if getattr(form, "InvokeRequired", False):
            form.BeginInvoke(SWF.MethodInvoker(_assign))
        else:
            _assign()
    except Exception:
        pass


def _post_window_action(window, action) -> bool:
    """Keep the tray and keyboard hooks independent of the window's message loop."""
    def invoke() -> None:
        try:
            action()
        except Exception:
            log.exception("Ошибка команды окна")

    try:
        if sys.platform == "win32":
            form = window.native
            if form is None or form.IsDisposed or not form.IsHandleCreated:
                return False
            from System.Windows.Forms import MethodInvoker  # type: ignore

            form.BeginInvoke(MethodInvoker(invoke))
        else:
            invoke()
        return True
    except Exception:
        log.debug("Не удалось передать команду окну", exc_info=True)
        return False


def _apply_window_chrome(window, window_title: str, ico_path: Path, caption_bgr: int = 0x00100C09) -> None:
    """Applies Windows 11 Dark Title Bar + crisp Taskbar/Titlebar/Alt+Tab icon to the pywebview HWND."""
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        for _ in range(50):
            hwnd = int(user32.FindWindowW(None, window_title) or 0)
            if hwnd:
                dark = ctypes.c_int(1)
                dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
                dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
                cap = ctypes.c_uint32(caption_bgr)
                dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
                _apply_win32_window_icon(hwnd, ico_path)
                _apply_winforms_icon(window, ico_path)
                return
            time.sleep(0.08)
    except Exception:
        pass


def _web_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "web"
    return Path(__file__).resolve().parent / "web"


def _primary_work_area() -> tuple[int, int, int, int]:
    try:
        import ctypes.wintypes as wt
        rect = wt.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass
    return 0, 0, 1920, 1040


def _apply_win11_round_corners(window_title: str) -> None:
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        for _ in range(25):
            hwnd = int(user32.FindWindowW(None, window_title) or 0)
            if hwnd:
                pref = ctypes.c_int(2)  # DWMWCP_ROUND
                dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
                return
            time.sleep(0.06)
    except Exception:
        pass


def main() -> None:
    _setup_logging()
    if not _acquire_single_instance_or_activate():
        return
    _set_windows_app_id("leeeed.SmartLED.App")
    ico_path = _resolve_icon_path()
    controller = LuminaController()
    window_holder = {"window": None, "overlay": None, "overlay_visible": False}
    quit_lock = threading.Lock()
    quit_requested = threading.Event()
    can_close_windows = threading.Event()
    shutdown_complete = threading.Event()
    try:
        shutdown_log = (get_config_dir() / "leeeed-shutdown.log").open("ab")
    except OSError:
        shutdown_log = None

    def show_window() -> bool:
        w = window_holder["window"]
        if w is None or quit_requested.is_set():
            return False

        def show() -> None:
            if not quit_requested.is_set():
                w.show()
                w.restore()

        return _post_window_action(w, show)

    def toggle_overlay() -> None:
        ov = window_holder["overlay"]
        if ov is None or quit_requested.is_set():
            return

        def toggle() -> None:
            if quit_requested.is_set():
                return
            if window_holder["overlay_visible"]:
                ov.hide()
                window_holder["overlay_visible"] = False
            else:
                ov.show()
                window_holder["overlay_visible"] = True
                threading.Thread(target=_apply_win11_round_corners, args=("leeeed · Быстрый пульт",), daemon=True).start()

        _post_window_action(ov, toggle)

    def finish_shutdown(reason: str) -> None:
        log.info("Завершение leeeed (%s)", reason)
        try:
            for name, cleanup in (("controller", controller.shutdown), ("tray", desktop.shutdown)):
                try:
                    cleanup()
                except Exception:
                    log.exception("Ошибка при завершении %s", name)
        finally:
            can_close_windows.set()
            # WinForms exits only after the last form closes, including the hidden HUD.
            for key in ("overlay", "window"):
                w = window_holder[key]
                if w is not None:
                    try:
                        w.destroy()
                    except Exception:
                        log.exception("Ошибка при закрытии окна %s", key)
            log.info("Завершение leeeed выполнено")
            shutdown_complete.set()

    def quit_app(reason: str = "выход из трея") -> None:
        with quit_lock:
            if quit_requested.is_set():
                return
            quit_requested.set()
            if _SHUTDOWN_EVENT_HANDLE:
                set_event = ctypes.windll.kernel32.SetEvent
                set_event.argtypes = [ctypes.c_void_p]
                set_event(_SHUTDOWN_EVENT_HANDLE)
            # Bound even native cleanup that gets stuck. Dump the thread stacks before exiting.
            if shutdown_log is not None:
                faulthandler.dump_traceback_later(_SHUTDOWN_TIMEOUT, file=shutdown_log, exit=True)
            else:
                deadline = threading.Timer(_SHUTDOWN_TIMEOUT, os._exit, args=(1,))
                deadline.daemon = True
                deadline.start()
            threading.Thread(target=finish_shutdown, args=(reason,), name="LeeeedShutdown", daemon=True).start()

    desktop = DesktopIntegration(
        on_show=show_window,
        on_quit=quit_app,
        on_toggle_power=controller.toggle_power,
        on_quick_scene=controller.start_quick_scene_by_index,
        on_toggle_ambilight=controller.toggle_ambilight,
        on_toggle_audio=controller.toggle_audio,
        on_toggle_overlay=toggle_overlay,
    )
    controller.bind_desktop(
        on_tray_color=desktop.update_tray_color,
        set_hotkeys=desktop.set_hotkeys_enabled,
        on_toggle_overlay=toggle_overlay,
        on_show_window=show_window,
    )
    desktop.start_tray()

    bridge = _JsBridge(controller)
    if sys.platform == "win32":
        updates = WindowsUpdates(controller.storage, lambda: quit_app("обновление"))
        bridge.check_for_updates = updates.check_for_updates
        bridge.install_update = updates.install_update
        bridge.update_progress = updates.update_progress
        bridge.confirm_startup = confirm_startup
    index_path = _web_dir() / "index.html"
    win_title = "leeeed"
    window = webview.create_window(
        title=win_title,
        url=index_path.as_uri(),
        js_api=bridge,
        width=1220,
        height=820,
        min_size=(880, 620),
        background_color="#050608",
    )
    window_holder["window"] = window

    # Secondary frameless always-on-top Quick HUD Overlay (toggled via Ctrl+Alt+Space)
    overlay_path = _web_dir() / "overlay.html"
    if overlay_path.exists():
        wx, wy, ww, wh = _primary_work_area()
        ov_w, ov_h = 620, 74
        ov_x = wx + max(20, (ww - ov_w) // 2)
        ov_y = wy + max(20, wh - ov_h - 18)
        overlay_win = webview.create_window(
            title="leeeed · Быстрый пульт",
            url=overlay_path.as_uri(),
            js_api=_JsBridge(controller),
            width=ov_w,
            height=ov_h,
            x=ov_x,
            y=ov_y,
            resizable=False,
            frameless=True,
            on_top=True,
            hidden=True,
            background_color="#080a10",
        )
        window_holder["overlay"] = overlay_win

    chrome_applied = {"done": False}

    def apply_chrome_once() -> None:
        if chrome_applied["done"]:
            return
        chrome_applied["done"] = True
        threading.Thread(
            target=_apply_window_chrome,
            args=(window, win_title, ico_path),
            daemon=True,
        ).start()

    window.events.shown += apply_chrome_once
    # Also kick off early so the taskbar icon appears immediately as soon as WinForms creates HWND
    chrome_timer = threading.Timer(0.15, apply_chrome_once)
    chrome_timer.daemon = True
    chrome_timer.start()

    def on_closing() -> bool:
        if can_close_windows.is_set():
            return True
        if (not quit_requested.is_set() and desktop.tray_available
                and controller.storage.data.get("minimize_to_tray", True)):
            try:
                window.hide()
                return False
            except Exception:
                pass
        quit_app("закрытие окна")
        return False

    window.events.closing += on_closing
    exit_code = 0
    try:
        webview.start(debug=False)
    except Exception:
        log.exception("Ошибка WebView")
        exit_code = 1
    finally:
        quit_app("выход WebView")
        shutdown_complete.wait()
        # A stranded WebView bridge thread must not keep the mutex and process alive.
        os._exit(exit_code)


if __name__ == "__main__":
    main()
