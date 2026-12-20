package com.luminaled.app

import java.security.SecureRandom
import java.util.UUID
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt

object BleProtocol {
    val SERVICE_UUID: UUID = UUID.fromString("0000fff0-0000-1000-8000-00805f9b34fb")
    val WRITE_CHAR_UUID: UUID = UUID.fromString("0000fff3-0000-1000-8000-00805f9b34fb")
    const val GOVEE_SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
    const val GOVEE_WRITE_CHAR_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"

    private val KNOWN_SERVICE_TAGS = listOf(
        "fff0", "ffd5", "ffe5", "ffe0", "ffb0", "ae30", "ee01", GOVEE_SERVICE_UUID
    )

    private val PRESET_KEY = byteArrayOf(
        0x2a, 0x7f, 0xc1.toByte(), 0x94.toByte(), 0x33, 0xde.toByte(), 0x45, 0xe0.toByte(),
        0x8b.toByte(), 0x11, 0x5c, 0xa6.toByte(), 0x09, 0xf2.toByte(), 0x7d, 0xb8.toByte()
    )
    private val rng = SecureRandom()

    private val KNOWN_PREFIXES = listOf(
        "ELK-", "ELK~", "BLEDOM", "MELK", "LED LIGHT STRIP", "LED_BLE", "LEDBLE", "LED-", "LED_",
        "LOTUS", "DUOCO", "STRIPX", "XSL-", "QHM-", "TRIONES", "LEDBLUE", "HAPPYLIGHTING",
        "MAGIC", "ZG-BL", "IHOMENT", "GOVEE", "GBK_H6", "BJ_LED", "BJ-LED", "MOHUAN",
        "SP105", "SP110", "SP601", "SP611", "SP630", "LEDLAMP", "LEDNET", "SYMPHONY",
        "DREAMCOLOR", "SMARTLED", "BLE-LED", "BLE_LED", "DMX", "RGB"
    )

    val PIN_SEQUENCES = mapOf(
        "RGB" to Triple(1, 2, 3),
        "RBG" to Triple(1, 3, 2),
        "GRB" to Triple(2, 1, 3),
        "GBR" to Triple(2, 3, 1),
        "BRG" to Triple(3, 1, 2),
        "BGR" to Triple(3, 2, 1)
    )

    val HARDWARE_MODES = listOf(
        0x80 to "Статический красный",
        0x81 to "Статический синий",
        0x82 to "Статический зелёный",
        0x83 to "Статический голубой",
        0x84 to "Статический жёлтый",
        0x85 to "Статический фиолетовый",
        0x86 to "Статический белый",
        0x87 to "Прыжок 3 цвета",
        0x88 to "Прыжок 7 цветов",
        0x89 to "Плавная смена 3 цвета",
        0x8A to "Плавная смена 7 цветов",
        0x8B to "Пульс красный",
        0x8C to "Пульс зелёный",
        0x8D to "Пульс синий",
        0x8E to "Пульс жёлтый",
        0x8F to "Пульс голубой",
        0x90 to "Пульс фиолетовый",
        0x91 to "Пульс белый",
        0x92 to "Перелив красный ↔ зелёный",
        0x93 to "Перелив красный ↔ синий",
        0x94 to "Перелив зелёный ↔ синий",
        0x95 to "Стробоскоп 7 цветов",
        0x96 to "Стробоскоп красный",
        0x97 to "Стробоскоп зелёный",
        0x98 to "Стробоскоп синий",
        0x99 to "Стробоскоп жёлтый",
        0x9A to "Стробоскоп голубой",
        0x9B to "Стробоскоп фиолетовый",
        0x9C to "Стробоскоп белый"
    )

    fun isEncryptedDevice(name: String?): Boolean = name?.contains("ELK-*") == true

    fun isSupportedDevice(name: String?, serviceUuids: List<String> = emptyList()): Boolean {
        if (serviceUuids.any { u -> val low = u.lowercase(); KNOWN_SERVICE_TAGS.any { low.contains(it) } }) return true
        val upper = name?.trim()?.uppercase() ?: return false
        return KNOWN_PREFIXES.any { upper.startsWith(it) } ||
            listOf("BLEDOM", "ELK-", "MELK", "TRIONES", "HAPPYLIGHT", "GOVEE", "IHOMENT", "DUOCO", "BJ_LED", "LEDBLE").any { upper.contains(it) }
    }

    fun detectProtocolHint(name: String?, serviceUuids: List<String> = emptyList()): String {
        val uuids = serviceUuids.map { it.lowercase() }
        val up = (name ?: "").trim().uppercase()
        if (uuids.any { it.contains(GOVEE_SERVICE_UUID) } || listOf("GOVEE", "IHOMENT", "GBK_H6").any { up.contains(it) }) return "govee"
        if (uuids.any { it.contains("ee01") } || listOf("BJ_LED", "BJ-LED", "MOHUAN").any { up.contains(it) }) return "bjled"
        if (uuids.any { it.contains("ffd5") || it.contains("ffe5") } || listOf("TRIONES", "QHM-", "LEDBLUE", "HAPPYLIGHT", "ZG-BL").any { up.contains(it) }) return "triones"
        return if (isSupportedDevice(name, serviceUuids)) "elk" else "ble"
    }

