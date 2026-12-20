"""Zero-Freeze Windows Screen Ambilight using DXGI Desktop Duplication + 50 FPS OKLab smoother."""
from __future__ import annotations

import colorsys
import ctypes
import logging
import re
import threading
import time
from typing import Callable, List, Optional, Tuple

import numpy as np

from .effects import _win_timer_begin, _win_timer_end, lerp_oklab_rgbf, rgb_to_hex, rgbf_to_rgb

log = logging.getLogger("leeeed.ambilight")

try:
    import dxcam
except Exception:
    dxcam = None  # type: ignore[assignment]

try:
    import mss
except Exception:
    mss = None  # type: ignore[assignment]


AMBILIGHT_PRESETS = {
    "cinema": {
        "name": "Кино",
        "mode": "vibrant",
        "smoothing": 0.72,
        "saturation_boost": 1.35,
        "fps": 12,
        "black_threshold": 0.05,
        "min_brightness": 0.03,
        "ignore_taskbar": True,
    },
    "gaming": {
        "name": "Игры (0ms)",
        "mode": "edges",
        "smoothing": 0.30,
        "saturation_boost": 1.45,
        "fps": 24,
        "black_threshold": 0.03,
        "min_brightness": 0.06,
        "ignore_taskbar": True,
    },
    "desktop": {
        "name": "Уют / Работа",
        "mode": "average",
        "smoothing": 0.80,
        "saturation_boost": 1.15,
        "fps": 10,
        "black_threshold": 0.04,
        "min_brightness": 0.08,
        "ignore_taskbar": True,
    },
}


# Lightweight Win32 GDI StretchBlt fallback (grabs tiny 64x36 DIB = 9 KB instead of 8.3 MB!)
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def _gdi_grab_tiny(left: int, top: int, width: int, height: int, tw: int = 64, th: int = 36) -> Optional[np.ndarray]:
    """Tiny 64x36 hardware-stretched GDI fallback (9 KB) used only if DXGI is unavailable."""
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc_src = user32.GetDC(0)
        hdc_dst = gdi32.CreateCompatibleDC(hdc_src)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_src, tw, th)
        old = gdi32.SelectObject(hdc_dst, hbmp)
        gdi32.SetStretchBltMode(hdc_dst, 3)  # COLORONCOLOR (fast, no heavy filter)
        gdi32.StretchBlt(hdc_dst, 0, 0, tw, th, hdc_src, left, top, width, height, 0x00CC0020)

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = tw
        bmi.biHeight = -th  # top-down
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB
        buf = (ctypes.c_ubyte * (tw * th * 4))()
        gdi32.GetDIBits(hdc_dst, hbmp, 0, th, buf, ctypes.byref(bmi), 0)

        gdi32.SelectObject(hdc_dst, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_dst)
        user32.ReleaseDC(0, hdc_src)
        return np.frombuffer(buf, dtype=np.uint8).reshape(th, tw, 4)
    except Exception:
        return None


def pick_pixel_under_cursor() -> Optional[Tuple[int, int, int]]:
    """Reads the RGB color directly under the Windows mouse cursor (used by Screen Eyedropper)."""
    try:
        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        pt = _POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        hdc = ctypes.windll.user32.GetDC(0)
        colorref = ctypes.windll.gdi32.GetPixel(hdc, pt.x, pt.y)
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if colorref == 0xFFFFFFFF:
            return None
        r = colorref & 0xFF
        g = (colorref >> 8) & 0xFF
        b = (colorref >> 16) & 0xFF
        return (r, g, b)
    except Exception:
        return None


