package com.luminaled.app

import android.graphics.Color
import org.json.JSONArray
import org.json.JSONObject
import java.util.Calendar
import kotlin.math.*
import kotlin.random.Random

object ColorMath {
    fun hexToRgb(hex: String?): Triple<Int, Int, Int> {
        val clean = (hex ?: "#ffffff").trim().removePrefix("#")
        val full = if (clean.length == 3) clean.map { "$it$it" }.joinToString("") else clean
        if (full.length != 6) return Triple(255, 255, 255)
        return try {
            Triple(
                full.substring(0, 2).toInt(16),
                full.substring(2, 4).toInt(16),
                full.substring(4, 6).toInt(16)
            )
        } catch (_: Exception) {
            Triple(255, 255, 255)
        }
    }

    fun hexToRgbf(hex: String?): Triple<Double, Double, Double> {
        val (r, g, b) = hexToRgb(hex)
        return Triple(r / 255.0, g / 255.0, b / 255.0)
    }

    fun rgbfToRgb(c: Triple<Double, Double, Double>): Triple<Int, Int, Int> = Triple(
        (c.first * 255.0).roundToInt().coerceIn(0, 255),
        (c.second * 255.0).roundToInt().coerceIn(0, 255),
        (c.third * 255.0).roundToInt().coerceIn(0, 255)
    )

    fun rgbToHex(r: Int, g: Int, b: Int): String =
        "#%02x%02x%02x".format(r.coerceIn(0, 255), g.coerceIn(0, 255), b.coerceIn(0, 255))

    fun lerp(a: Double, b: Double, t: Double): Double = a + (b - a) * t

    private fun srgbToLin(c: Double): Double {
        val x = c.coerceIn(0.0, 1.0)
        return if (x <= 0.04045) x / 12.92 else ((x + 0.055) / 1.055).pow(2.4)
    }

    private fun linToSrgb(c: Double): Double {
        val x = c.coerceIn(0.0, 1.0)
        return if (x <= 0.0031308) 12.92 * x else 1.055 * x.pow(1.0 / 2.4) - 0.055
    }

    fun lerpLinearRgbf(
        c1: Triple<Double, Double, Double>,
        c2: Triple<Double, Double, Double>,
        t: Double
    ): Triple<Double, Double, Double> {
        val k = t.coerceIn(0.0, 1.0)
        if (k <= 0.0) return c1
        if (k >= 1.0) return c2
        return Triple(
            linToSrgb(lerp(srgbToLin(c1.first), srgbToLin(c2.first), k)),
            linToSrgb(lerp(srgbToLin(c1.second), srgbToLin(c2.second), k)),
            linToSrgb(lerp(srgbToLin(c1.third), srgbToLin(c2.third), k))
        )
    }

    fun catmullRomLinearRgbf(
        p0: Triple<Double, Double, Double>,
        p1: Triple<Double, Double, Double>,
        p2: Triple<Double, Double, Double>,
        p3: Triple<Double, Double, Double>,
        u: Double
    ): Triple<Double, Double, Double> {
        val k = u.coerceIn(0.0, 1.0)
        val k2 = k * k
        val k3 = k2 * k
        fun eval(a: Double, b: Double, c: Double, d: Double): Double {
            val l0 = srgbToLin(a); val l1 = srgbToLin(b); val l2 = srgbToLin(c); val l3 = srgbToLin(d)
            val v = 0.5 * (2.0 * l1 + (-l0 + l2) * k + (2.0 * l0 - 5.0 * l1 + 4.0 * l2 - l3) * k2 + (-l0 + 3.0 * l1 - 3.0 * l2 + l3) * k3)
            return linToSrgb(v)
        }
        return Triple(
            eval(p0.first, p1.first, p2.first, p3.first),
            eval(p0.second, p1.second, p2.second, p3.second),
            eval(p0.third, p1.third, p2.third, p3.third)
        )
    }

