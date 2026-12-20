"""Studio-grade 50-60 FPS BLE manager with smart multi-retry connect, WinRT Radio reset,
passive infinite Watchdog, Keep-Alive pulse, adaptive FPS backpressure, and live event diagnostics.
"""
from __future__ import annotations

import asyncio
import collections
import ctypes
import datetime
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Deque, List, Optional, Tuple

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakDeviceNotFoundError

from . import protocol

log = logging.getLogger("leeeed.ble")

try:
    from winrt.windows.devices.radios import Radio, RadioAccessStatus, RadioKind, RadioState  # type: ignore

    _HAS_WINRT_RADIO = True
except Exception:
    _HAS_WINRT_RADIO = False

_KNOWN_BLE_COMPANIES = {
    0x004C: "Apple",
    0x0006: "Microsoft",
    0x0075: "Samsung",
    0x00E0: "Google",
    0x038F: "Xiaomi",
    0x027D: "Huawei",
    0x0002: "Intel",
    0x000F: "Broadcom",
    0x0059: "Nordic",
    0x0087: "Garmin",
    0x0157: "Amazfit",
    0x00D2: "Dialog",
    0x0131: "Cypress",
}

_STANDARD_NON_LED_SERVICES = (
    "00001800-",
    "00001801-",
    "0000180a-",
    "0000180f-",
    "00001812-",
    "0000fe59-",
    "0000fd6f-",
)


def _extract_winrt_adv_meta(dev: object, adv: object = None) -> dict:
    """Extracts Windows WinRT BLE address_type, connectability, adv_type, and manufacturer info."""
    meta: dict = {
        "address_type": None,
        "connectable": None,
        "adv_type": "",
        "mfg_ids": [],
        "mfg_label": "",
    }
    details = getattr(dev, "details", None)
    raw_adv = getattr(details, "adv", None) if details is not None else None
    raw_scan = getattr(details, "scan", None) if details is not None else None

    for ev in (raw_adv, raw_scan):
        if ev is None:
            continue
        at = getattr(ev, "bluetooth_address_type", None)
        if at is not None and meta["address_type"] is None:
            try:
                at_name = getattr(at, "name", "").upper()
                at_int = int(at)
                if at_name == "PUBLIC" or at_int == 0:
                    meta["address_type"] = "public"
                elif at_name == "RANDOM" or at_int == 1:
                    meta["address_type"] = "random"
            except Exception:
                pass

    primary = raw_adv if raw_adv is not None else raw_scan
    if primary is not None:
        adt = getattr(primary, "advertisement_type", None)
        if adt is not None:
            meta["adv_type"] = getattr(adt, "name", str(adt))

    # Only trust is_connectable / advertisement_type from the actual ADV packet (not SCAN_RESPONSE alone)
    if raw_adv is not None:
        is_conn = getattr(raw_adv, "is_connectable", None)
        if is_conn is not None:
            meta["connectable"] = bool(is_conn)
        else:
            adt = getattr(raw_adv, "advertisement_type", None)
            if adt is not None:
                try:
                    meta["connectable"] = int(adt) in (0, 1)
                except Exception:
                    pass

    mfg_data = getattr(adv, "manufacturer_data", None) if adv is not None else None
    if isinstance(mfg_data, dict) and mfg_data:
        ids = [int(k) for k in mfg_data.keys()]
        meta["mfg_ids"] = ids
        for cid in ids:
            if cid in _KNOWN_BLE_COMPANIES:
                meta["mfg_label"] = _KNOWN_BLE_COMPANIES[cid]
                break
    return meta


def _win_timer_begin() -> bool:
    try:
        return ctypes.windll.winmm.timeBeginPeriod(1) == 0
    except Exception:
        return False


def _win_timer_end() -> None:
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass


