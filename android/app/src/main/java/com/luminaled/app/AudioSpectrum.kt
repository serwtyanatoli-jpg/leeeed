package com.luminaled.app

import kotlin.math.*

/** PCM from AudioRecord is continuous. Visualizer delivers isolated snapshots. */
internal class AudioSpectrum(val rate: Int, val samples: Int, private val continuous: Boolean) {
    private val fast = Window(samples, if (continuous) samples else samples * 4)
    private val low = if (continuous) Window(samples * 4, samples * 4) else null
    private val history = DoubleArray(low?.length ?: samples)
    private val edges = intArrayOf(24,44,64,92,130,190,280,410,600,900,1350,2000,3000,4500,6500,9600,14800)
    val bands = DoubleArray(16)
    private val kick = Onset(115, 0.19)
    private val snare = Attack(1700, 5500)
    private val hat = Attack(6000, 14500)
    private val body = Attack(150, 440)
    private val midAttack = Attack(440, 1600)
    private var pendingSnare = false
    private var lastSnare = -1000L
    private val cymbals = Cymbals()
    private val detail = CymbalDetail()
    private var pendingLayered = false
    private var pendingDense = false
    private var reference = 0.025
    private var toneHz = 0.0
    private var toneAmplitude = 0.0
    private var lastTime = -1L
    var bass = 0.0
    var sub = 0.0
    var mid = 0.0
    var high = 0.0
    var vocal = 0.0
    var centroid = 0.0
    var kickHit = false
    var snareHit = false
    var hatHit = false
    var rideHit = false
    var crashHit = false
    var detailEvent: String? = null
    var elapsed = 1.0

    fun push(pcm: ShortArray, count: Int) {
        history.copyInto(history, 0, count)
        val start = history.size - count
        for (i in 0 until count) history[start + i] = pcm[i] / 32768.0
    }

    fun snapshot(bytes: ByteArray) {
        for (i in bytes.indices) history[i] = ((bytes[i].toInt() and 255) - 128) / 128.0
    }

    // At 96 kHz a 1024-sample snapshot spans only 10.7 ms. For a dominant
    // sinusoid, the average of its two neighbours at distance d equals
    // x[t] * cos(2πfd/rate). Fit that coefficient across the whole frame.
    // A large residual indicates a mixture, so keep its full spectrum.
    private fun refineLowNote() {
        val lag = min(rate / 650, samples / 4)
        if (lag < 1) return
        var energy = 0.0
        var cross = 0.0
        var neighbours = 0.0
        var slopePower = 0.0
        for (i in lag until samples - lag) {
            val x = history[i]
            val y = (history[i - lag] + history[i + lag]) * 0.5
            energy += x * x
            cross += x * y
            neighbours += y * y
            val slope = (history[i + lag] - history[i - lag]) * 0.5
            slopePower += slope * slope
        }
        if (energy < 0.001 * samples) return
        val cosine = (cross / energy).coerceIn(-1.0, 1.0)
        val residual = max(0.0, neighbours - cosine * cross) / energy
        if (residual >= 0.01) return
        val hz = acos(cosine) * rate / (2 * PI * lag)
        if (hz < edges.first() || hz >= edges[6]) return
        val band = edges.indexOfFirst { it > hz } - 1
        val confidence = (1 - 100 * residual).coerceIn(0.0, 1.0)
        // Below one cycle per frame, FFT level changes with phase even
        // at constant volume. Recover A² from sine and cosine components.
        val amplitude = sqrt((energy + slopePower / (1 - cosine * cosine)) / (samples - 2 * lag))
        if (confidence > 0.75) {
            toneHz = hz
            toneAmplitude = amplitude
        }
        for (i in 0..5) {
            val target = if (i == band) amplitude else 0.0
            bands[i] += (target - bands[i]) * confidence
        }
    }