    fun lerpRgb(c1: Triple<Int, Int, Int>, c2: Triple<Int, Int, Int>, t: Double): Triple<Int, Int, Int> =
        rgbfToRgb(
            lerpLinearRgbf(
                Triple(c1.first / 255.0, c1.second / 255.0, c1.third / 255.0),
                Triple(c2.first / 255.0, c2.second / 255.0, c2.third / 255.0),
                t
            )
        )

    fun hsvToRgbf(h: Double, s: Double, v: Double): Triple<Double, Double, Double> {
        val c = Color.HSVToColor(floatArrayOf(((h % 1.0 + 1.0) % 1.0).toFloat() * 360f, s.toFloat(), v.toFloat()))
        return Triple(Color.red(c) / 255.0, Color.green(c) / 255.0, Color.blue(c) / 255.0)
    }

    fun hsvToRgb(h: Double, s: Double, v: Double): Triple<Int, Int, Int> = rgbfToRgb(hsvToRgbf(h, s, v))

    fun samplePaletteRgbf(palette: List<Triple<Double, Double, Double>>, pos: Double): Triple<Double, Double, Double> {
        if (palette.isEmpty()) return Triple(1.0, 1.0, 1.0)
        val n = palette.size
        if (n == 1) return palette[0]
        val p = ((pos % 1.0) + 1.0) % 1.0
        val scaled = p * n
        val idx = floor(scaled).toInt() % n
        val frac = scaled - floor(scaled)
        if (n >= 3) {
            return catmullRomLinearRgbf(
                palette[(idx - 1 + n) % n],
                palette[idx],
                palette[(idx + 1) % n],
                palette[(idx + 2) % n],
                frac
            )
        }
        val smooth = 0.5 - 0.5 * cos(frac * PI)
        return lerpLinearRgbf(palette[idx], palette[(idx + 1) % n], smooth)
    }

    fun kelvinToRgb(kelvin: Int): Triple<Int, Int, Int> {
        val temp = kelvin.coerceIn(1000, 12000) / 100.0
        val r: Double
        val g: Double
        val b: Double
        if (temp <= 66.0) {
            r = 255.0
            g = 99.4708025861 * ln(max(1.0, temp)) - 161.1195681661
            b = if (temp <= 19.0) 0.0 else 138.5177312231 * ln(temp - 10.0) - 305.0447927307
        } else {
            r = 329.698727446 * (temp - 60.0).pow(-0.1332047592)
            g = 288.1221695283 * (temp - 60.0).pow(-0.0755148492)
            b = 255.0
        }
        return Triple(r.roundToInt().coerceIn(0, 255), g.roundToInt().coerceIn(0, 255), b.roundToInt().coerceIn(0, 255))
    }

    fun computeCircadianForHour(hour: Double): Pair<Triple<Int, Int, Int>, Int> {
        val pts = listOf(
            Triple(0.0, 2000.0, 18.0), Triple(5.5, 2000.0, 15.0), Triple(7.5, 3200.0, 65.0),
            Triple(10.0, 5400.0, 95.0), Triple(14.5, 6000.0, 100.0), Triple(17.5, 4500.0, 88.0),
            Triple(20.0, 3000.0, 68.0), Triple(22.5, 2200.0, 38.0), Triple(24.0, 2000.0, 18.0)
        )
        var kVal = 4000.0; var bVal = 80.0
        for (i in 0 until pts.size - 1) {
            val (h0, k0, b0) = pts[i]; val (h1, k1, b1) = pts[i + 1]
            if (hour in h0..h1) {
                val t = (hour - h0) / max(0.001, h1 - h0)
                kVal = lerp(k0, k1, t); bVal = lerp(b0, b1, t); break
            }
        }
        return kelvinToRgb(kVal.roundToInt()) to bVal.roundToInt()
    }

    fun computeCircadian(): Pair<Triple<Int, Int, Int>, Int> {
        val cal = Calendar.getInstance()
        return computeCircadianForHour(cal.get(Calendar.HOUR_OF_DAY) + cal.get(Calendar.MINUTE) / 60.0)
    }

    fun getCircadianCurveJson(): JSONArray {
        val arr = JSONArray()
        for (h in 0..24) {
            val (rgb, bri) = computeCircadianForHour(h.toDouble())
            arr.put(JSONObject().put("hour", h).put("hex", rgbToHex(rgb.first, rgb.second, rgb.third)).put("brightness", bri))
        }
        return arr
    }

