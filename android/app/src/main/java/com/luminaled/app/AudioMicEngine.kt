package com.luminaled.app

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.Visualizer
import org.json.JSONArray
import org.json.JSONObject
import java.util.ArrayDeque
import kotlin.math.*

/**
 * Studio-grade Android Music Sync:
 * - "system" mode (default): attaches Android Visualizer(0) directly to the Global Output Mix!
 *   Reads music going to Bluetooth speakers, headphones, or phone speaker with ZERO microphone lag/noise.
 * - "mic" mode: low-latency AudioRecord microphone fallback if an OEM ROM restricts global mix.
 * - 6 studio reaction modes + Spectral Flux beat detector + 0..250ms BT speaker delay compensation.
 */
class AudioMicEngine(private val onRgb: (Int, Int, Int) -> Unit) {
    @Volatile var running = false
        private set
    @Volatile var lastError = ""
        private set
    @Volatile var activeSourceLabel = "🔊 Системный звук / BT-колонка"
        private set

    var sourceMode = "system"        // "system" (BT/speaker direct mix) | "mic"
    var paletteId = "new_year"
    var reactionMode = "bass_punch"  // bass_punch | freq_flow | beat_cycle | energy_glow | party_strobe | spectrum_hue
    var customBass = "#ff0026"
    var customMid = "#8c00ff"
    var customHigh = "#00b7ff"
    var sensitivity = 1.35
    var smoothing = 0.42
    var minFloor = 0.08
    var delayMs = 0
    var silenceReturn = true
    var silenceColor = "#1a1438"
    var usePaletteColors = true

    @Volatile var bassVal = 0.0
    @Volatile var midVal = 0.0
    @Volatile var highVal = 0.0
    @Volatile var beatVal = 0.0
    @Volatile var kickVal = 0.0
    @Volatile var snareVal = 0.0
    @Volatile var hatVal = 0.0
    @Volatile var dropVal = 0.0
    @Volatile var bandsVal: DoubleArray = DoubleArray(16)

    private var thread: Thread? = null
    private var visualizer: Visualizer? = null

    private val validModes = listOf(
        "kick_only", "kick_snare", "bass_punch", "sub_808", "kick_invert", "drop_rush",
        "beat_cycle", "freq_flow", "vocal_spark", "party_strobe", "spectrum_hue", "energy_glow"
    )

    private val beatCycle = listOf(
        Triple(255, 8, 38), Triple(0, 88, 255), Triple(0, 235, 130),
        Triple(255, 135, 0), Triple(165, 0, 255), Triple(0, 225, 255), Triple(255, 0, 128)
    )

    private val palettes = mapOf(
        "new_year" to Triple("#ff0026", "#8c00ff", "#00b7ff"),
        "neon" to Triple("#ff007f", "#6e00ff", "#00f0ff"),
        "phonk" to Triple("#ff002b", "#9d00ff", "#eef6ff"),
        "acid" to Triple("#7cff00", "#7a00ff", "#00f0ff"),
        "fire" to Triple("#ff1500", "#ff6e00", "#ffe066"),
        "emerald" to Triple("#00ff99", "#00ccff", "#7a2cff"),
        "ice_club" to Triple("#0044ff", "#00e5ff", "#f0f8ff"),
        "rouge" to Triple("#e00034", "#ff2a85", "#5514ff"),
        "sunset" to Triple("#ff4522", "#ff0077", "#2244ff"),
        "gold_vip" to Triple("#ff9500", "#d400ff", "#fff4d6")
    )

    private val bandBins = arrayOf(
        1..1, 2..2, 3..3, 4..5, 6..7, 8..10, 11..14, 15..20,
        21..28, 29..38, 39..52, 53..70, 71..94, 95..126, 127..168, 169..220
    )

