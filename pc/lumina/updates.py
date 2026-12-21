"""Windows-only GitHub Releases client. No remote API can initiate an install."""
from __future__ import annotations

import ctypes
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import __version__
from .storage import get_config_dir

log = logging.getLogger("lumina.updates")
REPO = "serwtyanatoli-jpg/leeeed"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
MAX_SIZE = 256 * 1024 * 1024


class UpdateError(Exception):
    pass


def _open(url):
    request = Request(url, headers={"User-Agent": f"leeeed/{__version__}"})
    return urlopen(request, timeout=15)


def latest_release():
    with _open(LATEST) as response:
        release = json.loads(response.read(1024 * 1024))
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease"):
        return None
    if not re.fullmatch(r"v?(?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2}", tag, re.ASCII):
        raise UpdateError("Не удалось определить версию релиза.")
    version = tag.removeprefix("v")
    if tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split("."))):
        return None

    assets = {asset["name"]: asset["size"] for asset in release["assets"]}
    size = assets.get("leeeed.exe", 0)
    if not 0 < size <= MAX_SIZE or assets.get("leeeed.exe.sig") != 384:
        raise UpdateError(f"Выпуск {version} пока недоступен для установки.")
    return {
        "version": version, "tag": tag, "size": size,
        "notes": (release.get("body") or "").strip()[:3000],
    }


def _download(url, path, expected, progress):
    received = 0
    with _open(url) as response, path.open("xb") as output:
        while chunk := response.read(256 * 1024):
            received += len(chunk)
            if received > expected:
                raise UpdateError("Размер файла обновления не совпадает.")
            output.write(chunk)
            if progress:
                progress(received * 100 // expected)
    if received != expected:
        raise UpdateError("Загрузка прервалась. Попробуйте ещё раз.")


def _start_helper(package, version):
    source = Path(sys._MEIPASS) / "Updater.exe"
    helper = get_config_dir() / "Updater.exe"
    shutil.copyfile(source, helper)
    child = subprocess.Popen(
        [str(helper), str(os.getpid()), str(package), version],
        cwd=helper.parent, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if child.poll() == 2:
            raise UpdateError("Подпись обновления недействительна. Установка отменена.")
        if child.returncode is not None:
            break
        if Path(str(package) + ".ready").exists():
            return
        time.sleep(0.1)
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=5)
    raise UpdateError("Не удалось запустить установщик обновления.")


def confirm_startup():
    """Called only after the main WebView rendered controller state and a live tick."""
    result = os.environ.pop("LEEEED_UPDATE_RESULT", "")
    event = os.environ.pop("LEEEED_READY_EVENT", "")
    if result == __version__ and event.startswith("Local\\leeeed-ready-"):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenEventW.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p]
        kernel.OpenEventW.restype = ctypes.c_void_p
        handle = kernel.OpenEventW(0x0002, False, event)
        if handle:
            try:
                if kernel.SetEvent(ctypes.c_void_p(handle)):
                    return f"leeeed обновлён до {__version__}"
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
    if result == "rollback":
        return "Обновление не запустилось. Предыдущая версия и настройки восстановлены."
    if result == "failed":
        return "Заменить файл не удалось. Проверьте права на папку приложения."
    return ""


class WindowsUpdates:
    def __init__(self, storage, quit_app):
        self._storage = storage
        self._quit = quit_app
        self._release = None
        self._lock = threading.Lock()
        self._progress = 0
        self._installing = False

    def check_for_updates(self):
        with self._lock:
            if self._installing:
                return {"error": "Установка уже выполняется."}
            self._release = None
            try:
                self._release = latest_release()
                return {"release": self._release, "portable": bool(getattr(sys, "frozen", False))}
            except UpdateError as error:
                return {"error": str(error)}
            except HTTPError as error:
                return {"error": f"GitHub недоступен (HTTP {error.code}). Повторите проверку позже."}
            except (OSError, ValueError, TypeError, KeyError) as error:
                log.warning("Update check: %s", error)
                return {"error": "Не удалось проверить обновления. Проверьте соединение с GitHub."}

    def update_progress(self):
        return self._progress

    def _set_progress(self, percent):
        self._progress = percent

    def install_update(self, version):
        with self._lock:
            release = self._release
            if (self._installing or not getattr(sys, "frozen", False) or not release
                    or version != release["version"]):
                return {"error": "Проверьте обновления ещё раз в leeeed.exe."}
            self._installing = True
            self._progress = 0

        stage = None
        try:
            base = f"https://github.com/{REPO}/releases/download/{release['tag']}/leeeed.exe"
            stage = Path(tempfile.mkdtemp(prefix=".leeeed-", dir=Path(sys.executable).parent))
            package = stage / "leeeed.exe"
            _download(base + ".sig", stage / "leeeed.exe.sig", 384, None)
            _download(base, package, release["size"], self._set_progress)
            self._storage.save_for_update()
            _start_helper(package, version)
        except Exception as error:
            log.exception("Update preparation failed")
            if stage:
                shutil.rmtree(stage, ignore_errors=True)
            with self._lock:
                self._installing = False
            if isinstance(error, UpdateError):
                return {"error": str(error)}
            if isinstance(error, PermissionError):
                return {"error": "Нет доступа к файлам. Перенесите leeeed.exe в папку с правом записи."}
            if isinstance(error, (URLError, TimeoutError)):
                return {"error": "Не удалось загрузить обновление с GitHub. Повторите позже."}
            return {"error": "Не удалось подготовить обновление. Подробности в leeeed.log."}

        self._quit()
        return {}