    fun computeSunrise(progress: Double): Triple<Int, Int, Int> {
        val p = progress.coerceIn(0.0, 1.0)
        val stops = listOf(
            0.00 to Triple(22, 4, 2), 0.20 to Triple(120, 18, 6), 0.45 to Triple(230, 75, 16),
            0.70 to Triple(255, 155, 58), 0.90 to Triple(255, 218, 155), 1.00 to Triple(255, 244, 224)
        )
        for (i in 0 until stops.size - 1) {
            val (p0, c0) = stops[i]; val (p1, c1) = stops[i + 1]
            if (p in p0..p1) return lerpRgb(c0, c1, (p - p0) / max(0.001, p1 - p0))
        }
        return stops.last().second
    }
}

class EffectsEngine(private val onRgbf: (Double, Double, Double) -> Unit) {
    @Volatile private var running = false
    @Volatile private var scene: JSONObject? = null
    @Volatile private var speedOverride: Double? = null
    private var thread: Thread? = null
    private var startNs: Long = 0L

    private var fireLevel = 0.65
    private var fireTarget = 0.7
    private var fireNext = 0.0
    private var stormFlash = 0.0
    private var stormNext = 1.5
    private var sparkleVal = 0.0
    private var sparkleNext = 0.4

    @Synchronized
    fun start(sceneJson: JSONObject, speed: Double? = null) {
        scene = JSONObject(sceneJson.toString())
        speedOverride = speed
        startNs = System.nanoTime()
        fireLevel = 0.65; fireTarget = 0.7; fireNext = 0.0
        stormFlash = 0.0; stormNext = 1.5
        sparkleVal = 0.0; sparkleNext = 0.4
        if (running) return
        running = true
        thread = Thread({ loop() }, "LeeeedEffects50").apply { isDaemon = true; start() }
    }

    @Synchronized fun updateScene(sceneJson: JSONObject) { scene = JSONObject(sceneJson.toString()) }
    fun setSpeed(speed: Double) { speedOverride = speed.coerceIn(0.05, 5.0) }

    @Synchronized
    fun stop() {
        running = false
        scene = null
        thread?.interrupt()
        thread = null
    }

    private fun loop() {
        var lastNs = System.nanoTime()
        var nextNs = lastNs
        val intervalNs = 20_000_000L // 50 FPS silky pacing!
        while (running) {
            val nowNs = System.nanoTime()
            val dt = ((nowNs - lastNs) / 1e9).coerceIn(0.001, 0.2)
            lastNs = nowNs
            val sc = scene ?: break
            val elapsed = (nowNs - startNs) / 1e9
            val (r, g, b) = if (sc.optString("type") == "generator") {
                evalGenerator(sc, elapsed, dt)
            } else {
                evalTimeline(sc, elapsed)
            }
            try { onRgbf(r, g, b) } catch (_: Exception) {}

            nextNs += intervalNs
            val remMs = (nextNs - System.nanoTime()) / 1_000_000L
            if (remMs < -40L) nextNs = System.nanoTime()
            else if (remMs > 0L) {
                try { Thread.sleep(remMs) } catch (_: InterruptedException) { if (!running) break }
            }
        }
    }