    private fun clamp(v: Int, lo: Int = 0, hi: Int = 255): Int = max(lo, min(hi, v))

    private fun encryptPacket(pkt9: ByteArray): ByteArray {
        val rand12 = ByteArray(12)
        rng.nextBytes(rand12)
        val out = ByteArray(21)
        for (i in 0 until 9) {
            val r0 = rand12[i].toInt() and 0xFF
            val r3 = rand12[(i + 3) % 12].toInt() and 0xFF
            val r7 = rand12[(i + 7) % 12].toInt() and 0xFF
            val a = (r0 * 0x1B) and 0xFF
            val b = (r3 + 0x37) and 0xFF
            val c = (r7 ushr 2) and 0xFF
            val d = (i * 0x55) and 0xFF
            val ks = (a xor b xor c xor d) and 0xFF
            out[i] = ((pkt9[i].toInt() and 0xFF) xor ks).toByte()
        }
        for (i in 0 until 12) {
            out[9 + i] = ((rand12[i].toInt() and 0xFF) xor (PRESET_KEY[i % 16].toInt() and 0xFF)).toByte()
        }
        return out
    }

    private fun goveePacket(cmdType: Int, payload: ByteArray): ByteArray {
        val buf = ByteArray(20)
        buf[0] = 0x33
        buf[1] = (cmdType and 0xFF).toByte()
        for (i in 0 until min(17, payload.size)) buf[2 + i] = payload[i]
        var xor = 0
        for (i in 0 until 19) xor = xor xor (buf[i].toInt() and 0xFF)
        buf[19] = (xor and 0xFF).toByte()
        return buf
    }

    fun encodeForDevice(pkt: ByteArray, encrypted: Boolean, proto: String = "elk"): ByteArray {
        if (proto != "elk" || pkt.size != 9) return pkt.copyOf()
        val buf = pkt.copyOf()
        val cmd = buf[2].toInt() and 0xFF
        if (encrypted && (cmd == 0x01 || cmd == 0x03 || cmd == 0x04)) {
            buf[0] = 0xAA.toByte()
            buf[8] = 0x55.toByte()
            return encryptPacket(buf)
        }
        return buf
    }

    fun cmdPower(on: Boolean, introDevice: Boolean = false, proto: String = "elk"): ByteArray {
        when (proto) {
            "triones" -> return byteArrayOf(0xCC.toByte(), (if (on) 0x23 else 0x24).toByte(), 0x33)
            "govee" -> return goveePacket(0x01, byteArrayOf((if (on) 0x01 else 0x00).toByte()))
            "bjled" -> return byteArrayOf(0x69, 0x96.toByte(), 0x02, 0x01, (if (on) 0x01 else 0x00).toByte())
        }
        val b3 = if (on && introDevice) 0xFF else if (on) 0x01 else 0x00
        val b5 = if (on) 0x01 else 0x00
        return byteArrayOf(0x7E, 0x04, 0x04, b3.toByte(), 0x00, b5.toByte(), 0xFF.toByte(), 0x00, 0xEF.toByte())
    }

    fun cmdColor(r: Int, g: Int, b: Int, proto: String = "elk"): ByteArray {
        val cr = clamp(r).toByte(); val cg = clamp(g).toByte(); val cb = clamp(b).toByte()
        return when (proto) {
            "triones" -> byteArrayOf(0x56, cr, cg, cb, 0x00, 0xF0.toByte(), 0xAA.toByte())
            "govee" -> goveePacket(0x05, byteArrayOf(0x02, cr, cg, cb))
            "bjled" -> byteArrayOf(0x69, 0x96.toByte(), 0x05, 0x02, cr, cg, cb)
            else -> byteArrayOf(0x7E, 0x07, 0x05, 0x03, cr, cg, cb, 0x10, 0xEF.toByte())
        }
    }

    fun cmdBrightness(level: Int, proto: String = "elk"): ByteArray {
        val lvl = clamp(level, 0, 100)
        return when (proto) {
            "govee" -> goveePacket(0x04, byteArrayOf(clamp((lvl * 2.55).roundToInt(), 0, 255).toByte()))
            "triones", "bjled" -> ByteArray(0)
            else -> byteArrayOf(0x7E, 0x04, 0x01, lvl.toByte(), 0xFF.toByte(), 0xFF.toByte(), 0xFF.toByte(), 0x00, 0xEF.toByte())
        }
    }