    // DSP runtime state (reset on start)
    private var peakB = 0.04; private var peakK = 0.04; private var peak808 = 0.04
    private var peakM = 0.035; private var peakV = 0.035; private var peakH = 0.022
    private var peakSn = 0.022; private var peakHt = 0.015
    private var bandPeaks = DoubleArray(16) { 0.028 }
    private var smBands = DoubleArray(16)
    private var smB = 0.0; private var sm808 = 0.0; private var smM = 0.0; private var smV = 0.0; private var smH = 0.0
    private var prevKickNorm = 0.0; private var prevSnareNorm = 0.0; private var prevHatNorm = 0.0
    private val kickFluxHist = ArrayDeque<Double>(28)
    private val snareFluxHist = ArrayDeque<Double>(28)
    private val hatFluxHist = ArrayDeque<Double>(20)
    private var beatIdx = 0
    private var lastKickMs = 0L
    private var lastSnareMs = 0L
    private var kickFlash = 0.0
    private var snareFlash = 0.0
    private var hatSpark = 0.0
    private var beatFlash = 0.0
    private var eFast = 0.0; private var eSlow = 0.0; private var dropHeat = 0.0
    private var curR = 0.0; private var curG = 0.0; private var curB = 0.0
    private var lastEmitMs = 0L
    private var lastSoundMs = 0L
    private val delayQ = ArrayDeque<Quad>(32)

    private data class Quad(val dueMs: Long, val r: Int, val g: Int, val b: Int)

    fun configure(cfg: JSONObject) {
        val wasRunning = running
        val oldSrc = sourceMode
        if (cfg.has("source_mode")) {
            val s = cfg.optString("source_mode", sourceMode)
            if (s == "system" || s == "mic") sourceMode = s
        }
        if (cfg.has("palette_id")) {
            val pid = cfg.optString("palette_id", paletteId)
            when (pid) {
                "beat_cycle" -> reactionMode = "beat_cycle"
                "spectrum" -> reactionMode = "spectrum_hue"
                else -> paletteId = pid
            }
        }
        if (cfg.has("reaction_mode")) {
            val rm = when (val raw = cfg.optString("reaction_mode", reactionMode)) {
                "wave" -> "freq_flow"
                "beat_flash" -> "bass_punch"
                "energy" -> "energy_glow"
                else -> raw
            }
            if (rm in validModes) {
                reactionMode = rm
            }
        }
        if (cfg.has("custom_bass")) customBass = cfg.optString("custom_bass", customBass)
        if (cfg.has("custom_mid")) customMid = cfg.optString("custom_mid", customMid)
        if (cfg.has("custom_high")) customHigh = cfg.optString("custom_high", customHigh)
        if (cfg.has("sensitivity")) sensitivity = cfg.optDouble("sensitivity", sensitivity).coerceIn(0.2, 3.5)
        if (cfg.has("smoothing")) smoothing = cfg.optDouble("smoothing", smoothing).coerceIn(0.05, 0.92)
        if (cfg.has("min_floor")) minFloor = cfg.optDouble("min_floor", minFloor).coerceIn(0.0, 0.4)
        if (cfg.has("delay_ms")) delayMs = cfg.optInt("delay_ms", delayMs).coerceIn(0, 250)
        if (cfg.has("silence_return")) silenceReturn = cfg.optBoolean("silence_return", silenceReturn)
        if (cfg.has("silence_color")) silenceColor = cfg.optString("silence_color", silenceColor)
        if (cfg.has("use_palette_colors")) usePaletteColors = cfg.optBoolean("use_palette_colors", usePaletteColors)

        if (wasRunning && oldSrc != sourceMode) {
            stop()
            start()
        }
    }

    fun getConfigJson(): JSONObject = JSONObject().apply {
        put("running", running)
        put("source_mode", sourceMode)
        put("palette_id", paletteId)
        put("reaction_mode", reactionMode)
        put("custom_bass", customBass)
        put("custom_mid", customMid)
        put("custom_high", customHigh)
        put("sensitivity", sensitivity)
        put("smoothing", smoothing)
        put("min_floor", minFloor)
        put("delay_ms", delayMs)
        put("silence_return", silenceReturn)
        put("silence_color", silenceColor)
        put("use_palette_colors", usePaletteColors)
        put("last_error", lastError)
        put("telemetry", getTelemetryJson())
    }

    fun getTelemetryJson(): JSONObject = JSONObject().apply {
        put("bass", bassVal)
        put("mid", midVal)
        put("high", highVal)
        put("beat", beatVal)
        put("kick", kickVal)
        put("snare", snareVal)
        put("hat", hatVal)
        put("drop", dropVal)
        put("device", activeSourceLabel)
        val arr = JSONArray()
        bandsVal.forEach { arr.put(it) }
        put("bands", arr)
    }