    private fun evalTimeline(sc: JSONObject, elapsed: Double): Triple<Double, Double, Double> {
        val steps = sc.optJSONArray("steps") ?: return Triple(1.0, 1.0, 1.0)
        val n = steps.length()
        if (n == 0) return Triple(1.0, 1.0, 1.0)
        if (n == 1) return ColorMath.hexToRgbf(steps.getJSONObject(0).optString("color", "#ffffff"))

        val spd = max(0.05, speedOverride ?: sc.optDouble("speed", 1.0))
        val durs = DoubleArray(n) { i -> max(0.08, steps.getJSONObject(i).optDouble("duration", 1.5)) / spd }
        val total = durs.sum()
        val t = elapsed % total

        var acc = 0.0; var idx = 0; var localT = 0.0
        for (i in 0 until n) {
            if (t < acc + durs[i] || i == n - 1) { idx = i; localT = (t - acc) / durs[i]; break }
            acc += durs[i]
        }

        val cur = steps.getJSONObject(idx)
        val nxt = steps.getJSONObject((idx + 1) % n)
        val c1 = ColorMath.hexToRgbf(cur.optString("color", "#ffffff"))
        val c2 = ColorMath.hexToRgbf(nxt.optString("color", "#ffffff"))
        return when (cur.optString("transition", "flow")) {
            "step" -> c1
            "flow" -> if (n >= 3) {
                val p0 = ColorMath.hexToRgbf(steps.getJSONObject((idx - 1 + n) % n).optString("color", "#ffffff"))
                val p3 = ColorMath.hexToRgbf(steps.getJSONObject((idx + 2) % n).optString("color", "#ffffff"))
                ColorMath.catmullRomLinearRgbf(p0, c1, c2, p3, localT)
            } else {
                ColorMath.lerpLinearRgbf(c1, c2, 0.5 - 0.5 * cos(localT * PI))
            }
            "linear" -> ColorMath.lerpLinearRgbf(c1, c2, localT)
            "ease" -> {
                val e = if (localT < 0.5) 4 * localT.pow(3) else 1 - (-2 * localT + 2).pow(3) / 2
                ColorMath.lerpLinearRgbf(c1, c2, e)
            }
            "pulse" -> if (localT < 0.5) {
                val k = 0.5 - 0.5 * cos((1.0 - localT * 2.0) * PI)
                Triple(c1.first * k, c1.second * k, c1.third * k)
            } else {
                val k = 0.5 - 0.5 * cos(((localT - 0.5) * 2.0) * PI)
                Triple(c2.first * k, c2.second * k, c2.third * k)
            }
            else -> ColorMath.lerpLinearRgbf(c1, c2, 0.5 - 0.5 * cos(localT * PI))
        }
    }

