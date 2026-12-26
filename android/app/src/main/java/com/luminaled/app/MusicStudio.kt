package com.luminaled.app

import org.json.JSONArray
import org.json.JSONObject
import java.util.ArrayDeque
import java.util.Calendar
import kotlin.math.*

internal class MusicStudio {
    companion object {
        val channels = linkedMapOf(
            "sub" to "#ff253e", "kick" to "#ff6d38", "snare" to "#b17cff", "vocal" to "#624bff",
            "closed_hat" to "#00bdff", "open_hat" to "#58fff0", "ride" to "#72a6ff", "crash" to "#ffffff"
        )
        val mac = Regex("(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
        private const val MAX_PRESETS = 24
    }

    data class Strip(val address: String, val name: String, val role: String, val delayMs: Int) {
        fun json() = JSONObject().put("address", address).put("name", name).put("role", role).put("delay_ms", delayMs)
    }

    private data class Channel(val rgb: Triple<Int, Int, Int>, val gain: Double, val release: Int)
    private data class Frame(val at: Long, val rgb: Triple<Int, Int, Int>, val levels: DoubleArray)
    private data class TimedColor(val at: Long, val rgb: Triple<Double, Double, Double>)
    private var mixer = false
    private var screenMix = 0.0
    private var screen: Triple<Double, Double, Double>? = null
    @Volatile var strips: List<Strip> = emptyList()
        private set
    private var settings = JSONObject()
    private var mixChannels = emptyList<Channel>()
    private val levels = DoubleArray(channels.size)
    private val history = ArrayDeque<Frame>()
    private val recording = mutableListOf<Frame>()
    private var recordingActive = false
    private var lastFrame = 0L
    private val nightColors = mutableMapOf<String, TimedColor>()
    private val delays = mutableMapOf<String, ArrayDeque<TimedColor>>()

    init { configure(JSONObject()) }

    private fun normalizeChannels(requested: JSONObject): JSONObject {
        val normalized = JSONObject()
        for ((id, default) in channels) {
            val item = requested.optJSONObject(id) ?: JSONObject()
            val color = item.optString("color").takeIf { it.matches(Regex("#[0-9a-fA-F]{6}")) } ?: default
            val gain = item.optDouble("gain", if (id == "vocal") 0.6 else 1.0)
                .takeIf { it.isFinite() }?.coerceIn(0.0, 2.0) ?: 1.0
            val release = item.optInt("release_ms", 90).coerceIn(15, 1200)
            normalized.put(id, JSONObject().put("color", color).put("gain", gain).put("release_ms", release))
        }
        return normalized
    }

    @Synchronized fun configure(config: JSONObject, restorePresets: Boolean = false): JSONObject {
        mixer = config.optBoolean("mixer")
        screenMix = (config.optDouble("screen_mix", 0.0).takeIf { it.isFinite() } ?: 0.0).coerceIn(0.0, 1.0)
        val night = config.optJSONObject("night") ?: JSONObject()
        val channelJson = normalizeChannels(config.optJSONObject("channels") ?: JSONObject())
        mixChannels = channels.keys.map { id ->
            val item = channelJson.getJSONObject(id)
            Channel(ColorMath.hexToRgb(item.getString("color")), item.getDouble("gain"), item.getInt("release_ms"))
        }
        val presets = if (restorePresets) {
            val stored = config.optJSONObject("presets") ?: JSONObject()
            val restored = JSONObject()
            for (key in stored.keys()) {
                val name = key.trim()
                val preset = stored.optJSONObject(key) ?: continue
                if (name.length in 1..40) restored.put(name, normalizeChannels(preset))
                if (restored.length() == MAX_PRESETS) break
            }
            restored
        } else settings.optJSONObject("presets") ?: JSONObject()
        val entries = config.optJSONArray("strips") ?: JSONArray()
        strips = (0 until min(3, entries.length())).mapNotNull { i ->
            val item = entries.optJSONObject(i) ?: return@mapNotNull null
            val address = item.optString("address").uppercase()
            if (!mac.matches(address)) return@mapNotNull null
            val role = item.optString("role").takeIf { it in listOf("mirror", "screen", "bass", "drums") } ?: "mirror"
            Strip(address, item.optString("name").take(80), role, item.optInt("delay_ms").coerceIn(0, 500))
        }.distinctBy { it.address }
        val ceiling = night.optDouble("brightness", 0.25).takeIf { it.isFinite() } ?: 0.25
        settings = JSONObject()
            .put("mixer", mixer).put("screen_mix", screenMix).put("channels", channelJson)
            .put("night", JSONObject().put("enabled", night.optBoolean("enabled"))
                .put("start", night.optInt("start", 1320).coerceIn(0, 1439))
                .put("end", night.optInt("end", 420).coerceIn(0, 1439))
                .put("brightness", ceiling.coerceIn(0.01, 1.0))
                .put("fade_ms", night.optInt("fade_ms", 450).coerceIn(150, 2000)))
            .put("strips", JSONArray(strips.map { it.json() }))
            .put("presets", presets)
        return settings
    }

    @Synchronized fun editPreset(rawName: String, channels: JSONObject?): JSONObject {
        val name = rawName.trim()
        if (name.length !in 1..40) return JSONObject().put("error", "Введите название до 40 символов")
        val current = settings.getJSONObject("presets")
        val presets = JSONObject(current, current.keys().asSequence().toList().toTypedArray())
        if (channels == null) {
            presets.remove(name)
        } else {
            if (presets.has(name)) return JSONObject().put("error", "Пресет с таким названием уже есть")
            if (presets.length() >= MAX_PRESETS) return JSONObject().put("error", "Можно сохранить до 24 пресетов")
            presets.put(name, normalizeChannels(channels))
        }
        settings = JSONObject(settings, settings.keys().asSequence().toList().toTypedArray()).put("presets", presets)
        return JSONObject().put("presets", presets)
    }

    @Synchronized fun config(): JSONObject = settings
    @Synchronized fun setScreenColor(rgb: Triple<Double, Double, Double>?) { screen = rgb }
    @Synchronized fun usesScreen() = screenMix > 0 || strips.any { it.role == "screen" }

    @Synchronized fun reset(clearHistory: Boolean = false) {
        levels.fill(0.0)
        lastFrame = 0L
        if (clearHistory) history.clear()
        nightColors.clear()
        delays.clear()
        screen = null
        recordingActive = false
    }

    private fun blend(indices: IntArray): Triple<Double, Double, Double> {
        var r = 0.0
        var g = 0.0
        var b = 0.0
        var total = 0.0
        for (i in indices) {
            val cfg = mixChannels[i]
            val amount = levels[i] * cfg.gain
            r += cfg.rgb.first * amount
            g += cfg.rgb.second * amount
            b += cfg.rgb.third * amount
            total += amount
        }
        total = max(1.0, total)
        return Triple(r / total, g / total, b / total)
    }

    @Synchronized fun render(rgb: Triple<Double, Double, Double>, raw: DoubleArray, now: Long, solo: Boolean):
        Triple<Double, Double, Double> {
        val dt = if (lastFrame == 0L) 20L else (now - lastFrame).coerceIn(0L, 250L)
        lastFrame = now
        for (i in levels.indices) {
            levels[i] = max(raw[i], levels[i] * exp(-dt.toDouble() / mixChannels[i].release))
        }
        if (solo) return rgb
        val mixed = if (mixer) blend(intArrayOf(0, 1, 2, 3, 4, 5, 6, 7)) else rgb
        val screenColor = screen ?: return mixed
        val accent = maxOf(maxOf(mixed.first, mixed.second, mixed.third) / 255, levels[1] * 0.7, levels[2] * 0.55)
        val factor = screenMix * (0.25 + 0.75 * accent)
        return Triple(mixed.first * (1 - screenMix) + screenColor.first * factor,
            mixed.second * (1 - screenMix) + screenColor.second * factor,
            mixed.third * (1 - screenMix) + screenColor.third * factor)
    }

    @Synchronized fun limit(rgb: Triple<Double, Double, Double>, now: Long, output: String = "primary"):
        Triple<Double, Double, Double> {
        val night = settings.getJSONObject("night")
        if (night.getBoolean("enabled")) {
            val local = Calendar.getInstance()
            val minute = local.get(Calendar.HOUR_OF_DAY) * 60 + local.get(Calendar.MINUTE)
            val start = night.getInt("start")
            val duration = Math.floorMod(night.getInt("end") - start, 1440)
            if (duration == 0 || Math.floorMod(minute - start, 1440) < duration) {
                val cap = night.getDouble("brightness") * 255
                val scale = min(1.0, cap / maxOf(1.0, rgb.first, rgb.second, rgb.third))
                val prev = nightColors[output] ?: TimedColor(now - 20, Triple(0.0, 0.0, 0.0))
                val gain = 1 - exp(-max(0L, now - prev.at).toDouble() / night.getInt("fade_ms"))
                fun next(a: Double, b: Double) = min(cap, a + (b * scale - a) * gain)
                val result = Triple(next(prev.rgb.first, rgb.first), next(prev.rgb.second, rgb.second),
                    next(prev.rgb.third, rgb.third))
                nightColors[output] = TimedColor(now, result)
                return result
            }
        }
        nightColors.remove(output)
        return rgb
    }

    @Synchronized fun routedColor(strip: Strip, rgb: Triple<Double, Double, Double>, now: Long, mode: String):
        Triple<Double, Double, Double>? {
        if (mode == "solid") {
            delays.remove(strip.address)
            return rgb
        }
        val color = when {
            strip.role == "screen" -> screen ?: rgb
            mode == "audio" && strip.role == "bass" -> blend(intArrayOf(0, 1))
            mode == "audio" && strip.role == "drums" -> blend(intArrayOf(1, 2, 4, 5, 6, 7))
            else -> rgb
        }
        val queue = delays.getOrPut(strip.address) { ArrayDeque() }
        if (queue.size >= 128) queue.removeFirst()
        queue.addLast(TimedColor(now, color))
        val due = now - strip.delayMs
        if (queue.first.at > due) return null
        while (queue.size > 1 && queue.elementAt(1).at <= due) queue.removeFirst()
        return limit(queue.first.rgb, now, strip.address)
    }

    @Synchronized fun sample(rgb: Triple<Int, Int, Int>, raw: DoubleArray, now: Long) {
        val frame = Frame(now, rgb, raw)
        history.addLast(frame)
        while (history.size > 540 || history.first.at < now - 10000) history.removeFirst()
        if (recordingActive) {
            if (recording.isNotEmpty() && now - recording.first().at >= 60000) recordingActive = false
            else recording.add(frame)
        }
    }

    private fun frameJson(frames: Collection<Frame>): JSONObject {
        val start = frames.firstOrNull()?.at ?: 0
        return JSONObject().put("frames", JSONArray(frames.map { frame ->
            JSONArray(listOf(frame.at - start, frame.rgb.first, frame.rgb.second, frame.rgb.third) +
                frame.levels.map { round(it * 1000) / 1000 })
        }))
    }

    @Synchronized fun capture(action: String): JSONObject = when (action) {
        "start" -> {
            if (!recordingActive) recording.clear()
            recordingActive = true
            JSONObject().put("active", true)
        }
        "stop" -> {
            recordingActive = false
            frameJson(recording)
        }
        "recent" -> frameJson(history)
        else -> JSONObject().put("active", recordingActive)
    }
}