    private fun resetDsp() {
        peakB = 0.04; peakK = 0.04; peak808 = 0.04
        peakM = 0.035; peakV = 0.035; peakH = 0.022
        peakSn = 0.022; peakHt = 0.015
        bandPeaks = DoubleArray(16) { 0.028 }
        smBands = DoubleArray(16)
        smB = 0.0; sm808 = 0.0; smM = 0.0; smV = 0.0; smH = 0.0
        prevKickNorm = 0.0; prevSnareNorm = 0.0; prevHatNorm = 0.0
        kickFluxHist.clear(); snareFluxHist.clear(); hatFluxHist.clear()
        kickFlash = 0.0; snareFlash = 0.0; hatSpark = 0.0; beatFlash = 0.0
        eFast = 0.0; eSlow = 0.0; dropHeat = 0.0
        curR = 0.0; curG = 0.0; curB = 0.0
        lastSoundMs = System.currentTimeMillis()
        delayQ.clear()
    }

    @Synchronized
    fun start() {
        if (running) return
        running = true
        lastError = ""
        resetDsp()
        if (sourceMode == "system") {
            if (startSystemOutputVisualizer()) {
                activeSourceLabel = "🔊 Звук телефона / BT-колонки (без микрофона)"
                return
            }
            // Fallback seamlessly to microphone if OEM blocks Visualizer(0)
            activeSourceLabel = "🎤 Микрофон (системный поток недоступен)"
        } else {
            activeSourceLabel = "🎤 Микрофон телефона"
        }
        thread = Thread({ micLoop() }, "LeeeedMic").apply { isDaemon = true; start() }
    }

    @Synchronized
    fun stop() {
        running = false
        try {
            visualizer?.enabled = false
            visualizer?.release()
        } catch (_: Exception) {}
        visualizer = null
        thread?.interrupt()
        thread = null
        bassVal = 0.0; midVal = 0.0; highVal = 0.0; beatVal = 0.0
        kickVal = 0.0; snareVal = 0.0; hatVal = 0.0; dropVal = 0.0
        bandsVal = DoubleArray(16)
    }

    private fun startSystemOutputVisualizer(): Boolean {
        return try {
            val vis = Visualizer(0)
            val range = Visualizer.getCaptureSizeRange()
            val capSize = range[1].coerceAtMost(1024)
            vis.captureSize = capSize
            val maxRate = Visualizer.getMaxCaptureRate()
            vis.setDataCaptureListener(object : Visualizer.OnDataCaptureListener {
                override fun onWaveFormDataCapture(v: Visualizer?, waveform: ByteArray?, samplingRate: Int) {}
                override fun onFftDataCapture(v: Visualizer?, fftBytes: ByteArray?, samplingRate: Int) {
                    if (!running || fftBytes == null || fftBytes.size < 32) return
                    val nBins = fftBytes.size / 2
                    val mags = DoubleArray(nBins)
                    mags[0] = abs(fftBytes[0].toInt()).toDouble() / 128.0
                    for (k in 1 until nBins) {
                        val re = fftBytes[2 * k].toInt().toDouble() / 128.0
                        val im = fftBytes[2 * k + 1].toInt().toDouble() / 128.0
                        mags[k] = hypot(re, im)
                    }
                    processSpectrum(mags, nBins)
                }
            }, maxRate, false, true)
            vis.enabled = true
            visualizer = vis
            true
        } catch (e: Exception) {
            try { visualizer?.release() } catch (_: Exception) {}
            visualizer = null
            false
        }
    }