    private fun evalGenerator(sc: JSONObject, elapsed: Double, dt: Double): Triple<Double, Double, Double> {
        val engine = sc.optString("engine", "rainbow")
        val spd = max(0.05, speedOverride ?: sc.optDouble("speed", 1.0))
        val intensity = sc.optDouble("intensity", 0.8).coerceIn(0.05, 1.0)
        val palArr = sc.optJSONArray("palette")
        val palette = mutableListOf<Triple<Double, Double, Double>>()
        if (palArr != null) {
            for (i in 0 until palArr.length()) palette.add(ColorMath.hexToRgbf(palArr.optString(i)))
        }
        if (palette.isEmpty()) {
            palette.add(Triple(1.0, 0.0, 0.15)); palette.add(Triple(0.0, 0.28, 1.0))
        }
        val t = elapsed * spd

        return when (engine) {
            "rainbow" -> ColorMath.hsvToRgbf((t * 0.065) % 1.0, 0.92 * intensity + 0.08, 1.0)
            "aurora" -> {
                val w1 = 0.5 + 0.5 * sin(t * 0.32)
                val w2 = 0.5 + 0.5 * sin(t * 0.19 + 1.7)
                val base = ColorMath.samplePaletteRgbf(palette, (w1 * 0.65 + w2 * 0.35 + t * 0.022) % 1.0)
                val shimmer = 0.76 + 0.24 * (0.5 + 0.5 * sin(t * 0.95 + sin(t * 0.41)))
                val k = ColorMath.lerp(1.0, shimmer, intensity)
                Triple(base.first * k, base.second * k, base.third * k)
            }
            "lava" -> {
                val pos = (0.5 + 0.28 * sin(t * 0.23) + 0.22 * sin(t * 0.14 + 2.1) + t * 0.018) % 1.0
                val base = ColorMath.samplePaletteRgbf(palette, pos)
                val k = ColorMath.lerp(1.0, 0.78 + 0.22 * (0.5 + 0.5 * sin(t * 0.48 + 0.7)), intensity)
                Triple(base.first * k, base.second * k, base.third * k)
            }
            "ocean" -> {
                val wave = 0.5 + 0.5 * sin(t * 0.42 + 0.4 * sin(t * 0.18))
                val base = ColorMath.samplePaletteRgbf(palette, (wave * 0.75 + t * 0.015) % 1.0)
                val k = ColorMath.lerp(1.0, 0.72 + 0.28 * wave.pow(1.6), intensity)
                Triple(base.first * k, base.second * k, base.third * k)
            }
            "fire" -> {
                if (elapsed >= fireNext) {
                    fireTarget = Random.nextDouble(0.36, 1.0)
                    fireNext = elapsed + Random.nextDouble(0.06, 0.24) / spd
                }
                fireLevel += (fireTarget - fireLevel) * min(1.0, dt * 10.0 * spd)
                val fl = (fireLevel + 0.07 * sin(t * 11.0) * intensity).coerceIn(0.20, 1.0)
                val c = ColorMath.samplePaletteRgbf(palette, (fl * 0.9).coerceIn(0.0, 0.999))
                val k = ColorMath.lerp(0.55, 1.0, fl)
                Triple(c.first * k, c.second * k, c.third * k)
            }
            "candle" -> {
                val wave = 0.55 * sin(t * 2.9) + 0.30 * sin(t * 6.8 + 1.1) + 0.15 * sin(t * 14.3 + 2.3)
                val k = (0.84 + 0.16 * wave * intensity).coerceIn(0.48, 1.0)
                val c = ColorMath.lerpLinearRgbf(palette.first(), palette.last(), 0.5 + 0.5 * wave)
                Triple(c.first * k, c.second * k, c.third * k)
            }
            "storm" -> {
                if (elapsed >= stormNext) {
                    stormFlash = Random.nextDouble(0.75, 1.0)
                    stormNext = if (Random.nextDouble() < 0.45) elapsed + Random.nextDouble(0.10, 0.26) else elapsed + Random.nextDouble(1.4, 5.0) / spd
                }
                stormFlash = max(0.0, stormFlash - dt * 6.0)
                val bg = ColorMath.lerpLinearRgbf(palette[0], palette[min(1, palette.size - 1)], 0.5 + 0.5 * sin(t * 0.28))
                val bolt = if (palette.size >= 3) palette.last() else Triple(0.88, 0.94, 1.0)
                ColorMath.lerpLinearRgbf(bg, bolt, stormFlash.pow(1.5) * intensity)
            }
            "breathe" -> {
                val phase = (t / 8.0) % 1.0
                val breath = (0.5 - 0.5 * cos(phase * 2.0 * PI)).pow(1.35)
                val c = palette[(t / 8.0).toInt() % palette.size]
                val k = ColorMath.lerp(ColorMath.lerp(0.38, 0.08, intensity), 1.0, breath)
                Triple(c.first * k, c.second * k, c.third * k)
            }
            "heartbeat" -> {
                val cycle = (t * 0.92) % 1.0
                val b1 = exp(-((cycle - 0.14) / 0.042).pow(2))
                val b2 = 0.72 * exp(-((cycle - 0.30) / 0.055).pow(2))
                val pulse = ((b1 + b2) * intensity).coerceIn(0.0, 1.0)
                val cHi = if (palette.size >= 2) palette.last() else Triple(1.0, 0.04, 0.22)
                ColorMath.lerpLinearRgbf(palette[0], cHi, pulse)
            }
            "sparkle" -> {
                if (elapsed >= sparkleNext) {
                    sparkleVal = Random.nextDouble(0.55, 1.0)
                    sparkleNext = elapsed + Random.nextDouble(0.18, 0.80) / spd
                }
                sparkleVal = max(0.0, sparkleVal - dt * 4.5)
                val baseList = if (palette.size > 1) palette.dropLast(1) else palette
                val base = ColorMath.samplePaletteRgbf(baseList, (t * 0.07) % 1.0)
                ColorMath.lerpLinearRgbf(base, palette.last(), sparkleVal * intensity)
            }
            else -> ColorMath.samplePaletteRgbf(palette, (t * 0.09) % 1.0)
        }
    }
}