    fun analyze(now: Long, sensitivity: Double, gains: DoubleArray,
                kickGain: Double, snareGain: Double, hatGain: Double,
                rideGain: Double = 1.0, crashGain: Double = 1.0,
                adaptive: Boolean = false, quiet: Boolean = false, neural: Boolean = false) {
        val dt = if (lastTime < 0) 0.01067 else (now - lastTime).coerceIn(1, 150) / 1000.0
        lastTime = now
        elapsed = dt / 0.01067
        fast.transform(history)
        low?.transform(history)
        var power = 0.0
        for (i in bands.indices) {
            val window = if (i < 6 && low != null) low else fast
            bands[i] = window.energy(edges[i], edges[i + 1])
            power += bands[i] * bands[i]
        }
        val previousHz = toneHz
        val previousAmplitude = toneAmplitude
        toneHz = 0.0
        toneAmplitude = 0.0
        if (!continuous && fast.energy(24, 280) > 0.85 * sqrt(power)) {
            refineLowNote()
            power = bands.sumOf { it * it }
        }
        val fastLevel = fast.energy(24, 14800)
        reference = maxOf(0.008, sqrt(power), fastLevel, reference * exp(-dt / 0.75))
        for (i in bands.indices) bands[i] *= gains[i]
        fun normalize(value: Double) = ((value / reference - 0.009) * sensitivity).coerceIn(0.0, 1.0)
        fun level(range: IntRange) = normalize(sqrt(range.sumOf { bands[it] * bands[it] }))
        sub = level(0..2)
        bass = level(0..4)
        mid = level(5..10)
        high = level(11..15)
        vocal = normalize(fast.energy(280, 2600))
        centroid = fast.centroid
        for (i in bands.indices) {
            bands[i] = (max(0.0, bands[i] / reference - 0.009) * sensitivity / 1.35).pow(0.65).coerceAtMost(1.0)
        }
        val kickFloor = maxOf(0.12 * reference, 0.18 * fastLevel, 0.26 * fast.energy(118, 280))
        val steadyTone = abs(toneHz - previousHz) < 5 && toneAmplitude <= previousAmplitude * 1.15
        val rejectTone = toneHz > 0 && (toneHz >= 118 || steadyTone)
        kickHit = kick.detect(35, 118, now, dt, if (rejectTone) 0.0 else sensitivity * kickGain, kickFloor)
        val (hatAdapt, snareAdapt) = if (adaptive) detail.adaptiveGain(high, mid, dt) else 1.0 to 1.0
        detectPercussion(now, dt, sensitivity, snareGain * snareAdapt, hatGain * hatAdapt, rideGain, crashGain, quiet)
        val cymbal = when { crashHit -> "crash"; rideHit -> "ride"; hatHit -> "hat"; else -> null }
        detailEvent = detail.step(now, dt, cymbal, hat.level, snare.level, fast.energy(9500, 14500),
            fast.spread(6000, 14500), reference, crashGain, neural, continuous)
    }

    private inner class Attack(private val lo: Int, private val hi: Int) {
        var level = 0.0
        var flux = 0.0
        var rise = 0.0
        var score = 0.0
        private var peak = 0.0

        fun update(decay: Double) {
            val current = fast.energy(lo, hi)
            val change = current - level
            level = current
            flux = fast.energy(lo, hi, true)
            peak = max(level, peak * decay)
            rise = change / max(level, 1e-6)
            val localPeak = if (rise > 0.55) min(peak, 2.4 * level) else peak
            val scale = maxOf(0.002, 0.025 * reference, 0.35 * level + 0.65 * localPeak)
            score = (0.45 * flux + 0.55 * change) / scale
        }
    }

