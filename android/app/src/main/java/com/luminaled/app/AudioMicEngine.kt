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

/** Music lighting from the global mix or continuous microphone PCM. */
class AudioMicEngine(private val yandex: YandexMusic,
                     private val onFrame: (Triple<Int, Int, Int>, DoubleArray, Boolean) -> Unit) {
    fun yandexRequest(request: JSONObject) = yandex.request(request, running, validModes)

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
    @Volatile var rideVal = 0.0
    @Volatile var crashVal = 0.0
    @Volatile var dropVal = 0.0
    @Volatile var bandsVal: DoubleArray = DoubleArray(16)

    @Volatile private var thread: Thread? = null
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

    @Volatile private var bandGains = DoubleArray(16) { 1.0 }
    @Volatile private var kickGain = 1.0
    @Volatile private var snareGain = 1.0
    @Volatile private var hatGain = 1.0
    @Volatile private var rideGain = 1.0
    @Volatile private var crashGain = 1.0
    @Volatile private var subKick = true
    @Volatile private var adaptivePercussion = false
    @Volatile private var quietPercussion = false
    @Volatile private var neuralCymbals = false
    @Volatile private var soloBand = -1
    @Volatile private var subVal = 0.0
    private val smBands = DoubleArray(16)
    private var smB = 0.0
    private var sm808 = 0.0
    private var smM = 0.0
    private var smV = 0.0
    private var smH = 0.0
    private var beatIdx = 0
    private var kickFlash = 0.0
    private var snareFlash = 0.0
    private var hatSpark = 0.0
    private var rideSpark = 0.0
    private var crashSpark = 0.0
    @Volatile private var closedHatSpark = 0.0
    @Volatile private var openHatSpark = 0.0
    @Volatile private var detailRide = 0.0
    @Volatile private var detailCrash = 0.0
    @Volatile private var vocalVal = 0.0
    private var beatFlash = 0.0
    private var eFast = 0.0; private var eSlow = 0.0; private var dropHeat = 0.0
    private var curR = 0.0; private var curG = 0.0; private var curB = 0.0
    private var lastEmitMs = 0L
    private var lastSoundMs = 0L
    private val delayQ = ArrayDeque<Quad>(32)

    private data class Quad(val dueMs: Long, val rgb: Triple<Int, Int, Int>, val levels: DoubleArray, val solo: Boolean)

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

        cfg.optJSONArray("band_gains")?.takeIf { it.length() == 16 }?.let { values ->
            bandGains = DoubleArray(16) { values.optDouble(it, 1.0).coerceIn(0.0, 2.0) }
        }
        kickGain = cfg.optDouble("kick_gain", kickGain).coerceIn(0.0, 2.0)
        snareGain = cfg.optDouble("snare_gain", snareGain).coerceIn(0.0, 2.0)
        hatGain = cfg.optDouble("hat_gain", hatGain).coerceIn(0.0, 2.0)
        rideGain = cfg.optDouble("ride_gain", rideGain).coerceIn(0.0, 2.0)
        crashGain = cfg.optDouble("crash_gain", crashGain).coerceIn(0.0, 2.0)
        subKick = cfg.optBoolean("sub_kick", subKick)
        adaptivePercussion = cfg.optBoolean("adaptive_percussion", adaptivePercussion)
        quietPercussion = cfg.optBoolean("quiet_percussion", quietPercussion)
        neuralCymbals = cfg.optBoolean("neural_cymbals", neuralCymbals)
        soloBand = cfg.optInt("solo_band", soloBand).takeIf { it in 0..15 } ?: -1
        if (wasRunning && oldSrc != sourceMode) {
            stop()
            start()
        }
    }

    fun getConfigJson(): JSONObject = JSONObject().apply {
        put("running", running)
        put("source_mode", sourceMode)
        put("palette_id", paletteId)
        put("palettes", JSONObject().apply {
            for ((id, colors) in palettes) {
                put(id, JSONObject().put("bass", colors.first).put("mid", colors.second).put("high", colors.third))
            }
        })
        put("reaction_mode", reactionMode)
        put("custom_bass", customBass)
        put("custom_mid", customMid)
        put("custom_high", customHigh)
        put("band_gains", JSONArray(bandGains.toList()))
        put("kick_gain", kickGain)
        put("snare_gain", snareGain)
        put("hat_gain", hatGain)
        put("ride_gain", rideGain)
        put("crash_gain", crashGain)
        put("sub_kick", subKick)
        put("adaptive_percussion", adaptivePercussion)
        put("quiet_percussion", quietPercussion)
        put("neural_cymbals", neuralCymbals)
        put("solo_band", soloBand)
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
        put("closed_hat", closedHatSpark)
        put("open_hat", openHatSpark)
        put("studio_ride", detailRide)
        put("studio_crash", detailCrash)
        put("vocal", vocalVal)
        put("sub", subVal)
        put("bass", bassVal)
        put("mid", midVal)
        put("high", highVal)
        put("beat", beatVal)
        put("kick", kickVal)
        put("snare", snareVal)
        put("hat", hatVal)
        put("ride", rideVal)
        put("crash", crashVal)
        put("drop", dropVal)
        put("device", activeSourceLabel)
        val arr = JSONArray()
        bandsVal.forEach { arr.put(it) }
        put("bands", arr)
    }

    private fun resetDsp() {
        closedHatSpark = 0.0; openHatSpark = 0.0; detailRide = 0.0; detailCrash = 0.0
        smBands.fill(0.0)
        smB = 0.0; sm808 = 0.0; smM = 0.0; smV = 0.0; smH = 0.0
        beatIdx = 0
        lastEmitMs = 0
        kickFlash = 0.0; snareFlash = 0.0; hatSpark = 0.0; rideSpark = 0.0; crashSpark = 0.0; beatFlash = 0.0
        eFast = 0.0; eSlow = 0.0; dropHeat = 0.0
        curR = 0.0; curG = 0.0; curB = 0.0
        lastSoundMs = android.os.SystemClock.elapsedRealtime()
        delayQ.clear()
    }

    @Synchronized
    fun start() {
        if (running) return
        running = true
        yandex.refresh(true)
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
        thread = Thread({ micLoop() }, "LeeeedMic").apply { isDaemon = true }
        thread?.start()
    }

    @Synchronized
    fun stop() {
        running = false
        yandex.refresh(false)
        try {
            visualizer?.enabled = false
            visualizer?.release()
        } catch (_: Exception) {}
        visualizer = null
        soloBand = -1
        subVal = 0.0
        thread?.interrupt()
        thread = null
        bassVal = 0.0; midVal = 0.0; highVal = 0.0; beatVal = 0.0
        kickVal = 0.0; snareVal = 0.0; hatVal = 0.0; rideVal = 0.0; crashVal = 0.0; dropVal = 0.0
        bandsVal = DoubleArray(16)
    }

    private fun startSystemOutputVisualizer(): Boolean {
        return try {
            val vis = Visualizer(0)
            visualizer = vis
            val capSize = Visualizer.getCaptureSizeRange()[1]
            vis.captureSize = capSize
            var analyzer: AudioSpectrum? = null
            val status = vis.setDataCaptureListener(object : Visualizer.OnDataCaptureListener {
                override fun onWaveFormDataCapture(v: Visualizer?, waveform: ByteArray?, samplingRate: Int) {
                    if (!running || v !== visualizer || waveform == null || waveform.size != capSize) return
                    // Visualizer reports millihertz, and callbacks may have gaps.
                    val rate = samplingRate / 1000
                    if (rate <= 0) return
                    val dsp = analyzer?.takeIf { it.rate == rate }
                        ?: AudioSpectrum(rate, capSize, false).also { analyzer = it }
                    dsp.snapshot(waveform)
                    processSpectrum(dsp)
                }
                override fun onFftDataCapture(v: Visualizer?, data: ByteArray?, samplingRate: Int) {}
            }, Visualizer.getMaxCaptureRate(), true, false)
            check(status == Visualizer.SUCCESS)
            vis.enabled = true
            visualizer = vis
            true
        } catch (e: Exception) {
            try { visualizer?.release() } catch (_: Exception) {}
            visualizer = null
            false
        }
    }

    private fun processSpectrum(dsp: AudioSpectrum) {
        val nowMs = android.os.SystemClock.elapsedRealtime()
        dsp.analyze(nowMs, sensitivity, bandGains, kickGain, snareGain, hatGain, rideGain, crashGain,
            adaptivePercussion, quietPercussion, neuralCymbals)
        val track = yandex.track?.takeIf { it.playing }
        val auto = track != null && yandex.mode == "auto"
        val sm = if (auto) track!!.analysis.smoothing else smoothing
        val frames = dsp.elapsed
        val retention = (sm * 0.65).pow(frames)
        for (i in smBands.indices) smBands[i] += (dsp.bands[i] - smBands[i]) * (1 - retention)
        bandsVal = smBands.copyOf()
        fun envelope(old: Double, target: Double): Double {
            val retain = if (target > old) 0.2 else max(0.24, sm)
            return target + (old - target) * retain.pow(frames)
        }
        smB = envelope(smB, dsp.bass)
        sm808 = envelope(sm808, dsp.sub)
        smM = envelope(smM, dsp.mid)
        smV = envelope(smV, dsp.vocal)
        vocalVal = smV
        smH = envelope(smH, dsp.high)
        subVal = sm808
        if (dsp.bass + dsp.mid + dsp.high > 0.05) lastSoundMs = nowMs
        val isLongSilence = silenceReturn && nowMs - lastSoundMs > 4000L

        if (dsp.kickHit) beatIdx++
        kickFlash = if (dsp.kickHit) 1.0 else kickFlash * (0.62 + sm * 0.30).pow(frames)
        beatFlash = if (dsp.kickHit) 1.0 else beatFlash * 0.8.pow(frames)
        snareFlash = if (dsp.snareHit) 1.0 else snareFlash * (0.56 + sm * 0.28).pow(frames)
        hatSpark = if (dsp.hatHit) 1.0 else hatSpark * 0.68.pow(frames)
        rideSpark = if (dsp.rideHit) 1.0 else rideSpark * 0.84.pow(frames)
        crashSpark = if (dsp.crashHit) 1.0 else crashSpark * 0.93.pow(frames)
        closedHatSpark = if (dsp.detailEvent == "closed_hat" && hatGain > 0) 1.0 else closedHatSpark * 0.62.pow(frames)
        openHatSpark = if (dsp.detailEvent == "open_hat" && hatGain > 0) 1.0 else openHatSpark * 0.87.pow(frames)
        detailRide = if (dsp.detailEvent == "ride" && rideGain > 0) 1.0 else detailRide * 0.84.pow(frames)
        detailCrash = if (dsp.detailEvent == "crash" && crashGain > 0) 1.0 else detailCrash * 0.93.pow(frames)
        val intensity = 0.45 * dsp.bass + 0.35 * dsp.mid + 0.20 * dsp.high
        val seconds = frames * 0.01067
        eFast += (intensity - eFast) * (1 - exp(-seconds / 0.075))
        eSlow += (intensity - eSlow) * (1 - exp(-seconds / 1.6))
        val surge = (eFast - eSlow * 1.2) * 2.5
        dropHeat = if (dsp.kickHit && eSlow > 0.08 && surge > 0.25)
            max(dropHeat, min(1.0, surge)) else dropHeat * exp(-seconds / 0.55)

        bassVal = smB; midVal = smM; highVal = smH; beatVal = beatFlash
        kickVal = kickFlash; snareVal = snareFlash; hatVal = hatSpark; rideVal = rideSpark; crashVal = crashSpark; dropVal = dropHeat
        val level = max(smB, max(smM * 0.88, smH * 0.88))
        val fl = minFloor

        track?.analysis?.step(nowMs, smB, sm808, smM, smH, dsp.kickHit, dsp.snareHit, dropHeat)
        val reactionMode = if (auto) track!!.pin ?: track.analysis.style else this.reactionMode
        val usePaletteColors = track?.colors != null || this.usePaletteColors
        val (hb, hm, hh) = track?.colors ?: if (paletteId == "custom") Triple(customBass, customMid, customHigh)
        else palettes[paletteId] ?: palettes["new_year"]!!
        val cb = ColorMath.hexToRgb(hb)
        val cm = ColorMath.hexToRgb(hm)
        val ch = ColorMath.hexToRgb(hh)
        val sharpMode = reactionMode in listOf("kick_only", "kick_snare", "party_strobe", "drop_rush", "kick_invert")

        val selected = soloBand
        val (tr, tg, tb) = when {
            selected in smBands.indices -> {
                val color = if (selected < 5) cb else if (selected < 11) cm else ch
                val amount = smBands[selected]
                Triple(color.first * amount, color.second * amount, color.third * amount)
            }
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
                val accent = if (subKick) kickFlash else 0.0
                val subE = min(1.0, sm808.pow(1.35) * 1.08)
                val col = ColorMath.lerpRgb(cb, cm, min(0.55, subE * 0.45 + accent * 0.25))
                val amp = max(fl * 0.7, min(1.0, subE * 0.88 + accent * 0.28))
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
                val rideCol = ColorMath.lerpRgb(melCol, ColorMath.lerpRgb(cm, ch, 0.55), rideSpark)
                val hatCol = ColorMath.lerpRgb(rideCol, ch, 0.92 * hatSpark)
                val col = ColorMath.lerpRgb(hatCol, Triple(255, 255, 255), 0.78 * crashSpark)
                val accent = maxOf(0.36 * hatSpark, 0.50 * rideSpark, 0.78 * crashSpark)
                val amp = max(fl, min(1.0, 0.16 + 0.64 * smV + accent))
                Triple(col.first * amp, col.second * amp, col.third * amp)
            }
            reactionMode == "beat_cycle" -> {
                val c = if (usePaletteColors) listOf(cb, cm, ch)[beatIdx % 3] else beatCycle[beatIdx % beatCycle.size]
                val amp = max(fl, min(1.0, 0.22 + 0.78 * max(smB * 0.9, beatFlash)))
                Triple(c.first * amp, c.second * amp, c.third * amp)
            }
            reactionMode == "spectrum_hue" -> {
                val ratio = dsp.centroid
                val amp = max(fl, min(1.0, level * 0.9 + beatFlash * 0.25))
                if (usePaletteColors) {
                    val pos = (ratio * 1.65).coerceIn(0.0, 1.0)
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
            val frame = Quad(nowMs + delayMs, Triple(r, g, b),
                doubleArrayOf(sm808, kickFlash, snareFlash, smV, closedHatSpark, openHatSpark, detailRide, detailCrash),
                selected >= 0)
            if (delayMs > 5) {
                if (delayQ.size >= 32) delayQ.removeFirst()
                delayQ.addLast(frame)
                var due: Quad? = null
                while (delayQ.isNotEmpty() && delayQ.first().dueMs <= nowMs) {
                    due = delayQ.removeFirst()
                }
                if (due != null) onFrame(due.rgb, due.levels, due.solo)
            } else {
                delayQ.clear()
                onFrame(frame.rgb, frame.levels, frame.solo)
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun micLoop() {
        val sampleRate = 44100
        val hop = 512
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
                max(minBuf, hop * 8)
            )
            if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                lastError = "Нет доступа к микрофону. Разрешите запись звука в настройках Android."
                running = false
                return
            }
            recorder.startRecording()

            val pcm = ShortArray(hop)
            val dsp = AudioSpectrum(recorder.sampleRate, 2048, true)
            while (running && Thread.currentThread() === thread) {
                val read = recorder.read(pcm, 0, hop)
                if (!running || Thread.currentThread() !== thread) break
                check(read >= 0) { "AudioRecord: $read" }
                if (read == 0) continue
                dsp.push(pcm, read)
                processSpectrum(dsp)
            }
        } catch (e: Exception) {
            if (Thread.currentThread() !== thread) return
            lastError = "Ошибка микрофона: ${e.message}"
            running = false
        } finally {
            if (Thread.currentThread() === thread && !running) yandex.refresh(false)
            try { recorder?.stop() } catch (_: Exception) {}
            try { recorder?.release() } catch (_: Exception) {}
        }
    }
}
