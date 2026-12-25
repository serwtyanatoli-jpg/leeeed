package com.luminaled.app

import kotlin.math.*
import org.junit.Assert.*
import org.junit.Test

class AudioSpectrumTest {
    private val gains = DoubleArray(16) { 1.0 }

    @Test fun cymbalTails() {
        val cases = listOf("closed_hat" to doubleArrayOf(.01, .02, .70),
            "open_hat" to doubleArrayOf(.15, .04, .70), "crash" to doubleArrayOf(.18, .33, .77))
        for ((target, values) in cases) {
            val (tail, snap, spread) = values
            val detail = CymbalDetail()
            assertNull(detail.step(1000, .01, "hat", .25, .35, .1, spread, 1.0, 1.0, false, true))
            for (i in 1..4) {
                assertNull(detail.step(1000 + i * 10L, .01, null, tail, snap, tail / 2, spread, 1.0, 1.0, false, true))
            }
            assertEquals(target, detail.step(1050, .01, null, tail, snap, tail / 2, spread, 1.0, 1.0, false, true))
        }
    }

    @Test fun cymbalSeparation() {
        for (rate in listOf(44100, 48000, 96000)) {
            val hop = if (rate == 96000) 1024 else 512
            for (name in listOf("hat", "ride", "crash")) {
                val signal = ShortArray(64 * hop) { sample ->
                    val t = sample.toDouble() / rate - 0.32
                    if (t < 0 || t >= 0.14) return@ShortArray 0
                    fun band(lo: Int, hi: Int): Double {
                        val freqs = lo until hi step 83
                        val n = freqs.count().toDouble()
                        var sum = 0.0
                        for ((i, f) in freqs.withIndex()) sum += sin(2 * PI * f * t + PI * i * i / n)
                        return sum / sqrt(n)
                    }
                    val v = when (name) {
                        "hat" -> sin(2 * PI * 8700 * t) * exp(-70 * t)
                        "ride" -> (band(7000, 12500) + 0.35 * band(3800, 4900)) * exp(-7 * t)
                        else -> (band(6000, 12000) + 1.4 * band(3500, 5300) + 1.5 * band(500, 1450)) *
                            min(t / 0.05, 1.0) * exp(-4 * t)
                    }
                    (v * 0.065 * 32767).roundToInt().toShort()
                }
                for (enabled in listOf(true, false)) {
                    val dsp = AudioSpectrum(rate, hop * 4, true)
                    val hits = mutableListOf<String>()
                    fun gain(key: String) = if (!enabled && name == key) 0.0 else 1.0
                    for (i in signal.indices step hop) {
                        dsp.push(signal.copyOfRange(i, i + hop), hop)
                        dsp.analyze(i * 1000L / rate, 1.35, gains, 1.0, 1.0,
                            gain("hat"), gain("ride"), gain("crash"))
                        if (dsp.hatHit) hits.add("hat")
                        if (dsp.rideHit) hits.add("ride")
                        if (dsp.crashHit) hits.add("crash")
                    }
                    assertEquals("$rate $name $enabled", if (enabled) listOf(name) else emptyList<String>(), hits)
                }
            }
        }
    }

    @Test fun continuousPcm() {
        for (rate in listOf(44100, 48000, 96000)) {
            val size = if (rate == 96000) 4096 else 2048
            val centers = listOf(32, 54, 78, 110, 150, 220, 330, 510, 750,
                1100, 1700, 2450, 3600, 5500, 8200, 12000)
            for ((band, hz) in centers.withIndex()) {
                val dsp = AudioSpectrum(rate, size, true)
                var hits = 0
                val hop = size / 4
                for (i in 0..38) {
                    val pcm = ShortArray(hop) {
                        (12000 * sin(2 * PI * hz * (i * hop + it) / rate)).toInt().toShort()
                    }
                    dsp.push(pcm, hop)
                    dsp.analyze(i * 1000L * hop / rate, 1.35, gains, 1.0, 1.0, 1.0)
                    if (dsp.kickHit) hits++
                    if (i > 28) assertFalse("steady kick $rate $hz", dsp.kickHit)
                }
                assertEquals("$rate $hz", band, dsp.bands.indices.maxBy { dsp.bands[it] })
                if (band < 3) assertTrue(dsp.sub > 0.8) else assertTrue(dsp.sub < 0.1)
                if (hz == 54) assertEquals(1, hits)
                if (hz >= 510) assertEquals("$rate $hz", 0, hits)
            }
        }
    }