    // One high-frequency onset feeds at most one envelope. With continuous
    // PCM, compare the attack to its spectrum about 20 ms later.
    private inner class Cymbals {
        private val recent = DoubleArray(3)
        private var position = 0
        private var last = -1000L
        private var lastCrash = -1000L
        private var pending = false
        private var bright = false
        private var score = 0.0
        private var background = 0.0
        private var high = 0.0
        private var snap = 0.0
        private var lowShare = 0.0
        private var priorSpread = 0.0

        fun detect(now: Long, edge: Boolean, strength: Double, bodySpread: Double,
                   hatGain: Double, rideGain: Double, crashGain: Double) {
            hatHit = false
            rideHit = false
            crashHit = false
            val h = hat
            val s = snare
            val previous = recent[position]
            recent[position] = h.level
            position = (position + 1) % recent.size
            if (!pending) {
                if (now - last < 50) return
                val swell = h.score * strength > 0.18 && h.rise > 0.15 && h.level > 0.022 * reference &&
                    kick.flux > 0.06 * reference && s.level > 0.045 * reference &&
                    fast.spread(6000, 14500) > 0.67
                if (!edge && !swell) return
                last = now
                background = previous
                lowShare = fast.energy(1700, 3300) / max(1e-6, s.level)
                bright = edge
                score = h.score * strength
                high = h.level
                snap = s.level
                pending = continuous
            }
            bright = bright || edge
            score = max(score, h.score * strength)
            if (continuous && now - last < 19) {
                priorSpread = fast.spread(6000, 14500)
                // Diffuse, isolated attacks don't need extra confirmation.
                if (bright && max(h.level, s.level) < 0.12 * reference &&
                    priorSpread > 0.81 && bodySpread > 0.78 && background < 0.14 * h.level) {
                    pending = false
                    hatHit = score * sqrt(hatGain) > 0.28
                    return
                }
                high = h.level
                snap = s.level
                return
            }
            pending = false
            if (now - last > 60) return
            val air = if (rate >= 29000) fast.energy(9500, 14500) else 0.0
            val low = fast.energy(1700, 3300)
            val spread = fast.spread(6000, 14500)
            val shift = lowShare - low / max(s.level, 1e-6)
            val growing = (kick.amplitude < 0.36 * reference || shift > 0.05) &&
                h.level > 1.10 * high && h.flux > 0.33 * h.level &&
                h.level > 0.10 * reference && low < 0.69 * s.level && bodySpread < 0.83 &&
                h.level < min(1.40 * s.level, 1.15 * midAttack.level)
            val accent = kick.amplitude > 0.45 * reference && air < 0.60 * h.level &&
                h.level > max(0.045 * reference, 1.02 * high) &&
                h.level < s.level && bodySpread > 0.58 && spread < 0.79 &&
                low < 0.66 * s.level && shift > 0.08
            val opening = kick.amplitude > 0.37 * reference && spread > 0.65 &&
                priorSpread > max(0.76, spread + 0.012) && air < 0.75 * h.level &&
                bodySpread > 0.56 && bodySpread < 0.855 && s.level > 0.05 * reference &&
                h.level > max(0.027 * reference, 0.83 * high) &&
                low < 0.70 * s.level && shift > 0.12 &&
                h.flux > 0.28 * h.level && h.flux < 0.61 * h.level
            val splash = kick.amplitude > 0.55 * reference && high > 1.4 * snap &&
                low < 0.45 * s.level && h.level > 0.14 * reference &&
                h.level > 0.54 * high &&
                spread > 0.73 && air > 0.60 * h.level && bodySpread > 0.58
            // Visualizer snapshots have gaps. Use only instantaneous evidence.
            val wash = !continuous && low < 0.64 * s.level && h.level > 0.10 * reference &&
                h.level < s.level && bodySpread > 0.58 && kick.amplitude > 0.35 * reference
            val bell = h.level > max(0.76 * high, 0.075 * reference) && bodySpread < 0.735 &&
                high > 1.04 * snap && air > 0.43 * h.level &&
                (background > 0.14 * high || h.level > 3 * midAttack.level) &&
                spread > 0.50 && spread < 0.835 && s.level > 0.1 * h.level
            val ringing = air < 0.71 * h.level && high < 0.95 * snap &&
                h.level > 0.32 * high && h.level < 0.94 * high && low > 0.72 * s.level &&
                h.flux < 0.26 * h.level && spread > 0.50 && spread < 0.855 &&
                background > 0.08 * high
            when {
                spread > 0.55 && spread < 0.82 && (growing || accent || opening || splash || wash) -> {
                    if (now - lastCrash < 200) return
                    lastCrash = now
                    crashHit = score * sqrt(crashGain) > 0.18
                }
                bell || ringing -> rideHit = score * sqrt(rideGain) > 0.28
                bright -> hatHit = score * sqrt(hatGain) > 0.28
            }
        }
    }

