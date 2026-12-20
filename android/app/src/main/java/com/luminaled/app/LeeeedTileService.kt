package com.luminaled.app

import android.content.Context
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import androidx.annotation.RequiresApi
import org.json.JSONArray
import org.json.JSONObject
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

object QuickActionDispatcher {
    private const val PREFS = "luminaled_prefs"

    fun saveWifiPrefs(ctx: Context, url: String, enabled: Boolean) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("wifi_pc_url", url.trim())
            .putBoolean("wifi_use_pc", enabled)
            .apply()
    }

    fun isWifiMode(ctx: Context): Pair<Boolean, String> {
        val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val use = p.getBoolean("wifi_use_pc", false)
        val url = p.getString("wifi_pc_url", "") ?: ""
        return Pair(use && url.startsWith("http"), url)
    }

    fun sendToPcAsync(baseUrl: String, method: String, args: List<Any> = emptyList(), onDone: ((Boolean) -> Unit)? = null) {
        Thread {
            var conn: HttpURLConnection? = null
            var ok = false
            try {
                val u = URL(baseUrl.trimEnd('/') + "/api/call")
                conn = (u.openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    connectTimeout = 2000
                    readTimeout = 3000
                    doOutput = true
                    setRequestProperty("Content-Type", "application/json; charset=utf-8")
                }
                val arr = JSONArray()
                args.forEach { arr.put(it) }
                val body = JSONObject().put("method", method).put("args", arr).toString()
                OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { it.write(body) }
                ok = conn.responseCode in 200..299
            } catch (_: Exception) {
                ok = false
            } finally {
                conn?.disconnect()
            }
            onDone?.invoke(ok)
        }.start()
    }

    fun executeAction(ctx: Context, action: String) {
        val (useWifi, pcUrl) = isWifiMode(ctx)
        if (useWifi) {
            when (action) {
                "toggle" -> sendToPcAsync(pcUrl, "toggle_power")
                "rouge" -> sendToPcAsync(pcUrl, "start_scene", listOf("rouge_room"))
                "newyear" -> sendToPcAsync(pcUrl, "start_scene", listOf("new_year_gradient"))
                "day" -> sendToPcAsync(pcUrl, "start_scene", listOf("sunny_day"))
                "cinema" -> sendToPcAsync(pcUrl, "toggle_ambilight")
            }
            return
        }
        val ctrl = LuminaAppCore.get(ctx)
        if (!ctrl.ble.connected && !ctrl.ble.connecting) {
            ctrl.tryAutoConnect()
        }
        when (action) {
            "toggle" -> ctrl.togglePower()
            "rouge" -> ctrl.startScene("rouge_room")
            "newyear" -> ctrl.startScene("new_year_gradient")
            "day" -> ctrl.startScene("sunny_day")
            "cinema" -> ctrl.startScene("cinema_bias")
        }
    }
}

@RequiresApi(Build.VERSION_CODES.N)
class LeeeedTileService : TileService() {
    override fun onStartListening() {
        super.onStartListening()
        refreshTile()
    }

    override fun onClick() {
        super.onClick()
        QuickActionDispatcher.executeAction(applicationContext, "toggle")
        refreshTile()
        LeeeedWidgetProvider.refreshAll(applicationContext)
    }

    private fun refreshTile() {
        val tile = qsTile ?: return
        val ctrl = LuminaAppCore.get(applicationContext)
        val (useWifi, _) = QuickActionDispatcher.isWifiMode(applicationContext)
        tile.label = "leeeed"
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            tile.subtitle = if (useWifi) "Wi-Fi → ПК" else if (ctrl.power) "Вкл · ${ctrl.brightness}%" else "Выкл"
        }
        tile.state = if (ctrl.power || useWifi) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
        tile.updateTile()
    }
}