    @Test fun kicksAboveSustainedBass() {
        for (rate in listOf(44100, 48000, 96000)) {
            val size = if (rate == 96000) 4096 else 2048
            val dsp = AudioSpectrum(rate, size, true)
            val hop = size / 4
            val expected = listOf(0.4, 0.85, 1.4)
            val kicks = mutableListOf<Double>()
            for (i in 0 until rate * 2 / hop) {
                val pcm = ShortArray(hop) {
                    val t = (i * hop + it).toDouble() / rate
                    var x = 0.16 * sin(2 * PI * 40 * t) + 0.1 * sin(2 * PI * 330 * t)
                    for (start in expected) {
                        val u = max(0.0, t - start)
                        x += 0.65 * exp(-20 * u) * sin(2 * PI * (60 * u + 1.5 * (1 - exp(-50 * u))))
                    }
                    (x * 32767).roundToInt().toShort()
                }
                dsp.push(pcm, hop)
                dsp.analyze(i * 1000L * hop / rate, 1.35, gains, 1.0, 1.0, 1.0)
                val end = (i + 1.0) * hop / rate
                if (end > 0.25 && dsp.kickHit) kicks.add(end)
            }
            assertEquals("$rate $kicks", expected.size, kicks.size)
            for ((actual, onset) in kicks.zip(expected)) assertTrue("$rate $kicks", actual - onset in 0.0..0.05)
        }
    }

    @Test fun snareClickAndSimultaneousHat() {
        for (rate in listOf(44100, 48000, 96000)) {
            val size = if (rate == 96000) 4096 else 2048
            val hop = (rate * 512.0 / 48000).roundToInt()
            for (addHat in listOf(false, true)) {
                val dsp = AudioSpectrum(rate, size, true)
                var snares = 0
                var hats = 0
                for (i in 0 until 24) {
                    val pcm = ShortArray(hop) {
                        val t = max(0.0, ((i - 5) * hop + it).toDouble() / rate)
                        var sample = 0.45 * sin(2 * PI * 3200 * t) + 0.16 * sin(2 * PI * 7200 * t)
                        if (addHat) sample += 0.16 * sin(2 * PI * 12000 * t)
                        (sample * exp(-50 * t) * 32767).roundToInt().toShort()
                    }
                    dsp.push(pcm, hop)
                    dsp.analyze(i * 1000L * hop / rate, 1.35, gains, 1.0, 1.0, 1.0)
                    if (dsp.hatHit) hats++
                    if (dsp.snareHit) snares++
                }
                assertEquals("$rate $addHat", 1, snares)
                assertEquals("$rate $addHat", if (addHat) 1 else 0, hats)
            }
        }
    }

    @Test fun quietDrumRolls() {
        for (rate in listOf(44100, 48000, 96000)) {
            val size = if (rate == 96000) 4096 else 2048
            val hop = (rate * 512.0 / 48000).roundToInt()
            for (hat in listOf(false, true)) {
                val dsp = AudioSpectrum(rate, size, true)
                val hits = mutableListOf<Double>()
                for (i in 0 until rate * 2 / hop) {
                    val pcm = ShortArray(hop) {
                        val t = (i * hop + it).toDouble() / rate
                        var sample = 0.45 * sin(2 * PI * 50 * t)
                        for (j in 0 until 12) {
                            val u = max(0.0, t - (0.35 + j * 0.1))
                            val amp = if (j % 4 == 0) 0.30 else 0.045
                            val pulse = if (hat) sin(2 * PI * 8700 * u)
                                else 0.55 * sin(2 * PI * 220 * u) + 0.45 * sin(2 * PI * 3200 * u)
                            sample += amp * pulse * exp(-60 * u)
                        }
                        (sample * 32767).roundToInt().toShort()
                    }
                    dsp.push(pcm, hop)
                    dsp.analyze(i * 1000L * hop / rate, 1.35, gains, 1.0, 1.0, 1.0)
                    assertFalse("cross-trigger $rate $hat $i", if (hat) dsp.snareHit else dsp.hatHit)
                    if (dsp.hatHit || dsp.snareHit) hits.add((i + 1.0) * hop / rate)
                }
                assertEquals("$rate $hat $hits", 12, hits.size)
                for ((i, hit) in hits.withIndex()) assertTrue("$rate $hat $hits", hit - (0.35 + i * 0.1) in 0.0..0.05)
            }
        }
    }

    @Test fun systemCaptureUsesDeviceRate() {
        for (rate in listOf(44100, 48000, 96000)) {
            for (hz in listOf(32, 50, 110, 150, 220, 1000, 3200, 8100)) {
                val dsp = AudioSpectrum(rate, 1024, false)
                var sub = 0.0
                for (i in 0..15) {
                    dsp.snapshot(ByteArray(1024) {
                        (128 + 70 * sin(2 * PI * hz * it / rate + i * 0.41)).roundToInt().toByte()
                    })
                    dsp.analyze(i * 50L, 1.35, gains, 1.0, 1.0, 1.0)
                    if (i > 6 && hz <= 220) assertFalse("steady system kick $rate $hz $i", dsp.kickHit)
                    sub += dsp.sub / 16
                }
                if (hz <= 50) assertTrue("$rate $hz $sub", sub > 0.65)
                if (hz == 110) assertTrue("$rate $hz $sub", sub < 0.32)
                if (hz >= 150) assertTrue("$rate $hz $sub", sub < 0.15)
                if (hz >= 1000) assertEquals(1, dsp.bands.count { it > 0.8 })
            }
        }
    }
}