    // Same band envelope and transient tests as _Percussion in audio_sync.py.
    private fun detectPercussion(now: Long, dt: Double, sensitivity: Double,
                                 snareGain: Double, hatGain: Double,
                                 rideGain: Double, crashGain: Double, quiet: Boolean) {
        val decay = exp(-dt / 0.65)
        val s = snare
        val h = hat
        s.update(decay)
        h.update(decay)
        body.update(decay)
        midAttack.update(decay)
        val strength = (0.01067 / dt).coerceIn(1.0, 1.7) * sqrt(sensitivity / 1.35)
        val bright = h.flux > 0.4 * s.flux || h.level > 0.5 * s.level || h.rise > s.rise + 0.28
        var edge = h.level > max(0.0015, 0.008 * reference) &&
            h.rise > 0.15 && h.score * strength * sqrt(maxOf(hatGain, rideGain, crashGain)) > 0.28 &&
            bright && (h.rise > 0.35 || h.score > 0.35 || h.flux > 0.65 * s.flux)
        // A snare also excites 6–9.5 kHz. Confirm a coincident hat by
        // measuring the upper part of its attack when available.
        if (edge && rate >= 29000 && h.level <= 1.05 * s.level) {
            val share = if (h.flux > 0.8 * s.flux) 0.34 else 0.46
            edge = fast.energy(9500, 14500, true) > share * h.flux
        }
        val extra = quiet && !edge && hatGain > 0 && rate >= 29000 &&
            h.level > 0.008 * reference && h.level < 0.11 * reference && h.rise > 0.21 &&
            h.score * strength > 0.23 && h.flux > 0.65 * s.flux &&
            fast.energy(9500, 14500, true) > 0.52 * h.flux && fast.spread(6000, 14500) > 0.78
        val spread = fast.spread(1700, 5500)
        cymbals.detect(now, edge || extra, strength, spread,
            if (extra) min(2.0, hatGain * 1.48) else hatGain, rideGain, crashGain)

        val hasBody = body.score > 0.16 && body.flux + midAttack.flux > 1.5 * h.flux &&
            body.level > 0.4 * s.level
        val snap = s.flux > 1.6 * h.flux && s.level > 1.4 * midAttack.level && s.rise > 0.35
        val attack = s.score * strength * sqrt(snareGain)
        val candidate = attack > 0.17 && s.rise > 0.14 &&
            s.level > max(0.0015, 0.01 * reference) && (hasBody || snap) &&
            (s.rise > 0.45 || spread > 0.69) &&
            (kick.amplitude < 0.5 * body.level || kick.amplitude < 0.13 * reference ||
                body.flux > 2 * kick.flux)
        // Visualizer snapshots have gaps. Only continuous PCM has a reliable
        // next frame for rejecting kick clicks and cymbals.
        val confirm = (kick.amplitude < 1.1 * body.level || kick.amplitude < 0.18 * reference ||
            body.flux > 1.3 * kick.flux) &&
            (body.level > 0.68 * s.level || s.level > 1.4 * midAttack.level) &&
            (s.level > 0.75 * h.level || body.level > 2 * h.level)
        val layered = pendingLayered && kick.amplitude > 0.34 * reference &&
            midAttack.level > 0.20 * reference && body.level > 0.26 * reference &&
            s.level > maxOf(0.25 * reference, 0.28 * kick.amplitude, 0.68 * h.level)
        val dense = pendingDense && kick.amplitude > 0.55 * reference && h.level < 0.09 * reference &&
            min(body.level, midAttack.level) > 0.34 * reference && s.level > 0.15 * reference &&
            s.flux > 0.055 * reference
        snareHit = snareGain > 0 && now - lastSnare >= 73 &&
            (if (continuous) (pendingSnare && confirm) || layered || dense else candidate)
        pendingLayered = attack > 0.195 && s.rise > 0.115 && spread > 0.79 && body.score > 0.115 &&
            s.flux > 0.65 * h.flux && body.flux + midAttack.flux > 1.3 * h.flux
        pendingDense = attack > 0.145 && spread > 0.59 && kick.flux > 0.07 * reference &&
            midAttack.flux > 0.08 * reference && midAttack.level > 0.23 * reference &&
            body.score > 0.145 && s.level > max(0.065 * reference, 0.8 * h.level)
        if (snareHit) lastSnare = now
        pendingSnare = candidate
    }