def _format_ble_error(exc: Exception) -> str:
    """Converts cryptic/empty Bleak & WinRT exceptions into clear Russian diagnostics."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "Таймаут GATT-подключения (слабый сигнал или завис стек Bluetooth)"
    if isinstance(exc, BleakDeviceNotFoundError):
        return "Лента не найдена в эфире (возможно занята телефоном или перезапускается)"
    raw = str(exc).strip()
    low = raw.lower()
    if "not turned on" in low or "not powered on" in low or ("radio" in low and "off" in low):
        return "Bluetooth выключен на компьютере"
    if "no bluetooth adapter" in low:
        return "Bluetooth-адаптер не найден на компьютере"
    if "central" in low and "not supported" in low:
        return "Bluetooth-адаптер не поддерживает режим BLE (нужен Bluetooth 4.0+)"
    if "unreachable" in low:
        return "Лента недоступна по радиоканалу (слабый сигнал или занята другим устройством)"
    if "access denied" in low:
        return "Windows заблокировала доступ к GATT-службе (попробуйте «Сбросить BT»)"
    if "write not permitted" in low:
        return "Контроллер отклонил режим записи (нужен write-without-response)"
    if not raw:
        return f"Сбой Bluetooth ({type(exc).__name__})"
    return raw


@dataclass
class DiscoveredDevice:
    address: str
    name: str
    rssi: int
    supported: bool
    encrypted: bool
    service_uuids: List[str] = field(default_factory=list)
    protocol: str = "ble"
    address_type: str = ""
    connectable: Optional[bool] = None
    adv_type: str = ""
    mfg_label: str = ""

    def to_dict(self) -> dict:
        return {
            "address": self.address,
            "name": self.name or "Unknown BLE",
            "rssi": self.rssi,
            "supported": self.supported,
            "encrypted": self.encrypted,
            "service_uuids": self.service_uuids,
            "protocol": self.protocol,
            "address_type": self.address_type,
            "connectable": self.connectable,
            "adv_type": self.adv_type,
            "mfg_label": self.mfg_label,
        }


class BleManager:
    """Runs Bleak on a dedicated asyncio thread with resilient connection recovery and 50 FPS streaming."""

    KEEPALIVE_IDLE_S = 18.0

    def __init__(
        self,
        on_status: Optional[Callable[[dict], None]] = None,
        on_connected: Optional[Callable[[], None]] = None,
    ):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="LeeeedBLE", daemon=True)
        self._thread.start()

        self._on_status = on_status
        self._on_connected = on_connected
        self._client: Optional[BleakClient] = None
        self._write_char_uuid: Optional[str] = None
        self._write_without_response: bool = True
        self._encrypted: bool = False
        self._intro_device: bool = False
        self._protocol: str = "elk"
        self._last_device_uuids: List[str] = []
        self._last_connect_non_connectable: bool = False

        self.connected: bool = False
        self.connecting: bool = False
        self.watchdog_active: bool = False
        self.resetting_bt: bool = False
        self.state_text: str = "Не подключено"
        self.device_address: Optional[str] = None
        self.device_name: str = ""
        self.device_rssi: Optional[int] = None
        self.last_error: str = ""
        self.auto_reconnect: bool = True
        self.auto_bt_reset: bool = False
        self._manual_disconnect: bool = False
        self._user_scanning: bool = False

        # Coalesced color stream + priority command queue + deduplication
        self._pending_color: Optional[bytes] = None
        self._pending_force: bool = False
        self._last_sent_color: Optional[bytes] = None
        self._color_event: Optional[asyncio.Event] = None
        self._cmd_queue: Optional[asyncio.Queue] = None
        self._connect_lock: Optional[asyncio.Lock] = None
        self._writer_task: Optional[asyncio.Task] = None
        self._watchdog_task: Optional[asyncio.Task] = None

        # Adaptive FPS pacing
        self._target_fps: int = 50
        self._effective_fps: int = 50
        self._min_interval: float = 1.0 / 50.0
        self._last_write_ts: float = 0.0
        self._last_throttle_ts: float = 0.0
        self._packets_sent: int = 0
        self._packets_skipped: int = 0
        self._keepalive_sent: int = 0
        self._reconnect_count: int = 0
        self._consecutive_write_errors: int = 0
        self._consecutive_gatt_timeouts: int = 0
        self._last_hex: str = ""

        # Live BLE performance telemetry & event ring buffer
        self._recent_writes: Deque[float] = collections.deque(maxlen=60)
        self._recent_durs_ms: Deque[float] = collections.deque(maxlen=25)
        self._events: Deque[dict] = collections.deque(maxlen=80)
        self._event_seq: int = 0
        self._timer_active: bool = False

        fut = asyncio.run_coroutine_threadsafe(self._init_async(), self._loop)
        fut.result(timeout=5.0)
        self._log_event("info", "BLE-модуль готов (WinRT Radio API: %s)" % ("да" if _HAS_WINRT_RADIO else "нет"))

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _init_async(self) -> None:
        self._color_event = asyncio.Event()
        self._cmd_queue = asyncio.Queue(maxsize=64)
        self._connect_lock = asyncio.Lock()
        self._writer_task = asyncio.create_task(self._writer_loop())

    def _log_event(self, level: str, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._events.append({"ts": ts, "level": level, "msg": msg})
        self._event_seq += 1
        if level == "error":
            log.error(msg)
        elif level == "warn":
            log.warning(msg)
        else:
            log.info(msg)

    def get_events(self, limit: int = 60) -> List[dict]:
        items = list(self._events)
        return items[-max(1, int(limit)) :]

    def clear_events(self) -> None:
        self._events.clear()
        self._event_seq += 1

    def set_target_fps(self, fps: int) -> int:
        clamped = max(20, min(60, int(fps)))
        self._target_fps = clamped
        self._effective_fps = clamped
        self._min_interval = 1.0 / float(clamped)
        return clamped

    def _apply_effective_fps(self, fps: int, reason: Optional[str] = None) -> None:
        clamped = max(20, min(self._target_fps, int(fps)))
        if clamped != self._effective_fps:
            self._effective_fps = clamped
            self._min_interval = 1.0 / float(clamped)
            if reason:
                self._log_event("warn" if clamped < self._target_fps else "info", f"Адаптивный поток BLE: {clamped} FPS ({reason})")

    def _emit_status(self) -> None:
        if self._on_status:
            try:
                self._on_status(self.get_status())
            except Exception:
                pass

    def _compute_live_fps(self) -> float:
        now = time.perf_counter()
        cutoff = now - 1.0
        count = 0
        for ts in list(self._recent_writes):
            if ts >= cutoff:
                count += 1
        return float(count)

    def _compute_avg_write_ms(self) -> float:
        durs = list(self._recent_durs_ms)
        if not durs:
            return 0.0
        return round(sum(durs) / len(durs), 1)

    def get_status(self) -> dict:
        return {
            "connected": self.connected,
            "connecting": self.connecting,
            "watchdog_active": self.watchdog_active,
            "resetting_bt": self.resetting_bt,
            "state_text": self.state_text,
            "address": self.device_address,
            "name": self.device_name,
            "rssi": self.device_rssi,
            "encrypted": self._encrypted,
            "protocol": self._protocol,
            "write_char": self._write_char_uuid,
            "no_response": self._write_without_response,
            "last_error": self.last_error,
            "packets_sent": self._packets_sent,
            "packets_skipped": self._packets_skipped,
            "keepalive_sent": self._keepalive_sent,
            "reconnect_count": self._reconnect_count,
            "last_hex": self._last_hex,
            "auto_reconnect": self.auto_reconnect,
            "auto_bt_reset": self.auto_bt_reset,
            "can_reset_bt": _HAS_WINRT_RADIO,
            "gatt_stuck_hint": self._consecutive_gatt_timeouts >= 1,
            "target_fps": self._target_fps,
            "effective_fps": self._effective_fps,
            "live_fps": self._compute_live_fps(),
            "write_ms": self._compute_avg_write_ms(),
            "event_seq": self._event_seq,
        }

    @property
    def protocol_name(self) -> str:
        return self._protocol

    # ==================== SCANNING ====================

    def scan(self, timeout: float = 5.0, show_all: bool = False) -> List[dict]:
        fut = asyncio.run_coroutine_threadsafe(self._scan_async(timeout, show_all), self._loop)
        return fut.result(timeout=timeout + 10.0)

    async def _scan_async(self, timeout: float, show_all: bool) -> List[dict]:
        self._user_scanning = True
        self._log_event("info", f"Сканирование BLE ({timeout:.0f}с, все={show_all})...")
        try:
            devices_map = await BleakScanner.discover(timeout=timeout, return_adv=True)
            found: List[DiscoveredDevice] = []
            for _addr, (dev, adv) in devices_map.items():
                name = (dev.name or adv.local_name or "").strip()
                uuids = [str(u).lower() for u in (adv.service_uuids or [])]
                supported = protocol.is_supported_device(name, uuids)
                if not show_all and not supported:
                    continue
                meta = _extract_winrt_adv_meta(dev, adv)
                proto_hint = protocol.detect_protocol_hint(name, uuids)
                display_name = name
                if not display_name:
                    if meta["mfg_label"]:
                        display_name = f"{meta['mfg_label']} BLE ({dev.address[-5:]})"
                    else:
                        display_name = f"BLE {dev.address[-5:]}"
                found.append(
                    DiscoveredDevice(
                        address=dev.address,
                        name=display_name,
                        rssi=adv.rssi if adv.rssi is not None else -100,
                        supported=supported,
                        encrypted=protocol.is_encrypted_device(name),
                        service_uuids=uuids,
                        protocol=proto_hint,
                        address_type=meta["address_type"] or "",
                        connectable=meta["connectable"],
                        adv_type=meta["adv_type"],
                        mfg_label=meta["mfg_label"],
                    )
                )
            found.sort(key=lambda d: (not d.supported, d.connectable is False, -d.rssi))
            self._log_event("info", f"Найдено устройств: {len(found)} (всего в эфире: {len(devices_map)})")
            for d in found[:12]:
                short_uuids = ",".join(u[4:8] if u.startswith("0000") else u[:8] for u in d.service_uuids[:4])
                conn_s = "да" if d.connectable is True else ("маяк" if d.connectable is False else "?")
                extra = f" uuid=[{short_uuids}]" if short_uuids else ""
                mfg_s = f" mfg={d.mfg_label}" if d.mfg_label else ""
                log.info(
                    "  • [%s] %s (%s) RSSI=%d dBm type=%s conn=%s adv=%s%s%s",
                    "LED" if d.supported else "BLE",
                    d.name,
                    d.address,
                    d.rssi,
                    d.address_type or "?",
                    conn_s,
                    d.adv_type or "?",
                    extra,
                    mfg_s,
                )
            return [d.to_dict() for d in found]
        except Exception as exc:
            err = _format_ble_error(exc)
            self.last_error = err
            self._log_event("error", f"Ошибка сканирования: {err}")
            return []
        finally:
            self._user_scanning = False

    async def _find_device_fast(
        self, address: str, timeout: float = 4.0
    ) -> Tuple[Optional[object], Optional[int], str, float, dict]:
        """Early-exit targeted scanner: captures BLEDevice + WinRT address_type & connectability."""
        target_upper = address.upper()
        found_dev = None
        found_rssi: Optional[int] = None
        found_name: str = ""
        found_meta: dict = {"address_type": None, "connectable": None, "adv_type": "", "mfg_ids": [], "mfg_label": "", "uuids": []}
        ev_first = asyncio.Event()
        ev_complete = asyncio.Event()
        t0 = time.perf_counter()

        def on_detect(dev, adv) -> None:
            nonlocal found_dev, found_rssi, found_name, found_meta
            if dev.address.upper() != target_upper:
                return
            found_dev = dev
            if adv.rssi is not None:
                found_rssi = int(adv.rssi)
            nm = (dev.name or adv.local_name or "").strip()
            if nm:
                found_name = nm
            meta = _extract_winrt_adv_meta(dev, adv)
            uuids = [str(u).lower() for u in (adv.service_uuids or [])]
            if uuids:
                meta["uuids"] = uuids
            elif found_meta.get("uuids"):
                meta["uuids"] = found_meta["uuids"]
            if meta["address_type"] is None and found_meta.get("address_type"):
                meta["address_type"] = found_meta["address_type"]
            if meta["connectable"] is None and found_meta.get("connectable") is not None:
                meta["connectable"] = found_meta["connectable"]
            if not meta["mfg_label"] and found_meta.get("mfg_label"):
                meta["mfg_label"] = found_meta["mfg_label"]
            found_meta = meta
            ev_first.set()
            if found_meta["address_type"] is not None and found_meta["connectable"] is not None:
                ev_complete.set()

        scanner = BleakScanner(detection_callback=on_detect)
        try:
            await scanner.start()
            try:
                await asyncio.wait_for(ev_first.wait(), timeout=timeout)
                if not ev_complete.is_set():
                    # Give up to 180ms to also receive the primary ADV packet if SCAN_RSP arrived first
                    try:
                        await asyncio.wait_for(ev_complete.wait(), timeout=0.18)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.TimeoutError:
                pass
        finally:
            try:
                await scanner.stop()
            except Exception:
                pass
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return found_dev, found_rssi, found_name, elapsed_ms, found_meta

    # ==================== BLUETOOTH RADIO SOFT RESET ====================

    def reset_bluetooth_radio(self, reconnect_after: bool = True) -> dict:
        fut = asyncio.run_coroutine_threadsafe(self._reset_bt_async(reconnect_after), self._loop)
        try:
            return fut.result(timeout=55.0)
        except Exception as exc:
            err = _format_ble_error(exc)
            self.last_error = err
            return {"ok": False, "error": err, "status": self.get_status()}

    async def _reset_bt_async(self, reconnect_after: bool = True) -> dict:
        if not _HAS_WINRT_RADIO:
            msg = "WinRT Radio API недоступен в этой системе"
            self.last_error = msg
            self._log_event("warn", msg)
            return {"ok": False, "error": msg, "status": self.get_status()}

        self._cancel_watchdog()
        assert self._connect_lock is not None
        async with self._connect_lock:
            ok, msg = await self._do_radio_cycle_locked()
            if ok and reconnect_after and self.device_address and not self._manual_disconnect:
                res = await self._connect_locked(self.device_address, self.device_name, timeout=18.0, allow_auto_reset=False)
                return {"ok": True, "message": msg, "status": res}
            return {"ok": ok, "message": msg, "status": self.get_status()}

    async def _do_radio_cycle_locked(self) -> Tuple[bool, str]:
        if not _HAS_WINRT_RADIO:
            return False, "WinRT Radio API недоступен"
        self.resetting_bt = True
        self.state_text = "Сброс Bluetooth-адаптера..."
        self._emit_status()
        await self._disconnect_internal(emit=False)
        try:
            access = await Radio.request_access_async()
            if access != RadioAccessStatus.ALLOWED:
                msg = f"Windows не разрешила управление радиомодулем ({access})"
                self._log_event("warn", msg)
                return False, msg
            radios = await Radio.get_radios_async()
            bt_radios = [r for r in radios if r.kind == RadioKind.BLUETOOTH]
            if not bt_radios:
                msg = "Bluetooth-адаптер не найден"
                self._log_event("error", msg)
                return False, msg

            self._log_event("warn", "Мягкий сброс Bluetooth-стека Windows (ВЫКЛ → ВКЛ)...")
            for r in bt_radios:
                await r.set_state_async(RadioState.OFF)
            await asyncio.sleep(1.8)
            for r in bt_radios:
                await r.set_state_async(RadioState.ON)
            await asyncio.sleep(2.4)
            self._consecutive_gatt_timeouts = 0
            self.last_error = ""
            self._log_event("info", "Bluetooth-адаптер перезапущен и готов")
            return True, "Bluetooth-адаптер перезапущен"
        except Exception as exc:
            err = _format_ble_error(exc)
            self.last_error = err
            self._log_event("error", f"Не удалось перезапустить Bluetooth: {err}")
            return False, err
        finally:
            self.resetting_bt = False
            if not self.connected:
                self.state_text = "Не подключено"
            self._emit_status()

    # ==================== SMART MULTI-ATTEMPT CONNECT ====================

    def connect(self, address: str, name: str = "", timeout: float = 20.0) -> dict:
        fut = asyncio.run_coroutine_threadsafe(self._connect_public_async(address, name, timeout), self._loop)
        try:
            return fut.result(timeout=max(55.0, timeout + 35.0))
        except Exception as exc:
            self.connecting = False
            self.last_error = _format_ble_error(exc)
            self._log_event("error", f"Превышено общее время подключения: {self.last_error}")
            self._emit_status()
            return self.get_status()

    def start_background_watchdog(self, address: str, name: str = "") -> None:
        """Starts non-blocking auto-connect + infinite passive watchdog on boot."""
        self._loop.call_soon_threadsafe(self._schedule_boot_watchdog, address.upper(), name)

    def _schedule_boot_watchdog(self, address: str, name: str) -> None:
        if self._manual_disconnect or self.connected or self.connecting:
            return
        self.device_address = address
        if name:
            self.device_name = name
        self._ensure_watchdog_running(initial_immediate=True)

    async def _connect_public_async(self, address: str, name: str, timeout: float) -> dict:
        self._manual_disconnect = False
        self._cancel_watchdog()
        assert self._connect_lock is not None
        async with self._connect_lock:
            res = await self._connect_locked(address, name, timeout=timeout, allow_auto_reset=self.auto_bt_reset)
        if (
            not res.get("connected")
            and self.auto_reconnect
            and not self._manual_disconnect
            and not self._last_connect_non_connectable
            and self.device_address
        ):
            self._ensure_watchdog_running(initial_immediate=False)
        return res

    def _is_likely_elk(self, name: str, uuids: Optional[List[str]] = None) -> bool:
        if uuids and any("fff0" in u.lower() for u in uuids):
            return True
        up = (name or "").strip().upper()
        if not up or up.startswith("BLE "):
            return False
        return any(p in up for p in ("ELK-", "ELK~", "BLEDOM", "MELK", "LOTUS", "DUOCO", "STRIPX", "XSL-"))

    def _dump_gatt_services(self, client: BleakClient) -> None:
        try:
            lines = []
            for svc in client.services:
                chars = [f"{ch.uuid}({','.join(ch.properties)})" for ch in svc.characteristics]
                lines.append(f"  svc {svc.uuid}: " + "; ".join(chars))
            if lines:
                log.info("GATT-таблица устройства %s:\n%s", self.device_address, "\n".join(lines))
        except Exception:
            pass

    def _pick_write_char(self, client: BleakClient, dev_name: str = "") -> Tuple[Optional[object], str]:
        """Selects the best LED write characteristic and detects its wire protocol."""
        up_name = (dev_name or "").upper()
        # 1. Exact ELK-BLEDOM / LotusLantern fff3
        for svc in client.services:
            for ch in svc.characteristics:
                if ch.uuid.lower() == protocol.WRITE_CHAR_UUID:
                    return ch, "elk"
        # 2. Exact Govee write characteristic
        for svc in client.services:
            for ch in svc.characteristics:
                if ch.uuid.lower() == protocol.GOVEE_WRITE_CHAR_UUID:
                    return ch, "govee"
        # 3. Exact Triones / HappyLighting / MagicHome BLE (ffd9 / ffe9)
        for svc in client.services:
            for ch in svc.characteristics:
                cu = ch.uuid.lower()
                if "ffd9" in cu or "ffe9" in cu:
                    return ch, "triones"
        # 4. Exact BJ_LED / MohuanLED (ee02)
        for svc in client.services:
            for ch in svc.characteristics:
                if "ee02" in ch.uuid.lower():
                    return ch, "bjled"
        # 5. Known LED service UUIDs with any writable characteristic
        for svc in client.services:
            su = svc.uuid.lower()
            if any(tag in su for tag in ("fff0", "ffd5", "ffe5", "ffe0", "ffb0", "ae30", "ee01", "ffff")):
                for ch in svc.characteristics:
                    props = set(ch.properties)
                    if "write-without-response" in props or "write" in props:
                        if "ffd5" in su or "ffe5" in su or any(k in up_name for k in ("TRIONES", "HAPPY", "QHM-", "LEDBLUE")):
                            return ch, "triones"
                        if "ee01" in su or "BJ_LED" in up_name or "BJ-LED" in up_name:
                            return ch, "bjled"
                        return ch, "elk"
        # 6. Generic fallback: first writable char in any non-standard BLE service
        for svc in client.services:
            su = svc.uuid.lower()
            if any(su.startswith(std) for std in _STANDARD_NON_LED_SERVICES):
                continue
            for ch in svc.characteristics:
                props = set(ch.properties)
                if "write-without-response" in props or "write" in props:
                    self._dump_gatt_services(client)
                    return ch, protocol.detect_protocol_hint(dev_name, [su])
        self._dump_gatt_services(client)
        return None, "elk"

    async def _connect_locked(
        self,
        address: str,
        name: str,
        timeout: float = 20.0,
        allow_auto_reset: bool = False,
        max_attempts: int = 3,
        is_watchdog: bool = False,
    ) -> dict:
        await self._disconnect_internal(emit=False)

        self.connecting = True
        self.last_error = ""
        self._last_connect_non_connectable = False
        self.device_address = address.upper()
        if name:
            self.device_name = name.strip()
        self.state_text = "Поиск ленты..."
        self._emit_status()

        # Attempt plan: (label_prefix, scan_timeout, connect_timeout, allow_fff0_shortcut, use_cached_services)
        plans = [
            ("быстрый GATT", 4.0, 6.5, True, None),
            ("свежий uncached GATT", 13.5, 7.5, True, False),
            ("полный GATT-обзор", 5.0, 8.5, False, None),
        ][: max(1, max_attempts)]

        last_exc: Optional[Exception] = None
        saw_in_air_any = False
        had_gatt_timeout_this_call = False
        confirmed_non_connectable = False
        last_adv_meta: dict = {}

        try:
            for idx, (label_base, scan_t, conn_t, allow_fff0, cached_opt) in enumerate(plans, start=1):
                if self._manual_disconnect or (is_watchdog and self._user_scanning):
                    break
                # If two GATT hangs already happened when the strip WAS visible, don't waste a 3rd hang!
                if idx >= 3 and self._consecutive_gatt_timeouts >= 2 and saw_in_air_any:
                    break

                eff_scan_t = scan_t if (idx != 2 or had_gatt_timeout_this_call) else 5.0
                self.state_text = f"Попытка {idx}/{len(plans)} · поиск..."
                self._emit_status()

                ble_dev, rssi, found_name, scan_ms, adv_meta = await self._find_device_fast(
                    self.device_address, timeout=eff_scan_t
                )
                last_adv_meta = adv_meta
                if rssi is not None:
                    self.device_rssi = rssi
                if found_name and (not self.device_name or self.device_name.startswith("BLE ")):
                    self.device_name = found_name

                if ble_dev is None:
                    self._log_event(
                        "warn",
                        f"Попытка {idx}/{len(plans)}: лента не ответила в эфире за {eff_scan_t:.1f}с",
                    )
                    last_exc = BleakDeviceNotFoundError(self.device_address, "Not advertising")
                    if idx == 1 and not saw_in_air_any:
                        # Strip wasn't advertising at all (phone holds slot or powered off) — no point hanging 20s
                        break
                    continue

                saw_in_air_any = True
                adv_uuids = adv_meta.get("uuids") or []
                if adv_uuids:
                    self._last_device_uuids = list(adv_uuids)
                if adv_meta.get("connectable") is False:
                    confirmed_non_connectable = True
                elif adv_meta.get("connectable") is True:
                    confirmed_non_connectable = False

                use_fff0 = allow_fff0 and self._is_likely_elk(self.device_name, adv_uuids or self._last_device_uuids)
                label = f"{label_base} fff0" if use_fff0 else f"{label_base} (все сервисы)"
                det_type = adv_meta.get("address_type")
                conn_tag = "да" if adv_meta.get("connectable") is True else ("маяк!" if adv_meta.get("connectable") is False else "?")
                self._log_event(
                    "info",
                    f"Попытка {idx}/{len(plans)}: найдена за {scan_ms:.0f} мс "
                    f"(RSSI {rssi} dBm, addr={det_type or '?'}, conn={conn_tag}) → {label}",
                )

                # Short settle gap: 220ms on attempt 1 (RTL8761B safe), 40ms on retry after fast NotFound
                settle_s = 0.04 if (idx >= 2 and isinstance(last_exc, BleakDeviceNotFoundError)) else 0.22
                await asyncio.sleep(settle_s)

                if self._manual_disconnect or (is_watchdog and self._user_scanning):
                    break

                self.state_text = f"Попытка {idx}/{len(plans)} · GATT..."
                self._emit_status()

                # Build smart WinRT address_type candidate order to resolve Windows FromBluetoothAddressAsync -> None!
                if det_type == "random":
                    addr_candidates: List[Optional[str]] = ["random", None, "public"]
                elif det_type == "public":
                    addr_candidates = ["public", None, "random"]
                else:
                    addr_candidates = [None, "public", "random"]

                connected_ok = False
                for at_idx, addr_type in enumerate(addr_candidates):
                    if self._manual_disconnect or (is_watchdog and self._user_scanning):
                        break

                    kwargs: dict = {
                        "timeout": conn_t,
                        "disconnected_callback": self._on_disconnected,
                    }
                    if use_fff0:
                        kwargs["services"] = [protocol.SERVICE_UUID]
                    winrt_opts: dict = {}
                    if cached_opt is not None:
                        winrt_opts["use_cached_services"] = cached_opt
                    if addr_type is not None:
                        winrt_opts["address_type"] = addr_type
                    if winrt_opts:
                        kwargs["winrt"] = winrt_opts

                    # On final attempt's last address_type fallback, try string MAC so Bleak resolves fresh WinRT args
                    target_arg: object = (
                        self.device_address
                        if (idx == len(plans) and at_idx == len(addr_candidates) - 1)
                        else ble_dev
                    )

                    t_conn = time.perf_counter()
                    client = BleakClient(target_arg, **kwargs)
                    try:
                        await client.connect()
                        conn_ms = (time.perf_counter() - t_conn) * 1000.0
                        chosen_char, detected_proto = self._pick_write_char(client, self.device_name)
                        if chosen_char is None:
                            await client.disconnect()
                            if use_fff0:
                                self._log_event("warn", "Сервис fff0 не содержит fff3 — переключаюсь на полный поиск...")
                                break
                            raise RuntimeError(
                                "На устройстве не найдена характеристика управления LED (возможно, выбрано не то BLE-устройство)."
                            )

                        self._client = client
                        self._write_char_uuid = chosen_char.uuid
                        self._protocol = detected_proto
                        props = set(chosen_char.properties)
                        self._write_without_response = "write-without-response" in props
                        self._encrypted = (detected_proto == "elk") and protocol.is_encrypted_device(self.device_name)
                        self._intro_device = "INTRO" in self.device_name.upper()
                        self._last_sent_color = None
                        self._consecutive_write_errors = 0
                        self._consecutive_gatt_timeouts = 0
                        self._last_write_ts = time.perf_counter()
                        self._effective_fps = self._target_fps
                        self._min_interval = 1.0 / float(self._effective_fps)
                        if self.device_rssi is not None and self.device_rssi <= -84 and self._target_fps > 35:
                            self._apply_effective_fps(35, f"слабый старт RSSI {self.device_rssi} dBm")

                        self.connected = True
                        self.connecting = False
                        self.watchdog_active = False
                        self.last_error = ""
                        self.state_text = "Подключено"
                        self._log_event(
                            "info",
                            f"Подключено к {self.device_name or 'BLE LED'} за {conn_ms:.0f} мс "
                            f"(proto={detected_proto}, addr={addr_type or 'auto'}, RSSI={self.device_rssi} dBm, "
                            f"char={chosen_char.uuid[-12:]}, no_resp={self._write_without_response})",
                        )
                        self._emit_status()
                        if self._on_connected:
                            try:
                                threading.Thread(target=self._on_connected, name="LeeeedOnConn", daemon=True).start()
                            except Exception:
                                pass
                        connected_ok = True
                        return self.get_status()

                    except Exception as exc:
                        last_exc = exc
                        conn_ms = (time.perf_counter() - t_conn) * 1000.0
                        try:
                            if client.is_connected:
                                await client.disconnect()
                        except Exception:
                            pass

                        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                            self._consecutive_gatt_timeouts += 1
                            had_gatt_timeout_this_call = True

                        # Fast BleakDeviceNotFoundError (<1.2s) means WinRT FromBluetoothAddressAsync returned None:
                        # immediately try the next address_type (public/random/auto) before giving up this attempt!
                        if isinstance(exc, BleakDeviceNotFoundError) and conn_ms < 1200.0 and at_idx < len(addr_candidates) - 1:
                            log.info(
                                "Попытка %d/%d (addr_type=%s) → None за %.0f мс, пробую addr_type=%s",
                                idx,
                                len(plans),
                                addr_type or "auto",
                                conn_ms,
                                addr_candidates[at_idx + 1] or "auto",
                            )
                            continue

                        err_txt = _format_ble_error(exc)
                        self._log_event(
                            "warn",
                            f"Попытка {idx}/{len(plans)} не удалась ({conn_ms:.0f} мс, addr={addr_type or 'auto'}): {err_txt}",
                        )
                        break

                if connected_ok:
                    return self.get_status()

                # If Windows confirmed this device is a NON-CONNECTABLE beacon and all address_types returned None, stop hammering!
                if confirmed_non_connectable and isinstance(last_exc, BleakDeviceNotFoundError):
                    self._last_connect_non_connectable = True
                    mfg = f", {last_adv_meta.get('mfg_label')}" if last_adv_meta.get("mfg_label") else ""
                    adv_t = last_adv_meta.get("adv_type") or "NON_CONNECTABLE"
                    self._log_event(
                        "warn",
                        f"Устройство {self.device_address} вещает как неподключаемый маяк ({adv_t}{mfg}) — повторные попытки остановлены",
                    )
                    break

                if idx < len(plans) and not self._manual_disconnect and not (is_watchdog and self._user_scanning):
                    await asyncio.sleep(0.8)

            # Optional automatic Bluetooth Radio Soft-Reset when Windows/RTL8761B GATT stack wedged
            if (
                allow_auto_reset
                and _HAS_WINRT_RADIO
                and saw_in_air_any
                and not confirmed_non_connectable
                and self._consecutive_gatt_timeouts >= 2
                and not self._manual_disconnect
            ):
                self._log_event("warn", "GATT завис дважды при видимой ленте — авто-сброс Bluetooth-адаптера...")
                ok_reset, _ = await self._do_radio_cycle_locked()
                if ok_reset and not self._manual_disconnect:
                    return await self._connect_locked(
                        self.device_address,
                        self.device_name,
                        timeout=timeout,
                        allow_auto_reset=False,
                        max_attempts=2,
                    )

            self.connected = False
            self.connecting = False
            if confirmed_non_connectable and isinstance(last_exc, BleakDeviceNotFoundError):
                mfg = f" ({last_adv_meta.get('mfg_label')})" if last_adv_meta.get("mfg_label") else ""
                self.last_error = (
                    f"Устройство {self.device_address}{mfg} вещает как неподключаемый BLE-маяк — это не LED-лента "
                    f"(либо сама лента сейчас занята телефоном / выключена). Проверьте питание ленты и отключите её от приложения на телефоне."
                )
            elif had_gatt_timeout_this_call:
                self.last_error = (
                    "Таймаут GATT-подключения: лента видна, но стек Bluetooth не получил GATT-ответ. "
                    "Нажмите «Сбросить BT» или перевключите питание ленты на 5 сек."
                )
            elif last_exc is not None:
                self.last_error = _format_ble_error(last_exc)
            elif not saw_in_air_any:
                self.last_error = "Лента не отвечает в эфире (проверьте питание или отключите телефон от BLE)"
            else:
                self.last_error = "Не удалось подключиться к ленте"

            self.state_text = "Нет подключения"
            self._emit_status()
            return self.get_status()

        except Exception as exc:
            self.connected = False
            self.connecting = False
            self.last_error = _format_ble_error(exc)
            self.state_text = "Нет подключения"
            self._log_event("error", f"Сбой подключения: {self.last_error}")
            self._emit_status()
            return self.get_status()

    # ==================== ENDLESS PASSIVE WATCHDOG ====================

    def _cancel_watchdog(self) -> None:
        self.watchdog_active = False
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()

    def _ensure_watchdog_running(self, initial_immediate: bool = False) -> None:
        if not self.auto_reconnect or self._manual_disconnect or not self.device_address:
            return
        if self._watchdog_task and not self._watchdog_task.done():
            return
        self._watchdog_task = self._loop.create_task(self._watchdog_loop(initial_immediate))

    def _on_disconnected(self, client: BleakClient) -> None:
        if client is not self._client:
            return
        was_connected = self.connected
        self.connected = False
        self._client = None
        self._last_sent_color = None
        self._consecutive_write_errors = 0
        self.state_text = "Связь потеряна"
        if was_connected and not self._manual_disconnect:
            self._log_event("warn", f"Соединение с {self.device_name or self.device_address} разорвано")
        self._emit_status()
        if was_connected and self.auto_reconnect and not self._manual_disconnect and self.device_address:
            self._ensure_watchdog_running(initial_immediate=False)

    async def _watchdog_loop(self, initial_immediate: bool = False) -> None:
        """Lightweight infinite background recovery: fast retry first, then passive adv-listen standby."""
        addr = self.device_address
        name = self.device_name
        if not addr:
            return

        self.watchdog_active = True
        self._log_event("info", f"Watchdog запущен для {addr}")
        try:
            if initial_immediate:
                await asyncio.sleep(0.5)
                if self._manual_disconnect or self.connected:
                    return
                assert self._connect_lock is not None
                async with self._connect_lock:
                    res = await self._connect_locked(
                        addr,
                        name,
                        timeout=16.0,
                        allow_auto_reset=self.auto_bt_reset,
                        max_attempts=2,
                        is_watchdog=True,
                    )
                if res.get("connected") or self._last_connect_non_connectable:
                    return

            # Phase 1: 2 quick active attempts after drop
            for quick_delay in (2.5, 5.0):
                if self._manual_disconnect or self.connected or not self.auto_reconnect:
                    return
                self.state_text = "Переподключение..."
                self._emit_status()
                await asyncio.sleep(quick_delay)
                if self._manual_disconnect or self.connected or self._user_scanning:
                    continue
                assert self._connect_lock is not None
                async with self._connect_lock:
                    res = await self._connect_locked(
                        addr,
                        name,
                        timeout=14.0,
                        allow_auto_reset=False,
                        max_attempts=2,
                        is_watchdog=True,
                    )
                if res.get("connected"):
                    self._reconnect_count += 1
                    return
                if self._last_connect_non_connectable:
                    return

            # Phase 2: Endless passive standby — listens softly for target advertisement without hammering GATT
            standby_pause = 6.0
            last_bt_err_msg = ""
            while not self._manual_disconnect and not self.connected and self.auto_reconnect:
                self.state_text = "Ожидание ленты в эфире..."
                self._emit_status()
                await asyncio.sleep(standby_pause)
                if self._manual_disconnect or self.connected or self._user_scanning or self.connecting:
                    continue

                try:
                    ble_dev, rssi, _nm, _ms, adv_meta = await self._find_device_fast(addr, timeout=5.0)
                    last_bt_err_msg = ""
                except Exception as exc:
                    err = _format_ble_error(exc)
                    self.last_error = err
                    if err != last_bt_err_msg:
                        self._log_event("warn", f"Watchdog пауза: {err}")
                        last_bt_err_msg = err
                    standby_pause = min(15.0, standby_pause + 3.0)
                    continue

                if ble_dev is None:
                    # Strip is occupied by phone or powered off — stay quiet and save radio bandwidth
                    standby_pause = min(14.0, standby_pause + 1.5)
                    continue

                if adv_meta.get("connectable") is False:
                    standby_pause = 15.0
                    continue

                self.device_rssi = rssi
                standby_pause = 6.0
                self._log_event("info", f"Watchdog поймал ленту в эфире (RSSI {rssi} dBm) — подключаюсь...")
                assert self._connect_lock is not None
                async with self._connect_lock:
                    res = await self._connect_locked(
                        addr,
                        name,
                        timeout=14.0,
                        allow_auto_reset=self.auto_bt_reset,
                        max_attempts=2,
                        is_watchdog=True,
                    )
                if res.get("connected"):
                    self._reconnect_count += 1
                    return
                if self._last_connect_non_connectable:
                    return
                # Give controller time to clear any half-open supervision timeout
                standby_pause = 12.0
        except asyncio.CancelledError:
            pass
        finally:
            self.watchdog_active = False
            if not self.connected and not self.connecting and not self.resetting_bt:
                self.state_text = "Не подключено"
            self._emit_status()

    # ==================== DISCONNECT ====================

    def disconnect(self) -> dict:
        self._manual_disconnect = True
        fut = asyncio.run_coroutine_threadsafe(self._disconnect_public_async(), self._loop)
        fut.result(timeout=6.0)
        return self.get_status()

    async def _disconnect_public_async(self) -> None:
        self._cancel_watchdog()
        self._log_event("info", "Отключение по запросу пользователя")
        await self._disconnect_internal(emit=True)

    async def _disconnect_internal(self, emit: bool = True) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
        self.connected = False
        self.connecting = False
        self._pending_color = None
        self._pending_force = False
        self._last_sent_color = None
        self._consecutive_write_errors = 0
        if not self.resetting_bt:
            self.state_text = "Не подключено"
        if emit:
            self._emit_status()

    # ==================== STREAMING & COMMANDS ====================

    def send_color_fast(self, r: int, g: int, b: int, force: bool = False) -> None:
        """Non-blocking coalesced & deduplicated RGB write for 50-60 FPS streaming."""
        if not self.connected:
            return
        pkt = protocol.cmd_color(r, g, b, proto=self._protocol)
        if not pkt:
            return
        self._loop.call_soon_threadsafe(self._set_pending_color, pkt, force)

    def _set_pending_color(self, pkt: bytes, force: bool = False) -> None:
        if not force and pkt == self._last_sent_color and self._pending_color is None:
            self._packets_skipped += 1
            return
        self._pending_color = pkt
        self._pending_force = force
        if self._color_event:
            self._color_event.set()

    def send_command(self, pkt: bytes, clear_color: bool = False) -> None:
        if not self.connected or not pkt:
            return
        self._loop.call_soon_threadsafe(self._enqueue_cmd, pkt, clear_color)

    def _enqueue_cmd(self, pkt: bytes, clear_color: bool = False) -> None:
        if self._cmd_queue is None or not pkt:
            return
        self._last_sent_color = None
        if clear_color or (len(pkt) == 9 and pkt[0] == 0x7E and pkt[2] in (0x03, 0x04)):
            self._pending_color = None
        if self._cmd_queue.full():
            try:
                self._cmd_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._cmd_queue.put_nowait(pkt)
        if self._color_event:
            self._color_event.set()

    def send_power(self, on: bool) -> None:
        self.send_command(protocol.cmd_power(on, intro_device=self._intro_device, proto=self._protocol), clear_color=True)

    def send_brightness(self, level: int) -> None:
        self.send_command(protocol.cmd_brightness(level, proto=self._protocol))

    def send_mode(self, mode_code: int) -> None:
        self.send_command(protocol.cmd_mode(mode_code, proto=self._protocol), clear_color=True)

    def send_mode_speed(self, speed: int) -> None:
        self.send_command(protocol.cmd_mode_speed(speed, proto=self._protocol))

    def send_pin_sequence(self, seq: str) -> None:
        if self._protocol == "elk":
            self.send_command(protocol.cmd_pin_sequence(seq))

    # ==================== WRITER + KEEP-ALIVE + ADAPTIVE FPS ====================

    async def _writer_loop(self) -> None:
        assert self._color_event is not None and self._cmd_queue is not None
        try:
            while True:
                if self._cmd_queue.empty() and self._pending_color is None:
                    self._color_event.clear()
                    try:
                        await asyncio.wait_for(self._color_event.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        if self._timer_active:
                            _win_timer_end()
                            self._timer_active = False
                        # Health check + gentle Keep-Alive pulse during idle static color
                        client = self._client
                        if self.connected and client is not None:
                            if not client.is_connected:
                                self._on_disconnected(client)
                            elif (
                                self._last_sent_color is not None
                                and (time.perf_counter() - self._last_write_ts) >= self.KEEPALIVE_IDLE_S
                            ):
                                self._pending_color = self._last_sent_color
                                self._pending_force = True
                                self._keepalive_sent += 1
                                continue
                        continue

                if not self._timer_active:
                    self._timer_active = _win_timer_begin()

                # Pace BEFORE popping pending color so we always send the freshest frame!
                if self._cmd_queue.empty():
                    now = time.perf_counter()
                    wait_s = self._min_interval - (now - self._last_write_ts)
                    if wait_s > 0.0005:
                        await asyncio.sleep(wait_s)

                pkt: Optional[bytes] = None
                is_color = False
                force_send = False
                if not self._cmd_queue.empty():
                    pkt = self._cmd_queue.get_nowait()
                elif self._pending_color is not None:
                    pkt = self._pending_color
                    force_send = self._pending_force
                    self._pending_color = None
                    self._pending_force = False
                    is_color = True

                client = self._client
                char_uuid = self._write_char_uuid
                if pkt is None or not self.connected or client is None or not char_uuid:
                    continue

                if is_color and not force_send and pkt == self._last_sent_color:
                    self._packets_skipped += 1
                    continue

                wire = protocol.encode_for_device(pkt, encrypted=self._encrypted, proto=self._protocol)
                t0 = time.perf_counter()
                try:
                    await client.write_gatt_char(
                        char_uuid,
                        wire,
                        response=not self._write_without_response,
                    )
                    t1 = time.perf_counter()
                    dur_ms = (t1 - t0) * 1000.0
                    self._last_write_ts = t1
                    if is_color:
                        self._last_sent_color = pkt
                    self._packets_sent += 1
                    self._consecutive_write_errors = 0
                    self._last_hex = wire.hex(" ")
                    self._recent_writes.append(t1)
                    self._recent_durs_ms.append(dur_ms)

                    # Adaptive FPS backpressure to protect Realtek adapter when BT audio is active or RSSI is weak
                    if len(self._recent_durs_ms) >= 10:
                        avg_ms = sum(self._recent_durs_ms) / len(self._recent_durs_ms)
                        weak_rssi = self.device_rssi is not None and self.device_rssi <= -82
                        if (avg_ms > 26.0 or (weak_rssi and avg_ms > 17.0)) and (t1 - self._last_throttle_ts) > 4.0:
                            self._last_throttle_ts = t1
                            if self._effective_fps > 25:
                                self._apply_effective_fps(
                                    max(25, self._effective_fps - 10),
                                    f"задержка {avg_ms:.0f} мс",
                                )
                        elif (
                            avg_ms < 10.5
                            and self._effective_fps < self._target_fps
                            and (t1 - self._last_throttle_ts) > 10.0
                        ):
                            self._last_throttle_ts = t1
                            self._apply_effective_fps(
                                min(self._target_fps, self._effective_fps + 5),
                                "канал стабилен",
                            )

                except Exception as exc:
                    if not self._manual_disconnect and self.connected:
                        self._consecutive_write_errors += 1
                        err_txt = _format_ble_error(exc)
                        self.last_error = err_txt
                        self._log_event("warn", f"Ошибка записи GATT ({self._consecutive_write_errors}/3): {err_txt}")
                        self._last_throttle_ts = time.perf_counter()
                        if self._effective_fps > 25:
                            self._apply_effective_fps(max(25, self._effective_fps - 10), "сбой записи")
                        if not client.is_connected or self._consecutive_write_errors >= 3:
                            self._log_event("error", "Связь нестабильна — принудительный перезапуск соединения")
                            try:
                                await client.disconnect()
                            except Exception:
                                pass
                            self._on_disconnected(client)
                    await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            pass
        finally:
            if self._timer_active:
                _win_timer_end()
                self._timer_active = False

    async def _shutdown_async(self) -> None:
        self._cancel_watchdog()
        await self._disconnect_internal(emit=False)
        if self._writer_task and not self._writer_task.done():
            self._writer_task.cancel()
            try:
                await self._writer_task
            except asyncio.CancelledError:
                pass

    def shutdown(self) -> None:
        self._manual_disconnect = True
        try:
            fut = asyncio.run_coroutine_threadsafe(self._shutdown_async(), self._loop)
            fut.result(timeout=4.0)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2.0)