class AmbilightEngine:
    """
    Decoupled 2-thread Ambilight:
    - Thread 1 (Capture): Zero-freeze DXGI Desktop Duplication (copy=False, new_frame_only=True)
      running at low CPU cost (10-24 FPS) with zero DWM stalls.
    - Thread 2 (Smoother): Glides LED strip at silky 50 FPS in OKLab toward the latest screen target!
    """

    def __init__(self, on_rgb_float: Callable[[float, float, float], None]):
        self._on_rgb_float = on_rgb_float
        self._running = False
        self._stop_evt = threading.Event()
        self._cap_thread: Optional[threading.Thread] = None
        self._out_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

        # Configurable parameters
        self.monitor_index: int = 1       # 1 = primary monitor (matches mss/DXGI 1-based UI index)
        self.mode: str = "vibrant"        # "vibrant" | "average" | "edges"
        self.zone: str = "full"           # "full" | "edges" | "top" | "bottom" | "center"
        self.smoothing: float = 0.68      # 0.0 (instant) .. 0.92 (ultra smooth)
        self.saturation_boost: float = 1.35
        self.min_brightness: float = 0.04
        self.black_threshold: float = 0.04
        self.ignore_taskbar: bool = True
        self.fps: float = 15.0            # Capture FPS (output always glides at 50 FPS!)

        self._target_rgbf: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._cur_rgbf: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._has_target: bool = False

        # Telemetry & live low-res preview (12x7 tiny color grid)
        self._backend_name: str = "DXGI GPU" if dxcam is not None else "GDI Mini"
        self._capture_ms: float = 0.0
        self._raw_hex: str = "#000000"
        self._smooth_hex: str = "#000000"
        self._preview_grid: List[str] = []

    @staticmethod
    def list_monitors() -> List[dict]:
        out: List[dict] = []
        # Prefer DXGI enumeration so monitor indices match dxcam outputs 1:1
        if dxcam is not None:
            try:
                info = dxcam.output_info()
                matches = re.findall(
                    r"Device\[(\d+)\]\s+Output\[(\d+)\]:\s+Res:\((\d+),\s*(\d+)\).*?Primary:(True|False)",
                    info,
                )
                if matches:
                    for idx, (_dev, _out_i, w, h, prim) in enumerate(matches, start=1):
                        tag = " · Основной" if prim == "True" else ""
                        out.append({
                            "index": idx,
                            "label": f"Монитор {idx} ({w}×{h}{tag})",
                            "width": int(w),
                            "height": int(h),
                        })
                    return out
            except Exception as exc:
                log.debug("dxcam output_info note: %s", exc)

        if mss is not None:
            try:
                with mss.mss() as sct:
                    for idx, m in enumerate(sct.monitors):
                        if idx == 0:
                            continue
                        out.append({
                            "index": idx,
                            "label": f"Монитор {idx} ({m['width']}×{m['height']})",
                            "width": m["width"],
                            "height": m["height"],
                        })
                    if out:
                        return out
            except Exception as exc:
                log.warning("Failed listing monitors: %s", exc)
        out.append({"index": 1, "label": "Основной монитор", "width": 1920, "height": 1080})
        return out

    def configure(self, **kwargs) -> None:
        with self._lock:
            if "preset" in kwargs and kwargs["preset"] in AMBILIGHT_PRESETS:
                p = AMBILIGHT_PRESETS[kwargs["preset"]]
                self.mode = p["mode"]
                self.smoothing = p["smoothing"]
                self.saturation_boost = p["saturation_boost"]
                self.fps = float(p["fps"])
                self.black_threshold = p["black_threshold"]
                self.min_brightness = p["min_brightness"]
                self.ignore_taskbar = p["ignore_taskbar"]
            if "monitor_index" in kwargs:
                self.monitor_index = max(1, int(kwargs["monitor_index"]))
            if "mode" in kwargs and kwargs["mode"] in ("vibrant", "average", "edges"):
                self.mode = str(kwargs["mode"])
            if "zone" in kwargs and kwargs["zone"] in ("full", "edges", "top", "bottom", "center"):
                self.zone = str(kwargs["zone"])
            if "smoothing" in kwargs:
                self.smoothing = max(0.0, min(0.95, float(kwargs["smoothing"])))
            if "saturation_boost" in kwargs:
                self.saturation_boost = max(0.5, min(2.5, float(kwargs["saturation_boost"])))
            if "min_brightness" in kwargs:
                self.min_brightness = max(0.0, min(0.4, float(kwargs["min_brightness"])))
            if "black_threshold" in kwargs:
                self.black_threshold = max(0.0, min(0.25, float(kwargs["black_threshold"])))
            if "ignore_taskbar" in kwargs:
                self.ignore_taskbar = bool(kwargs["ignore_taskbar"])
            if "fps" in kwargs:
                self.fps = max(6.0, min(30.0, float(kwargs["fps"])))

    def get_config(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "monitor_index": self.monitor_index,
                "mode": self.mode,
                "zone": self.zone,
                "smoothing": self.smoothing,
                "saturation_boost": self.saturation_boost,
                "min_brightness": self.min_brightness,
                "black_threshold": self.black_threshold,
                "ignore_taskbar": self.ignore_taskbar,
                "fps": int(self.fps),
                "backend": self._backend_name,
                "capture_ms": round(self._capture_ms, 1),
                "raw_hex": self._raw_hex,
                "smooth_hex": self._smooth_hex,
                "preview_grid": list(self._preview_grid),
                "presets": AMBILIGHT_PRESETS,
            }

    def get_telemetry(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "zone": self.zone,
                "backend": self._backend_name,
                "capture_ms": round(self._capture_ms, 1),
                "raw_hex": self._raw_hex,
                "smooth_hex": self._smooth_hex,
                "preview_grid": list(self._preview_grid),
            }

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._has_target = False
            self._stop_evt.clear()
            self._cap_thread = threading.Thread(target=self._capture_loop, name="LeeeedAmbiCapture", daemon=True)
            self._out_thread = threading.Thread(target=self._output_loop, name="LeeeedAmbiSmooth", daemon=True)
            self._cap_thread.start()
            self._out_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_evt.set()
        if self._cap_thread is not None and self._cap_thread.is_alive():
            self._cap_thread.join(timeout=1.5)
        if self._out_thread is not None and self._out_thread.is_alive():
            self._out_thread.join(timeout=1.0)
        self._cap_thread = None
        self._out_thread = None

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _analyze_bgra(
        self,
        bgra: np.ndarray,
        mode: str,
        zone: str,
        sat_boost: float,
        min_bright: float,
        black_thresh: float,
        ignore_taskbar: bool,
    ) -> Tuple[Tuple[float, float, float], List[str]]:
        h_full, w_full = bgra.shape[0], bgra.shape[1]
        y_end = int(h_full * 0.93) if ignore_taskbar and h_full > 40 else h_full

        # Ultra-fast strided numpy slicing (ZERO full-image copy!)
        step_y = max(1, y_end // 28)
        step_x = max(1, w_full // 48)
        small_bgr = bgra[:y_end:step_y, ::step_x, :3]
        rgb = small_bgr[:, :, ::-1].astype(np.float32)

        # Build compact 12x7 live preview grid for UI Ambilight mini-screen
        ph = max(1, rgb.shape[0] // 7)
        pw = max(1, rgb.shape[1] // 12)
        thumb = rgb[::ph, ::pw][:7, :12]
        grid_hex: List[str] = []
        for row in thumb:
            for px in row:
                grid_hex.append(rgb_to_hex(int(px[0]), int(px[1]), int(px[2])))

        h, w, _ = rgb.shape
        eff_zone = "edges" if (zone == "edges" or (zone == "full" and mode == "edges")) else zone
        if eff_zone == "edges":
            bh = max(2, h // 5)
            bw = max(2, w // 5)
            pixels = np.concatenate(
                [
                    rgb[:bh, :, :].reshape(-1, 3),
                    rgb[-bh:, :, :].reshape(-1, 3),
                    rgb[bh:-bh, :bw, :].reshape(-1, 3),
                    rgb[bh:-bh, -bw:, :].reshape(-1, 3),
                ],
                axis=0,
            )
        elif eff_zone == "top":
            pixels = rgb[: max(2, int(h * 0.32)), :, :].reshape(-1, 3)
        elif eff_zone == "bottom":
            pixels = rgb[max(0, int(h * 0.68)) :, :, :].reshape(-1, 3)
        elif eff_zone == "center":
            y0, y1 = int(h * 0.25), max(int(h * 0.25) + 2, int(h * 0.75))
            x0, x1 = int(w * 0.25), max(int(w * 0.25) + 2, int(w * 0.75))
            pixels = rgb[y0:y1, x0:x1, :].reshape(-1, 3)
        else:
            pixels = rgb.reshape(-1, 3)

        if mode == "average":
            mean = pixels.mean(axis=0)
            r, g, b = float(mean[0]), float(mean[1]), float(mean[2])
        else:
            cmax = pixels.max(axis=1)
            cmin = pixels.min(axis=1)
            sat = np.where(cmax > 1.0, (cmax - cmin) / (cmax + 1e-5), 0.0)
            val = cmax / 255.0
            weights = (sat ** 1.65 + 0.06) * (val ** 0.9 + 0.02)
            thresh_255 = max(8.0, black_thresh * 255.0)
            weights = np.where(cmax < thresh_255, weights * 0.03, weights)
            wsum = float(weights.sum())
            if wsum > 1e-5:
                weighted = (pixels * weights[:, None]).sum(axis=0) / wsum
                r, g, b = float(weighted[0]), float(weighted[1]), float(weighted[2])
            else:
                r, g, b = 0.0, 0.0, 0.0

        h_val, s_val, v_val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if v_val < black_thresh:
            v_val = min_bright
        else:
            s_val = min(1.0, s_val * sat_boost)
            v_val = max(min_bright, v_val)
        rr, gg, bb = colorsys.hsv_to_rgb(h_val, s_val, v_val)
        return (rr, gg, bb), grid_hex

    def _capture_loop(self) -> None:
        cam = None
        active_output_idx = -1
        gdi_bounds = (0, 0, 1920, 1080)

        try:
            while not self._stop_evt.is_set():
                with self._lock:
                    if not self._running:
                        break
                    mon_idx = self.monitor_index
                    mode = self.mode
                    zone = self.zone
                    sat_boost = self.saturation_boost
                    min_bright = self.min_brightness
                    black_thresh = self.black_threshold
                    ignore_tb = self.ignore_taskbar
                    fps = self.fps

                want_output = max(0, mon_idx - 1)
                t0 = time.perf_counter()
                frame: Optional[np.ndarray] = None

                # Zero-freeze DXGI Desktop Duplication path
                if dxcam is not None:
                    if cam is None or active_output_idx != want_output:
                        if cam is not None:
                            try:
                                cam.release()
                            except Exception:
                                pass
                            cam = None
                        try:
                            cam = dxcam.create(output_idx=want_output, output_color="BGRA")
                            active_output_idx = want_output
                            with self._lock:
                                self._backend_name = "DXGI GPU"
                        except Exception as exc:
                            log.warning("DXGI create output %d failed, trying primary/GDI: %s", want_output, exc)
                            try:
                                cam = dxcam.create(output_idx=0, output_color="BGRA")
                                active_output_idx = 0
                                with self._lock:
                                    self._backend_name = "DXGI GPU"
                            except Exception:
                                cam = None

                    if cam is not None:
                        try:
                            frame = cam.grab(copy=False, new_frame_only=True)
                        except Exception as exc:
                            log.debug("DXGI grab reset: %s", exc)
                            try:
                                cam.release()
                            except Exception:
                                pass
                            cam = None

                # Tiny 64x36 GDI fallback ONLY if DXGI isn't available
                if cam is None:
                    with self._lock:
                        self._backend_name = "GDI Mini"
                    if mss is not None:
                        try:
                            with mss.mss() as sct:
                                idx = mon_idx if mon_idx < len(sct.monitors) else 1
                                m = sct.monitors[idx]
                                gdi_bounds = (m["left"], m["top"], m["width"], m["height"])
                        except Exception:
                            pass
                    frame = _gdi_grab_tiny(*gdi_bounds, tw=64, th=36)

                cap_ms = (time.perf_counter() - t0) * 1000.0

                if frame is not None:
                    target_rgbf, grid = self._analyze_bgra(
                        frame, mode, zone, sat_boost, min_bright, black_thresh, ignore_tb
                    )
                    raw_hex = rgb_to_hex(*rgbf_to_rgb(target_rgbf))
                    with self._lock:
                        self._target_rgbf = target_rgbf
                        self._has_target = True
                        self._capture_ms = cap_ms
                        self._raw_hex = raw_hex
                        self._preview_grid = grid
                else:
                    # Screen unchanged -> 0% CPU work!
                    with self._lock:
                        self._capture_ms = cap_ms

                interval = 1.0 / max(6.0, fps)
                sleep_for = interval - (time.perf_counter() - t0)
                if sleep_for > 0:
                    self._stop_evt.wait(sleep_for)
        except Exception as exc:
            log.exception("Ambilight capture error: %s", exc)
            with self._lock:
                self._running = False
        finally:
            if cam is not None:
                try:
                    cam.release()
                except Exception:
                    pass

    def _output_loop(self) -> None:
        """Glides LED output at 50 FPS in OKLab regardless of low-impact 12-24 FPS screen capture."""
        timer_ok = _win_timer_begin()
        try:
            interval = 1.0 / 50.0
            next_tick = time.perf_counter()
            while not self._stop_evt.is_set():
                with self._lock:
                    if not self._running:
                        break
                    has_t = self._has_target
                    target = self._target_rgbf
                    smooth = self.smoothing

                if has_t:
                    # Convert smoothing (0..0.95) into frame-rate-independent exponential factor at 50Hz
                    # smooth=0.0 -> instant (tau=0.01s), smooth=0.7 -> silky (tau=0.28s), smooth=0.9 -> cinematic (tau=0.8s)
                    tau = 0.015 + (smooth ** 2.2) * 0.85
                    alpha = min(1.0, 1.0 - float(np.exp(-interval / tau)))
                    self._cur_rgbf = lerp_oklab_rgbf(self._cur_rgbf, target, alpha)
                    sm_hex = rgb_to_hex(*rgbf_to_rgb(self._cur_rgbf))
                    with self._lock:
                        self._smooth_hex = sm_hex
                    try:
                        self._on_rgb_float(*self._cur_rgbf)
                    except Exception:
                        pass

                next_tick += interval
                rem = next_tick - time.perf_counter()
                if rem < -0.06:
                    next_tick = time.perf_counter()
                elif rem > 0:
                    self._stop_evt.wait(rem)
        finally:
            if timer_ok:
                _win_timer_end()