    fun cmdMode(modeCode: Int, proto: String = "elk"): ByteArray {
        when (proto) {
            "triones" -> return byteArrayOf(0xBB.toByte(), (0x25 + ((modeCode and 0x7F) % 20)).toByte(), 0x08, 0x44)
            "govee", "bjled" -> return ByteArray(0)
        }
        val code = if (modeCode >= 0x80) modeCode else modeCode + 0x80
        return byteArrayOf(
            0x7E, 0x05, 0x03, (code and 0xFF).toByte(),
            0x03, 0xFF.toByte(), 0xFF.toByte(), 0x00, 0xEF.toByte()
        )
    }

    fun cmdModeSpeed(speed: Int, proto: String = "elk"): ByteArray {
        if (proto != "elk") return ByteArray(0)
        return byteArrayOf(0x7E, 0x04, 0x02, clamp(speed, 0, 100).toByte(), 0xFF.toByte(), 0xFF.toByte(), 0xFF.toByte(), 0x00, 0xEF.toByte())
    }

    fun cmdPinSequence(seq: String): ByteArray {
        val (p1, p2, p3) = PIN_SEQUENCES[seq.uppercase()] ?: Triple(1, 2, 3)
        return byteArrayOf(
            0x7E, 0x06, 0x81.toByte(), p1.toByte(), p2.toByte(), p3.toByte(),
            0xFF.toByte(), 0x00, 0xEF.toByte()
        )
    }

    fun cmdSyncTime(hour: Int, minute: Int, second: Int, weekday: Int): ByteArray = byteArrayOf(
        0x7E, 0x07, 0x83.toByte(),
        clamp(hour, 0, 23).toByte(),
        clamp(minute, 0, 59).toByte(),
        clamp(second, 0, 59).toByte(),
        clamp(weekday, 0, 7).toByte(),
        0xFF.toByte(), 0xEF.toByte()
    )

    fun cmdHardwareTimer(hour: Int, minute: Int, second: Int, turnOn: Boolean, weeksMask: Int, enabled: Boolean): ByteArray {
        val mode = if (turnOn) 0x00 else 0x01
        val mask = (weeksMask and 0x7F) or (if (enabled) 0x80 else 0x00)
        return byteArrayOf(
            0x7E, 0x08, 0x82.toByte(),
            clamp(hour, 0, 23).toByte(),
            clamp(minute, 0, 59).toByte(),
            clamp(second, 0, 59).toByte(),
            mode.toByte(), mask.toByte(), 0xEF.toByte()
        )
    }

    fun toHex(bytes: ByteArray): String = bytes.joinToString(" ") { "%02x".format(it.toInt() and 0xFF) }
}

data class ColorCalibration(
    var gamma: Double = 1.75,
    var softToe: Double = 0.055,
    var rGain: Double = 1.0,
    var gGain: Double = 1.0,
    var bGain: Double = 1.0,
    var channelOrder: String = "RGB"
) {
    private fun curve(norm: Double, gam: Double): Double {
        if (norm <= 0.0) return 0.0
        if (norm >= 1.0) return 1.0
        if (gam <= 1.02) return norm
        val k = softToe.coerceIn(0.0, 0.2)
        if (k <= 1e-5) return norm.pow(gam)
        val base = (k / (1.0 + k)).pow(gam)
        val value = ((norm + k) / (1.0 + k)).pow(gam)
        return ((value - base) / (1.0 - base)).coerceIn(0.0, 1.0)
    }

    fun applyFloat(rF: Double, gF: Double, bF: Double, brightness: Double): Triple<Int, Int, Int> {
        val scale = (brightness.coerceIn(0.0, 100.0)) / 100.0
        val gam = gamma.coerceIn(0.8, 3.2)

        fun tx(v: Double, gain: Double): Int {
            val norm = (v * scale * gain).coerceIn(0.0, 1.0)
            if (norm <= 0.0) return 0
            return (curve(norm, gam) * 255.0).roundToInt().coerceIn(0, 255)
        }

        var cr = tx(rF, rGain)
        var cg = tx(gF, gGain)
        var cb = tx(bF, bGain)
        if (cr == 0 && cg == 0 && cb == 0 && scale >= 0.02 && max(rF, max(gF, bF)) > 0.02) {
            when {
                rF >= gF && rF >= bF -> cr = 1
                gF >= rF && gF >= bF -> cg = 1
                else -> cb = 1
            }
        }
        val map = mapOf('R' to cr, 'G' to cg, 'B' to cb)
        val ord = channelOrder.uppercase()
        return if (ord.length == 3 && ord.toSet() == setOf('R', 'G', 'B')) {
            Triple(map[ord[0]]!!, map[ord[1]]!!, map[ord[2]]!!)
        } else {
            Triple(cr, cg, cb)
        }
    }

    fun apply(r: Int, g: Int, b: Int, brightness: Int): Triple<Int, Int, Int> =
        applyFloat(r / 255.0, g / 255.0, b / 255.0, brightness.toDouble())
}