    private fun processSpectrum(mags: DoubleArray, nBins: Int) {
        fun bandRms(lo: Int, hi: Int): Double {
            val a = lo.coerceIn(1, nBins - 1)
            val b = hi.coerceIn(a, nBins - 1)
            var sum = 0.0
            for (k in a..b) sum += mags[k] * mags[k]
            return sqrt(sum / (b - a + 1))
        }

        val scale = nBins / 256.0
        val raw808 = bandRms(1, max(2, (3 * scale).toInt()))
        val rawK = bandRms(1, max(2, (4 * scale).toInt()))
        val rawB = bandRms(1, max(3, (5 * scale).toInt()))
        val rawM = bandRms(max(4, (6 * scale).toInt()), max(20, (44 * scale).toInt()))
        val rawV = bandRms(max(5, (8 * scale).toInt()), max(24, (56 * scale).toInt()))
        val rawSn = bandRms(max(18, (36 * scale).toInt()), min(nBins - 1, (118 * scale).toInt()))
        val rawH = bandRms(max(21, (45 * scale).toInt()), min(nBins - 1, (200 * scale).toInt()))
        val rawHt = bandRms(max(60, (125 * scale).toInt()), min(nBins - 1, (240 * scale).toInt()))
        val silent = (rawB + rawM + rawH) < 0.0018

        peakB = max(rawB, max(peakB * 0.986, 0.005))
        peakK = max(rawK, max(peakK * 0.988, 0.005))
        peak808 = max(raw808, max(peak808 * 0.987, 0.005))
        peakM = max(rawM, max(peakM * 0.986, 0.004))
        peakV = max(rawV, max(peakV * 0.986, 0.004))
        peakH = max(rawH, max(peakH * 0.986, 0.003))
        peakSn = max(rawSn, max(peakSn * 0.988, 0.003))
        peakHt = max(rawHt, max(peakHt * 0.986, 0.0025))

        val nb = if (silent) 0.0 else min(1.0, (rawB / peakB) * sensitivity)
        val nk = if (silent) 0.0 else min(1.0, (rawK / peakK) * sensitivity)
        val n808 = if (silent) 0.0 else min(1.0, (raw808 / peak808) * sensitivity)
        val nm = if (silent) 0.0 else min(1.0, (rawM / peakM) * sensitivity)
        val nv = if (silent) 0.0 else min(1.0, (rawV / peakV) * sensitivity)
        val nh = if (silent) 0.0 else min(1.0, (rawH / peakH) * sensitivity)
        val nsn = if (silent) 0.0 else min(1.0, (rawSn / peakSn) * sensitivity)
        val nht = if (silent) 0.0 else min(1.0, (rawHt / peakHt) * sensitivity)

        val sm = smoothing
        for (bi in 0 until 16) {
            val rng = bandBins[bi]
            val lo = max(1, (rng.first * scale).toInt())
            val hi = min(nBins - 1, max(lo, (rng.last * scale).toInt()))
            val v = bandRms(lo, hi)
            bandPeaks[bi] = max(v, max(bandPeaks[bi] * 0.986, 0.005))
            val nvBand = if (silent) 0.0 else min(1.0, (v / bandPeaks[bi]) * sensitivity)
            smBands[bi] = smBands[bi] * (sm * 0.65) + nvBand * (1.0 - sm * 0.65)
        }
        bandsVal = smBands.copyOf()

        val atk = 0.22
        val dec = max(0.24, sm)
        smB = smB * (if (nb > smB) atk else dec) + nb * (1.0 - if (nb > smB) atk else dec)
        sm808 = sm808 * (if (n808 > sm808) 0.18 else max(0.32, sm * 0.95)) + n808 * (1.0 - if (n808 > sm808) 0.18 else max(0.32, sm * 0.95))
        smM = smM * (if (nm > smM) atk else dec) + nm * (1.0 - if (nm > smM) atk else dec)
        smV = smV * (if (nv > smV) 0.28 else max(0.36, sm)) + nv * (1.0 - if (nv > smV) 0.28 else max(0.36, sm))
        smH = smH * (if (nh > smH) atk else dec) + nh * (1.0 - if (nh > smH) atk else dec)

        val nowMs = System.currentTimeMillis()
        if ((nb + nm + nh) > 0.05) lastSoundMs = nowMs
        val isLongSilence = silenceReturn && (nowMs - lastSoundMs) > 4000L

        val kickDecay = 0.62 + sm * 0.30
        val snareDecay = 0.56 + sm * 0.28
        val threshMult = max(0.75, 1.55 - (sensitivity - 1.0) * 0.26)

        // Volume-invariant Kick onset detector
        val kNorm = rawK / max(peakK, 1e-4)
        val kFlux = max(0.0, kNorm - prevKickNorm)
        prevKickNorm = kNorm
        if (kickFluxHist.size >= 28) kickFluxHist.removeFirst()
        kickFluxHist.addLast(kFlux)
        val kfMean = if (kickFluxHist.isNotEmpty()) kickFluxHist.average() else 0.0
        val isKick = !silent && kFlux > max(0.075, kfMean * (1.1 + threshMult * 0.55)) && nk > 0.25 && (nowMs - lastKickMs) > 150L
        if (isKick) {
            lastKickMs = nowMs
            beatIdx++
            kickFlash = 1.0
            beatFlash = 1.0
        } else {
            kickFlash = max(0.0, kickFlash * kickDecay)
            beatFlash = max(0.0, beatFlash * 0.80)
        }

        // Volume-invariant Snare / Clap onset detector
        val snNorm = rawSn / max(peakSn, 1e-4)
        val snFlux = max(0.0, snNorm - prevSnareNorm)
        prevSnareNorm = snNorm
        if (snareFluxHist.size >= 28) snareFluxHist.removeFirst()
        snareFluxHist.addLast(snFlux)
        val sfMean = if (snareFluxHist.isNotEmpty()) snareFluxHist.average() else 0.0
        val isSnare = !silent && !isKick && (nowMs - lastKickMs) > 45L &&
            snFlux > max(0.085, sfMean * (1.15 + threshMult * 0.55)) && nsn > 0.28 && (nowMs - lastSnareMs) > 160L
        if (isSnare) {
            lastSnareMs = nowMs
            snareFlash = 1.0
        } else {
            snareFlash = max(0.0, snareFlash * snareDecay)
        }

        // Hi-Hat sparkle
        val htNorm = rawHt / max(peakHt, 1e-4)
        val htFlux = max(0.0, htNorm - prevHatNorm)
        prevHatNorm = htNorm
        if (hatFluxHist.size >= 20) hatFluxHist.removeFirst()
        hatFluxHist.addLast(htFlux)
        val hfMean = if (hatFluxHist.isNotEmpty()) hatFluxHist.average() else 0.0
        if (!silent && htFlux > max(0.07, hfMean * 1.45) && nht > 0.22) {
            hatSpark = min(1.0, max(hatSpark, 0.65 + 0.35 * nht))
        } else {
            hatSpark = max(0.0, hatSpark * 0.68)
        }

        // Drop / Energy Surge tracker
        val eNow = 0.45 * nb + 0.35 * nm + 0.20 * nh
        eFast = eFast * 0.86 + eNow * 0.14
        eSlow = eSlow * 0.992 + eNow * 0.008
        val surge = ((eFast - eSlow * 1.08) * 3.2).coerceIn(0.0, 1.0)
        if (!silent && (surge > 0.25 || (isKick && eFast > 0.68))) {
            dropHeat = min(1.0, max(dropHeat, max(surge, if (isKick && eFast > 0.72) 0.85 else 0.0)))
        } else {
            dropHeat = max(0.0, dropHeat * 0.985)
        }

        bassVal = smB; midVal = smM; highVal = smH; beatVal = beatFlash
        kickVal = kickFlash; snareVal = snareFlash; hatVal = hatSpark; dropVal = dropHeat
        val level = max(smB, max(smM * 0.88, smH * 0.88))
        val fl = minFloor

        val (hb, hm, hh) = if (paletteId == "custom") Triple(customBass, customMid, customHigh)
        else palettes[paletteId] ?: palettes["new_year"]!!
        val cb = ColorMath.hexToRgb(hb)
        val cm = ColorMath.hexToRgb(hm)
        val ch = ColorMath.hexToRgb(hh)
        val sharpMode = reactionMode in listOf("kick_only", "kick_snare", "party_strobe", "drop_rush", "kick_invert")

        val (tr, tg, tb) = when {
            isLongSilence -> {
                val sc = ColorMath.hexToRgb(silenceColor)
                val breath = 0.72 + 0.28 * sin(nowMs / 950.0)
                val amp = max(fl, 0.26) * breath
                Triple(sc.first * amp, sc.second * amp, sc.third * amp)
            }
            reactionMode == "kick_only" -> {
                val baseCol = if (usePaletteColors) cb else beatCycle[beatIdx % beatCycle.size]
                val edge = max(0.0, (kickFlash - 0.72) / 0.28) * 0.26
                val col = ColorMath.lerpRgb(baseCol, if (usePaletteColors) ch else Triple(255, 255, 255), edge)
                val amp = max(fl * 0.65, min(1.0, kickFlash.pow(1.15)))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "kick_snare" -> {
                val (col, amp) = when {
                    kickFlash >= snareFlash && kickFlash > 0.08 -> cb to max(fl * 0.75, min(1.0, kickFlash.pow(1.1)))
                    snareFlash > 0.08 -> ch to max(fl * 0.75, min(1.0, snareFlash.pow(1.1)))
                    else -> cm to (fl * 0.75)
                }
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "sub_808" -> {
                val subE = min(1.0, sm808.pow(1.35) * 1.08)
                val col = ColorMath.lerpRgb(cb, cm, min(0.55, subE * 0.45 + kickFlash * 0.25))
                val amp = max(fl * 0.7, min(1.0, subE * 0.88 + kickFlash * 0.28))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "kick_invert" -> {
                val bgMix = ColorMath.lerpRgb(cm, ch, smH / (smM + smH + 1e-4))
                val col = ColorMath.lerpRgb(bgMix, cb, kickFlash * 0.55)
                val duck = 1.0 - 0.85 * kickFlash.pow(0.78)
                val baseAmp = max(0.32, min(1.0, 0.34 + 0.66 * level))
                val amp = max(fl * 0.5, min(1.0, baseAmp * duck))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "drop_rush" -> {
                if (dropHeat >= 0.32) {
                    val palC = if (usePaletteColors) listOf(cb, cm, ch)[beatIdx % 3] else beatCycle[beatIdx % beatCycle.size]
                    val col = ColorMath.lerpRgb(palC, Triple(255, 255, 255), min(0.45, kickFlash * dropHeat * 0.48))
                    val amp = max(fl, min(1.0, 0.32 + 0.68 * max(kickFlash, max(snareFlash * 0.85, level * 0.85))))
                    Triple(col.first * amp, col.second * amp, col.third * amp)
                } else {
                    val col = ColorMath.lerpRgb(cm, ch, smH / (smM + smH + 1e-4))
                    val amp = max(fl, min(0.52, 0.14 + 0.38 * level))
                    Triple(col.first * amp, col.second * amp, col.third * amp)
                }
            }
            reactionMode == "vocal_spark" -> {
                val melCol = ColorMath.lerpRgb(cm, cb, min(0.45, smB * 0.35))
                val col = ColorMath.lerpRgb(melCol, ch, min(1.0, hatSpark * 0.92))
                val amp = max(fl, min(1.0, 0.16 + 0.64 * smV + 0.36 * hatSpark))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "beat_cycle" -> {
                val c = if (usePaletteColors) listOf(cb, cm, ch)[beatIdx % 3] else beatCycle[beatIdx % beatCycle.size]
                val amp = max(fl, min(1.0, 0.22 + 0.78 * max(smB * 0.9, beatFlash)))
                Triple(c.first * amp, c.second * amp, c.third * amp)
            }
            reactionMode == "spectrum_hue" -> {
                val ratio = (smH / (smB + smM + smH + 1e-5)).coerceIn(0.0, 1.0)
                val amp = max(fl, min(1.0, level * 0.9 + beatFlash * 0.25))
                if (usePaletteColors) {
                    val pos = (ratio * 1.45).coerceIn(0.0, 1.0)
                    val col = if (pos <= 0.5) ColorMath.lerpRgb(cb, cm, pos * 2.0) else ColorMath.lerpRgb(cm, ch, (pos - 0.5) * 2.0)
                    Triple(col.first * amp, col.second * amp, col.third * amp)
                } else {
                    val hue = ((0.96 - ratio * 0.58) % 1.0 + 1.0) % 1.0
                    val c = ColorMath.hsvToRgb(hue, 0.96, amp)
                    Triple(c.first.toDouble(), c.second.toDouble(), c.third.toDouble())
                }
            }
            reactionMode == "bass_punch" -> {
                val bgMix = ColorMath.lerpRgb(cm, ch, smH / (smM + smH + 1e-4))
                val punch = min(1.0, max(kickFlash, smB.pow(1.6) * 0.95))
                val col = ColorMath.lerpRgb(bgMix, cb, punch)
                val amp = max(fl, min(1.0, 0.16 + 0.52 * level + 0.48 * kickFlash))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "party_strobe" -> {
                val beatCol = if (usePaletteColors) listOf(cb, cm, ch)[beatIdx % 3] else beatCycle[beatIdx % beatCycle.size]
                val c = if (kickFlash > 0.35) beatCol else ch
                val amp = max(fl * 0.5, min(1.0, kickFlash.pow(1.2) + smH.pow(2.2) * 0.7))
                Triple(c.first * amp, c.second * amp, c.third * amp)
            }
            reactionMode == "energy_glow" -> {
                val col = ColorMath.lerpRgb(cb, ch, smH / (smB + smH + 1e-4))
                val amp = max(fl, min(1.0, 0.22 + 0.78 * level.pow(1.1)))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            else -> {
                // freq_flow softmax
                val wb = smB.pow(3.2); val wm = smM.pow(3.2); val wh = smH.pow(3.2)
                val ws = wb + wm + wh
                if (ws < 1e-5) {
                    val idle = ColorMath.lerpRgb(cb, ch, 0.5)
                    Triple(idle.first * fl, idle.second * fl, idle.third * fl)
                } else {
                    val mr = (cb.first * wb + cm.first * wm + ch.first * wh) / ws
                    val mg = (cb.second * wb + cm.second * wm + ch.second * wh) / ws
                    val mb = (cb.third * wb + cm.third * wm + ch.third * wh) / ws
                    val amp = max(fl, min(1.0, level * 0.88 + beatFlash * 0.28))
                    Triple(mr * amp, mg * amp, mb * amp)
                }
            }
        }

        val rising = (tr + tg + tb) > (curR + curG + curB)
        val k = when {
            sharpMode && (kickFlash > 0.75 || snareFlash > 0.75) && (rising || reactionMode == "kick_invert") -> 0.05
            sharpMode && rising -> sm * 0.18
            sharpMode -> sm * 0.42
            else -> sm * (if (beatFlash > 0.6 && rising) 0.25 else 0.58)
        }
        curR = curR * k + tr * (1.0 - k)
        curG = curG * k + tg * (1.0 - k)
        curB = curB * k + tb * (1.0 - k)

        if (nowMs - lastEmitMs >= 20L) {
            lastEmitMs = nowMs
            val r = curR.roundToInt().coerceIn(0, 255)
            val g = curG.roundToInt().coerceIn(0, 255)
            val b = curB.roundToInt().coerceIn(0, 255)
            if (delayMs > 5) {
                if (delayQ.size >= 32) delayQ.removeFirst()
                delayQ.addLast(Quad(nowMs + delayMs, r, g, b))
                var due: Quad? = null
                while (delayQ.isNotEmpty() && delayQ.first().dueMs <= nowMs) {
                    due = delayQ.removeFirst()
                }
                if (due != null) onRgb(due.r, due.g, due.b)
            } else {
                delayQ.clear()
                onRgb(r, g, b)
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun micLoop() {
        val sampleRate = 22050
        val fftSize = 512
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        var recorder: AudioRecord? = null
        try {
            recorder = AudioRecord(
                MediaRecorder.AudioSource.MIC,
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                max(minBuf, fftSize * 4)
            )
            if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                lastError = "Нет доступа к микрофону. Разрешите запись звука в настройках Android."
                running = false
                return
            }
            recorder.startRecording()

            val pcm = ShortArray(fftSize)
            val re = DoubleArray(fftSize)
            val im = DoubleArray(fftSize)
            val window = DoubleArray(fftSize) { i -> 0.5 * (1.0 - cos(2.0 * PI * i / (fftSize - 1))) }
            val mags = DoubleArray(fftSize / 2)

            while (running) {
                val read = recorder.read(pcm, 0, fftSize)
                if (read < fftSize) continue
                for (i in 0 until fftSize) {
                    re[i] = (pcm[i] / 32768.0) * window[i]
                    im[i] = 0.0
                }
                fft(re, im)
                for (k in 0 until fftSize / 2) {
                    mags[k] = hypot(re[k], im[k]) / (fftSize * 0.5)
                }
                processSpectrum(mags, fftSize / 2)
            }
        } catch (e: Exception) {
            lastError = "Ошибка микрофона: ${e.message}"
            running = false
        } finally {
            try { recorder?.stop() } catch (_: Exception) {}
            try { recorder?.release() } catch (_: Exception) {}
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
