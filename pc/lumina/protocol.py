"""Exact BLE protocol implementation extracted from wl.smartled v6.5.12 (Lotus Lantern)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Tuple

SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
WRITE_CHAR_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
NOTIFY_CHAR_UUID = "0000fff4-0000-1000-8000-00805f9b34fb"

GOVEE_SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
GOVEE_WRITE_CHAR_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"

KNOWN_SERVICE_TAGS = (
    "fff0",
    "ffd5",
    "ffe5",
    "ffe0",
    "ffb0",
    "ae30",
    "ee01",
    GOVEE_SERVICE_UUID,
)

KNOWN_NAME_PREFIXES = (
    "ELK-",
    "ELK~",
    "BLEDOM",
    "Bledom",
    "MELK",
    "LED LIGHT STRIP",
    "LED_BLE",
    "LEDBLE",
    "LED-",
    "LED_",
    "LOTUS",
    "DUOCO",
    "STRIPX",
    "XSL-",
    "QHM-",
    "Triones",
    "LEDBlue",
    "HappyLighting",
    "MAGIC",
    "ZG-BL",
    "IHOMENT",
    "GOVEE",
    "GBK_H6",
    "BJ_LED",
    "BJ-LED",
    "MOHUAN",
    "SP105",
    "SP110",
    "SP601",
    "SP611",
    "SP630",
    "LEDLAMP",
    "LEDNET",
    "SYMPHONY",
    "DREAMCOLOR",
    "SMARTLED",
    "BLE-LED",
    "BLE_LED",
    "DMX",
    "RGB",
)

# Preset encryption key from com.szelk.ledlamppro.ble.EncryptionDecryptionKt
PRESET_KEY = bytes.fromhex("2a7fc19433de45e08b115ca609f27db8")

# Hardware Pin Sequences: 1=R, 2=G, 3=B
PIN_SEQUENCES = {
    "RGB": (1, 2, 3),
    "RBG": (1, 3, 2),
    "GRB": (2, 1, 3),
    "GBR": (2, 3, 1),
    "BRG": (3, 1, 2),
    "BGR": (3, 2, 1),
}

# Built-in controller modes (mode byte = index + 0x80)
HARDWARE_MODES = [
    (0x80, "Статический красный"),
    (0x81, "Статический синий"),
    (0x82, "Статический зелёный"),
    (0x83, "Статический голубой"),
    (0x84, "Статический жёлтый"),
    (0x85, "Статический фиолетовый"),
    (0x86, "Статический белый"),
    (0x87, "Прыжок 3 цвета"),
    (0x88, "Прыжок 7 цветов"),
    (0x89, "Плавная смена 3 цвета"),
    (0x8A, "Плавная смена 7 цветов"),
    (0x8B, "Пульс красный"),
    (0x8C, "Пульс зелёный"),
    (0x8D, "Пульс синий"),
    (0x8E, "Пульс жёлтый"),
    (0x8F, "Пульс голубой"),
    (0x90, "Пульс фиолетовый"),
    (0x91, "Пульс белый"),
    (0x92, "Перелив красный ↔ зелёный"),
    (0x93, "Перелив красный ↔ синий"),
    (0x94, "Перелив зелёный ↔ синий"),
    (0x95, "Стробоскоп 7 цветов"),
    (0x96, "Стробоскоп красный"),
    (0x97, "Стробоскоп зелёный"),
    (0x98, "Стробоскоп синий"),
    (0x99, "Стробоскоп жёлтый"),
    (0x9A, "Стробоскоп голубой"),
    (0x9B, "Стробоскоп фиолетовый"),
    (0x9C, "Стробоскоп белый"),
]


def clamp(v: int, lo: int = 0, hi: int = 255) -> int:
    return max(lo, min(hi, int(v)))


def is_encrypted_device(name: str | None) -> bool:
    return bool(name and "ELK-*" in name)


def is_supported_device(name: str | None, service_uuids: list[str] | None = None) -> bool:
    if service_uuids:
        for u in service_uuids:
            low = u.lower()
            if any(tag in low for tag in KNOWN_SERVICE_TAGS):
                return True
    if not name:
        return False
    upper = name.strip().upper()
    if any(upper.startswith(p.upper()) for p in KNOWN_NAME_PREFIXES):
        return True
    return any(tok in upper for tok in ("BLEDOM", "ELK-", "MELK", "TRIONES", "HAPPYLIGHT", "GOVEE", "IHOMENT", "DUOCO", "BJ_LED", "LEDBLE", "LED_BLE", "LED STRIP"))


def detect_protocol_hint(name: str | None, service_uuids: list[str] | None = None) -> str:
    """Best-effort LED protocol family hint from advertisement name / service UUIDs."""
    uuids = [u.lower() for u in (service_uuids or [])]
    up = (name or "").strip().upper()
    if any(GOVEE_SERVICE_UUID in u for u in uuids) or any(k in up for k in ("GOVEE", "IHOMENT", "GBK_H6")):
        return "govee"
    if any("ee01" in u for u in uuids) or any(k in up for k in ("BJ_LED", "BJ-LED", "MOHUAN")):
        return "bjled"
    if any(("ffd5" in u or "ffe5" in u) for u in uuids) or any(k in up for k in ("TRIONES", "QHM-", "LEDBLUE", "HAPPYLIGHT", "ZG-BL")):
        return "triones"
    if any("fff0" in u for u in uuids) or any(k in up for k in ("ELK", "BLEDOM", "MELK", "LOTUS", "DUOCO", "STRIPX", "XSL-")):
        return "elk"
    return "elk" if is_supported_device(name, service_uuids) else "ble"


def _generate_keystream(rand12: bytes) -> bytes:
    ks = bytearray(9)
    for i in range(9):
        a = (rand12[i] * 0x1B) & 0xFF
        b = (rand12[(i + 3) % 12] + 0x37) & 0xFF
        c = (rand12[(i + 7) % 12] >> 2) & 0xFF
        d = (i * 0x55) & 0xFF
        ks[i] = (a ^ b ^ c ^ d) & 0xFF
    return bytes(ks)


def encrypt_packet(pkt9: bytes) -> bytes:
    """Encrypts a 9-byte command into the 21-byte format used by ELK-* controllers."""
    if len(pkt9) != 9:
        raise ValueError(f"Expected 9-byte packet, got {len(pkt9)}")
    rand12 = os.urandom(12)
    ks = _generate_keystream(rand12)
    out = bytearray(21)
    for i in range(9):
        out[i] = pkt9[i] ^ ks[i]
    for i in range(12):
        out[9 + i] = rand12[i] ^ PRESET_KEY[i % 16]
    return bytes(out)


def _govee_packet(cmd_type: int, payload: bytes) -> bytes:
    buf = bytearray(20)
    buf[0] = 0x33
    buf[1] = cmd_type & 0xFF
    for i, b in enumerate(payload[:17]):
        buf[2 + i] = b
    xor = 0
    for b in buf[:19]:
        xor ^= b
    buf[19] = xor & 0xFF
    return bytes(buf)


def encode_for_device(pkt: bytes, encrypted: bool = False, proto: str = "elk") -> bytes:
    """Matches GattPacket.forDevice(byte[], boolean) from wl.smartled; passes non-ELK packets as-is."""
    if proto != "elk":
        return bytes(pkt)
    if len(pkt) != 9:
        raise ValueError("Expected 9-byte command")
    buf = bytearray(pkt)
    if encrypted and buf[2] in (0x01, 0x03, 0x04):
        buf[0] = 0xAA
        buf[8] = 0x55
        return encrypt_packet(bytes(buf))
    return bytes(buf)


def cmd_power(on: bool, intro_device: bool = False, proto: str = "elk") -> bytes:
    if proto == "triones":
        return bytes([0xCC, 0x23 if on else 0x24, 0x33])
    if proto == "govee":
        return _govee_packet(0x01, bytes([0x01 if on else 0x00]))
    if proto == "bjled":
        return bytes([0x69, 0x96, 0x02, 0x01, 0x01 if on else 0x00])
    b3 = 0xFF if (on and intro_device) else (0x01 if on else 0x00)
    b5 = 0x01 if on else 0x00
    return bytes([0x7E, 0x04, 0x04, b3, 0x00, b5, 0xFF, 0x00, 0xEF])


def cmd_color(r: int, g: int, b: int, proto: str = "elk") -> bytes:
    cr, cg, cb = clamp(r), clamp(g), clamp(b)
    if proto == "triones":
        return bytes([0x56, cr, cg, cb, 0x00, 0xF0, 0xAA])
    if proto == "govee":
        return _govee_packet(0x05, bytes([0x02, cr, cg, cb]))
    if proto == "bjled":
        return bytes([0x69, 0x96, 0x05, 0x02, cr, cg, cb])
    return bytes([0x7E, 0x07, 0x05, 0x03, cr, cg, cb, 0x10, 0xEF])


def cmd_brightness(level_0_100: int, light_mode: int = 0xFF, proto: str = "elk") -> bytes:
    lvl = clamp(level_0_100, 0, 100)
    if proto == "govee":
        return _govee_packet(0x04, bytes([clamp(int(round(lvl * 2.55)), 0, 255)]))
    if proto in ("triones", "bjled"):
        return b""
    return bytes([0x7E, 0x04, 0x01, lvl, light_mode & 0xFF, 0xFF, 0xFF, 0x00, 0xEF])


def cmd_color_temp(warm_0_100: int, cold_0_100: int) -> bytes:
    return bytes([0x7E, 0x06, 0x05, 0x02, clamp(warm_0_100, 0, 100), clamp(cold_0_100, 0, 100), 0xFF, 0x08, 0xEF])


def cmd_single_white(level_0_100: int) -> bytes:
    return bytes([0x7E, 0x05, 0x05, 0x01, clamp(level_0_100, 0, 100), 0xFF, 0xFF, 0x08, 0xEF])


def cmd_mode(mode_code: int, proto: str = "elk") -> bytes:
    if proto == "triones":
        m = 0x25 + ((mode_code & 0x7F) % 20)
        return bytes([0xBB, m & 0xFF, 0x08, 0x44])
    if proto in ("govee", "bjled"):
        return b""
    # Accepts either 0..28 or 0x80..0x9C
    code = mode_code if mode_code >= 0x80 else (mode_code + 0x80)
    return bytes([0x7E, 0x05, 0x03, code & 0xFF, 0x03, 0xFF, 0xFF, 0x00, 0xEF])


def cmd_mode_speed(speed_0_100: int, proto: str = "elk") -> bytes:
    if proto != "elk":
        return b""
    return bytes([0x7E, 0x04, 0x02, clamp(speed_0_100, 0, 100), 0xFF, 0xFF, 0xFF, 0x00, 0xEF])


def cmd_pin_sequence(seq_name: str) -> bytes:
    p1, p2, p3 = PIN_SEQUENCES.get(seq_name.upper(), (1, 2, 3))
    return bytes([0x7E, 0x06, 0x81, p1, p2, p3, 0xFF, 0x00, 0xEF])


def cmd_sync_time(hour: int, minute: int, second: int, weekday: int) -> bytes:
    # weekday: 1=Mon..7=Sun or 0=Sun..6=Sat depending on controller; Android Time.weekDay is 0=Sun..6=Sat
    return bytes([0x7E, 0x07, 0x83, clamp(hour, 0, 23), clamp(minute, 0, 59), clamp(second, 0, 59), clamp(weekday, 0, 7), 0xFF, 0xEF])


def cmd_hardware_timer(hour: int, minute: int, second: int, turn_on: bool, weeks_mask: int, enabled: bool = True) -> bytes:
    mode = 0x00 if turn_on else 0x01
    mask = (weeks_mask & 0x7F) | (0x80 if enabled else 0x00)
    return bytes([0x7E, 0x08, 0x82, clamp(hour, 0, 23), clamp(minute, 0, 59), clamp(second, 0, 59), mode, mask, 0xEF])


def cmd_external_mic(enabled: bool) -> bytes:
    return bytes([0x7E, 0x04, 0x07, 0x01 if enabled else 0x00, 0xFF, 0xFF, 0xFF, 0x00, 0xEF])


def cmd_external_mic_eq(mode_idx: int) -> bytes:
    code = mode_idx if mode_idx >= 0x80 else (mode_idx + 0x80)
    return bytes([0x7E, 0x05, 0x03, code & 0xFF, 0x04, 0xFF, 0xFF, 0x00, 0xEF])


def cmd_external_mic_sensitivity(sens_0_100: int) -> bytes:
    return bytes([0x7E, 0x04, 0x06, clamp(sens_0_100, 0, 100), 0xFF, 0xFF, 0xFF, 0x00, 0xEF])


@dataclass
class ColorCalibration:
    gamma: float = 1.75
    r_gain: float = 1.0
    g_gain: float = 1.0
    b_gain: float = 1.0
    channel_order: str = "RGB"  # Optional software channel swap if hardware pin command unsupported
    soft_toe: float = 0.055     # sRGB-like toe offset preventing 8-bit PWM stair-stepping at low levels

    def _curve(self, norm: float, gamma: float) -> float:
        if norm <= 0.0:
            return 0.0
        if norm >= 1.0:
            return 1.0
        if gamma <= 1.02:
            return norm
        k = max(0.0, min(0.2, self.soft_toe))
        if k <= 1e-5:
            return norm ** gamma
        base = (k / (1.0 + k)) ** gamma
        val = ((norm + k) / (1.0 + k)) ** gamma
        return max(0.0, min(1.0, (val - base) / (1.0 - base)))

    def apply_float(
        self,
        r_f: float,
        g_f: float,
        b_f: float,
        brightness_0_100: float = 100.0,
    ) -> Tuple[int, int, int]:
        """Single-quantization float32 (0..1) -> calibrated 8-bit RGB for zero double-rounding."""
        scale = max(0.0, min(1.0, float(brightness_0_100) / 100.0))
        gamma = max(0.8, min(3.2, float(self.gamma)))

        def tx(val_f: float, gain: float) -> int:
            norm = max(0.0, min(1.0, float(val_f) * scale * gain))
            if norm <= 0.0:
                return 0
            out = int(round(self._curve(norm, gamma) * 255.0))
            return max(0, min(255, out))

        cr = tx(r_f, self.r_gain)
        cg = tx(g_f, self.g_gain)
        cb = tx(b_f, self.b_gain)

        # Avoid going completely dark if user picked a dim non-black solid color at >1% brightness
        if cr == 0 and cg == 0 and cb == 0 and scale >= 0.02 and max(r_f, g_f, b_f) > 0.02:
            if r_f >= g_f and r_f >= b_f:
                cr = 1
            elif g_f >= r_f and g_f >= b_f:
                cg = 1
            else:
                cb = 1

        mapping = {"R": cr, "G": cg, "B": cb}
        order = self.channel_order.upper()
        if len(order) == 3 and set(order) == {"R", "G", "B"}:
            return mapping[order[0]], mapping[order[1]], mapping[order[2]]
        return cr, cg, cb

    def apply(self, r: int, g: int, b: int, brightness_0_100: int = 100) -> Tuple[int, int, int]:
        return self.apply_float(r / 255.0, g / 255.0, b / 255.0, float(brightness_0_100))