    private inner class Onset(val cooldown: Long, val threshold: Double) {
        private var floor = 0.0
        var peak = 0.01
        var last = -1000L
        var amplitude = 0.0
        var flux = 0.0

        fun detect(lo: Int, hi: Int, now: Long, dt: Double, gain: Double, minimum: Double = 0.0): Boolean {
            amplitude = fast.energy(lo, hi)
            peak = maxOf(0.004, amplitude, peak * exp(-dt / 0.65))
            flux = fast.energy(lo, hi, true)
            val normalizedFlux = flux / max(peak, reference * 0.22) *
                (0.01067 / dt).coerceIn(0.65, 1.7)
            val limit = max(threshold, 2.8 * floor)
            floor += (min(normalizedFlux, 1.0) - floor) * (1 - exp(-dt / 0.24))
            if (gain <= 0 || now - last < cooldown || amplitude < maxOf(0.0015, reference * 0.035, minimum)
                || normalizedFlux * sqrt(gain / 1.35) < limit) return false
            last = now
            return true
        }
    }

    private inner class Window(val length: Int, size: Int) {
        private val re = DoubleArray(size)
        private val im = DoubleArray(size)
        private val window = DoubleArray(length) { i -> 0.5 * (1.0 - cos(2 * PI * i / (length - 1))) }
        private val scale = sqrt(4.0 / (size * window.sumOf { it * it }))
        private val hz = rate.toDouble() / size
        private val mag = DoubleArray(size / 2)
        private val energySum = DoubleArray(size / 2)
        private val riseSum = DoubleArray(size / 2)
        var centroid = 0.0

        fun transform(signal: DoubleArray) {
            for (i in window.indices) re[i] = signal[signal.size - length + i] * window[i]
            re.fill(0.0, length)
            im.fill(0.0)
            fft(re, im)
            var weighted = 0.0
            var total = 0.0
            for (i in 1 until mag.size) {
                val value = sqrt(re[i] * re[i] + im[i] * im[i]) * scale
                val rise = max(0.0, value - mag[i])
                energySum[i] = energySum[i - 1] + value * value
                riseSum[i] = riseSum[i - 1] + rise * rise
                mag[i] = value
                if (i * hz <= 14800) {
                    weighted += value * ((i * hz - 60) / 5500).coerceIn(0.0, 1.0)
                    total += value
                }
            }
            centroid = weighted / (total + 1e-6)
        }

        fun spread(lo: Int, hi: Int): Double {
            val first = ceil(lo / hz).toInt()
            val end = min(mag.size, ceil(hi / hz).toInt())
            var sum = 0.0
            var power = 0.0
            for (i in first until end) {
                sum += mag[i]
                power += mag[i] * mag[i]
            }
            return if (power < 1e-12) 0.0 else sum / sqrt((end - first) * power)
        }

        private fun integral(series: DoubleArray, frequency: Int): Double {
            val x = max(0.0, frequency / hz - 0.5)
            val index = x.toInt()
            if (index >= series.lastIndex) return series.last()
            return series[index] + (x - index) * (series[index + 1] - series[index])
        }

        fun energy(lo: Int, hi: Int, rise: Boolean = false): Double {
            val sums = if (rise) riseSum else energySum
            return sqrt(max(0.0, integral(sums, hi) - integral(sums, lo)))
        }
    }

    private fun fft(re: DoubleArray, im: DoubleArray) {
        val n = re.size
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) { j = j xor bit; bit = bit shr 1 }
            j = j xor bit
            if (i < j) {
                val tr = re[i]; re[i] = re[j]; re[j] = tr
                val ti = im[i]; im[i] = im[j]; im[j] = ti
            }
        }
        var len = 2
        while (len <= n) {
            val ang = -2.0 * PI / len
            val wlenRe = cos(ang); val wlenIm = sin(ang)
            var i = 0
            while (i < n) {
                var wRe = 1.0; var wIm = 0.0
                for (k in 0 until len / 2) {
                    val uRe = re[i + k]; val uIm = im[i + k]
                    val vRe = re[i + k + len / 2] * wRe - im[i + k + len / 2] * wIm
                    val vIm = re[i + k + len / 2] * wIm + im[i + k + len / 2] * wRe
                    re[i + k] = uRe + vRe; im[i + k] = uIm + vIm
                    re[i + k + len / 2] = uRe - vRe; im[i + k + len / 2] = uIm - vIm
                    val nRe = wRe * wlenRe - wIm * wlenIm
                    wIm = wRe * wlenIm + wIm * wlenRe
                    wRe = nRe
                }
                i += len
            }
            len = len shl 1
        }
    }
}
