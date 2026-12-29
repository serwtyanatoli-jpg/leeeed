package com.luminaled.app

import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Color
import android.media.MediaMetadata
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.service.notification.NotificationListenerService
import android.util.Base64
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.security.MessageDigest
import kotlin.math.abs
import kotlin.math.min
import kotlin.math.roundToInt

// Only used for media session access. No notification callbacks or notification storage.
class MusicAccessService : NotificationListenerService()

class YandexMusic(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("yandex_music", Context.MODE_PRIVATE)
    private val listener = ComponentName(ctx, MusicAccessService::class.java)
    private val sessions = ctx.getSystemService(MediaSessionManager::class.java)
    private var job: Job? = null
    @Volatile var mode = prefs.getString("mode", "off") ?: "off"
        private set
    data class Track(val key: String, val title: String, val artist: String, val playing: Boolean,
                     val art: String?, val colors: Triple<String, String, String>?, val pin: String?,
                     val analysis: AutoStyle)
    @Volatile var track: Track? = null
        private set
    @Volatile private var error = ""

    @Synchronized fun refresh(running: Boolean) {
        if (!running || mode == "off") {
            job?.cancel()
            job = null
            track = null
            error = ""
        } else if (job == null) {
            job = CoroutineScope(Dispatchers.IO).launch {
                while (isActive) {
                    var failure = ""
                    val next = try {
                        readTrack()
                    } catch (_: SecurityException) {
                        failure = "permission"
                        null
                    } catch (_: Exception) {
                        failure = "session"
                        null
                    }
                    synchronized(this@YandexMusic) {
                        if (isActive) {
                            track = next?.copy(pin = prefs.getString(next.key, null))
                            error = failure
                        }
                    }
                    delay(900)
                }
            }
        }
    }

    private fun readTrack(): Track? {
        val session = sessions.getActiveSessions(listener)
            .filter { it.packageName == "ru.yandex.music" }
            .maxByOrNull { it.playbackState?.state == PlaybackState.STATE_PLAYING } ?: return null
        val playing = session.playbackState?.state == PlaybackState.STATE_PLAYING
        val metadata = session.metadata ?: return null
        val title = metadata.getString(MediaMetadata.METADATA_KEY_TITLE)?.trim()?.take(256)
            ?.takeIf { it.isNotBlank() } ?: return null
        val artist = metadata.getString(MediaMetadata.METADATA_KEY_ARTIST).orEmpty().trim().take(256)
        val key = Base64.encodeToString(MessageDigest.getInstance("SHA-256")
            .digest("$artist\u0000$title".toByteArray()), Base64.NO_WRAP)
        val old = track?.takeIf { it.key == key }
        val analysis = old?.takeIf { it.playing == playing }?.analysis ?: AutoStyle()
        if (old?.art != null) return old.copy(playing = playing, analysis = analysis)
        val image = metadata.getBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART)
            ?: metadata.getBitmap(MediaMetadata.METADATA_KEY_ART)
            ?: metadata.getBitmap(MediaMetadata.METADATA_KEY_DISPLAY_ICON)
        val cover = image?.let { runCatching { artwork(it) }.getOrNull() }
        return Track(key, title, artist, playing, cover?.first, cover?.second, null, analysis)
    }

    private fun artwork(image: Bitmap): Pair<String, Triple<String, String, String>> {
        val small = Bitmap.createScaledBitmap(image, 160, 160, true)
        val out = ByteArrayOutputStream()
        check(small.compress(Bitmap.CompressFormat.JPEG, 85, out))
        val bins = FloatArray(24)
        val hsv = FloatArray(3)
        val pixels = Bitmap.createScaledBitmap(small, 40, 40, true)
        for (x in 0 until 40) for (y in 0 until 40) {
            Color.colorToHSV(pixels.getPixel(x, y), hsv)
            if (hsv[2] * 255 >= 35 && hsv[1] >= .2f)
                bins[(hsv[0] / 15).roundToInt() % 24] += hsv[1] * hsv[2]
        }
        val hues = mutableListOf<Int>()
        for (h in bins.indices.sortedByDescending { bins[it] }) {
            if (bins[h] == 0f || hues.size == 3) break
            if (hues.all { min(abs(it - h), 24 - abs(it - h)) >= 3 }) hues.add(h)
        }
        fun color(i: Int, s: Float, v: Int) = "#%06x".format(Color.HSVToColor(
            floatArrayOf(hues[i] * 15f, s, v / 255f)) and 0xffffff)
        val colors = if (hues.isEmpty()) Triple("#65708b", "#bac6d8", "#f0f3ff") else {
            if (hues.size == 1) hues.add((hues[0] + 2) % 24)
            if (hues.size == 2) hues.add(hues[0])
            Triple(color(0, .92f, 210), color(1, .76f, 235), color(2, .48f, 255))
        }
        return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP) to colors
    }

    @Synchronized fun request(req: JSONObject, running: Boolean, modes: Collection<String>): JSONObject {
        val selected = req.optString("mode")
        if (selected in listOf("off", "auto", "colors")) {
            mode = selected
            prefs.edit().putString("mode", mode).apply()
            refresh(running)
        }
        val current = track
        if (current != null && current.key == req.optString("key") && req.has("pin")) {
            val pin = req.optString("pin")
            if (pin.isEmpty() || pin in modes) {
                val value = pin.takeIf { it.isNotEmpty() }
                prefs.edit().putString(current.key, value).apply()
                track = current.copy(pin = value)
            }
        }
        return JSONObject().apply {
            put("mode", mode)
            put("error", error)
            track?.let {
                put("key", it.key)
                put("title", it.title)
                put("artist", it.artist)
                put("playing", it.playing)
                put("pin", it.pin)
                put("style", it.analysis.style)
                put("bpm", it.analysis.bpm)
                if (req.optString("known") != it.key) put("art", it.art)
                if (it.colors != null) put("colors", JSONArray(it.colors.toList()))
            }
        }
    }
}
