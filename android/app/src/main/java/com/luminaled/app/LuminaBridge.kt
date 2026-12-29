package com.luminaled.app

import android.webkit.JavascriptInterface
import android.webkit.WebView
import org.json.JSONArray
import org.json.JSONObject
import java.io.OutputStreamWriter
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URL
import java.util.concurrent.Executors

class LuminaBridge(
    private val activity: MainActivity,
    private val webView: WebView,
    private val ctrl: AndroidLuminaController
) {
    private val netPool = Executors.newFixedThreadPool(3)

    @JavascriptInterface fun get_full_state(): String = ctrl.getFullStateJson().toString()
    @JavascriptInterface fun get_live_tick(): String = ctrl.getLiveTickJson().toString()
    @JavascriptInterface fun yandex_music(request: String): String =
        ctrl.audio.yandexRequest(JSONObject(request)).toString()

    @JavascriptInterface fun music_access() {
        activity.runOnUiThread {
            runCatching {
                activity.startActivity(android.content.Intent(android.provider.Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
            }
        }
    }

    @JavascriptInterface
    fun scan_devices(showAll: Boolean): String {
        activity.ensureBlePermissions {
            ctrl.ble.scanDevices(showAll) { arr ->
                val escaped = JSONObject.quote(arr.toString())
                activity.runOnUiThread {
                    webView.evaluateJavascript("window.__onAndroidScanResult($escaped);", null)
                }
            }
        }
        return JSONObject().put("async", true).toString()
    }

    @JavascriptInterface
    fun connect_device(address: String, name: String): String {
        activity.ensureBlePermissions {
            ctrl.connectDevice(address, name)
        }
        return ctrl.ble.getStatusJson().toString()
    }

    @JavascriptInterface fun disconnect_device(): String = ctrl.disconnectDevice().toString()
    @JavascriptInterface fun reset_bluetooth_radio(): String = ctrl.resetBluetoothCache().toString()
    @JavascriptInterface fun get_ble_log(): String = ctrl.ble.getBleLogJson().toString()
    @JavascriptInterface fun clear_ble_log(): String {
        ctrl.ble.clearEvents()
        return JSONObject().put("ok", true).toString()
    }
    @JavascriptInterface fun set_power(on: Boolean): String = ctrl.setPower(on).toString()
    @JavascriptInterface fun toggle_power(): String = ctrl.togglePower().toString()
    @JavascriptInterface fun set_solid_color(hex: String): String = ctrl.setSolidColor(hex).toString()
    @JavascriptInterface fun set_solid_color(hex: String, instant: Boolean): String = ctrl.setSolidColor(hex).toString()
    @JavascriptInterface fun set_solid_color_fast(hex: String) { ctrl.setSolidColorFast(hex) }
    @JavascriptInterface fun test_calibration_color(kind: String): String = ctrl.testCalibrationColor(kind).toString()
    @JavascriptInterface fun set_kelvin(k: Int): String = ctrl.setKelvin(k).toString()
    @JavascriptInterface fun set_kelvin_fast(k: Int) { ctrl.setKelvinFast(k) }
    @JavascriptInterface fun set_brightness(level: Int): String = ctrl.setBrightness(level).toString()
    @JavascriptInterface fun set_brightness_fast(level: Int) { ctrl.setBrightnessFast(level) }
    @JavascriptInterface fun set_favorite_colors(jsonArr: String): String = ctrl.setFavoriteColors(JSONArray(jsonArr)).toString()
    @JavascriptInterface fun start_scene(sceneId: String): String = ctrl.startScene(sceneId).toString()
    @JavascriptInterface fun preview_scene_live(jsonObj: String): String = ctrl.previewSceneLive(JSONObject(jsonObj)).toString()
    @JavascriptInterface fun stop_scene_preview(): String = ctrl.stopScenePreview().toString()
    @JavascriptInterface fun toggle_favorite_scene(sceneId: String): String = ctrl.toggleFavoriteScene(sceneId).toString()
    @JavascriptInterface fun set_transition_ms(ms: Int): String = ctrl.setTransitionMs(ms).toString()
    @JavascriptInterface fun set_ble_fps(fps: Int): String = ctrl.setBleFps(fps).toString()
    @JavascriptInterface fun get_circadian_curve(): String = ColorMath.getCircadianCurveJson().toString()
    @JavascriptInterface fun set_scene_speed(speed: Double): String = ctrl.setSceneSpeed(speed).toString()
    @JavascriptInterface fun save_scene(jsonObj: String): String = ctrl.saveScene(JSONObject(jsonObj)).toString()
    @JavascriptInterface fun delete_scene(sceneId: String): String = ctrl.deleteScene(sceneId).toString()
    @JavascriptInterface fun reset_default_scenes(): String = ctrl.resetDefaultScenes().toString()
    @JavascriptInterface fun export_scenes(): String = ctrl.exportScenes()
    @JavascriptInterface fun import_scenes(rawJson: String): String = ctrl.importScenes(rawJson).toString()
    @JavascriptInterface fun start_hardware_mode(code: Int): String = ctrl.startHardwareMode(code).toString()
    @JavascriptInterface fun set_hardware_speed(speed: Int): String = ctrl.setHardwareSpeed(speed).toString()

    @JavascriptInterface
    fun toggle_audio(): String {
        if (!ctrl.audio.running) {
            activity.ensureMicPermission {
                ctrl.startAudio()
            }
            return ctrl.getLiveTickJson().toString()
        }
        return ctrl.toggleAudio().toString()
    }

    @JavascriptInterface
    fun configure_audio(jsonObj: String): String {
        return ctrl.configureAudio(JSONObject(jsonObj)).toString()
    }

    @JavascriptInterface fun start_circadian(): String = ctrl.startCircadian().toString()
    @JavascriptInterface fun start_sleep_timer(minutes: Double): String = ctrl.startSleepTimer(minutes).toString()
    @JavascriptInterface fun cancel_sleep_timer(): String = ctrl.cancelSleepTimer().toString()
    @JavascriptInterface fun configure_alarm(enabled: Boolean, timeStr: String, durMin: Int, daysMask: Int): String =
        ctrl.configureAlarm(enabled, timeStr, durMin, daysMask).toString()
    @JavascriptInterface fun preview_sunrise(): String = ctrl.previewSunrise().toString()
    @JavascriptInterface fun configure_music_studio(config: String): String = ctrl.configureMusicStudio(JSONObject(config)).toString()
    @JavascriptInterface fun edit_studio_preset(edit: String): String {
        val preset = JSONObject(edit)
        val channels = preset.optJSONObject("channels")
        if (!preset.has("channels") || (!preset.isNull("channels") && channels == null)) {
            return JSONObject().put("error", "Некорректные настройки пресета").toString()
        }
        return ctrl.editStudioPreset(preset.optString("name"), channels).toString()
    }
    @JavascriptInterface fun connect_studio_strip(address: String): String {
        var result = "{}"
        activity.ensureBlePermissions { result = ctrl.connectStudioStrip(address).toString() }
        return result
    }
    @JavascriptInterface fun toggle_studio_screen() { activity.toggleStudioScreen() }
    @JavascriptInterface fun get_studio_links(): String = ctrl.getStudioLinks().toString()
    @JavascriptInterface fun music_capture(action: String): String = ctrl.musicCapture(action).toString()
    @JavascriptInterface fun cancel_sunrise(): String = ctrl.cancelSunrise().toString()
    @JavascriptInterface fun send_hardware_timer(hour: Int, minute: Int, turnOn: Boolean, weeksMask: Int, enabled: Boolean): String =
        ctrl.sendHardwareTimer(hour, minute, turnOn, weeksMask, enabled).toString()
    @JavascriptInterface fun update_calibration(jsonObj: String): String = ctrl.updateCalibration(JSONObject(jsonObj)).toString()
    @JavascriptInterface fun set_hardware_pin_sequence(seq: String): String = ctrl.setHardwarePinSequence(seq).toString()
    @JavascriptInterface fun update_settings(jsonObj: String): String = ctrl.updateSettings(JSONObject(jsonObj)).toString()

    // ---------- Wi-Fi Remote Control of PC ----------
    @JavascriptInterface
    fun discover_pc_servers() {
        Thread {
            val found = mutableMapOf<String, JSONObject>()
            var sock: DatagramSocket? = null
            try {
                sock = DatagramSocket()
                sock.broadcast = true
                sock.soTimeout = 1500
                val payload = "LUMINA_DISCOVER".toByteArray(Charsets.UTF_8)
                val packet = DatagramPacket(payload, payload.size, InetAddress.getByName("255.255.255.255"), 18478)
                sock.send(packet)
                val deadline = System.currentTimeMillis() + 1800L
                val buf = ByteArray(1024)
                while (System.currentTimeMillis() < deadline) {
                    try {
                        val resp = DatagramPacket(buf, buf.size)
                        sock.receive(resp)
                        val text = String(resp.data, 0, resp.length, Charsets.UTF_8)
                        val obj = JSONObject(text)
                        val ip = obj.optString("ip").ifBlank { resp.address.hostAddress ?: "" }
                        if (ip.isNotBlank()) {
                            obj.put("ip", ip)
                            found[ip] = obj
                        }
                    } catch (_: SocketTimeoutException) {
                        break
                    } catch (_: Exception) {}
                }
            } catch (_: Exception) {
            } finally {
                try { sock?.close() } catch (_: Exception) {}
            }
            val arr = JSONArray()
            found.values.forEach { arr.put(it) }
            val escaped = JSONObject.quote(arr.toString())
            activity.runOnUiThread {
                webView.evaluateJavascript("if(window.__onAndroidPcDiscovered) window.__onAndroidPcDiscovered($escaped);", null)
            }
        }.start()
    }

    @JavascriptInterface
    fun wifi_proxy_call(baseUrl: String, method: String, argsJson: String): String {
        return doWifiHttp(baseUrl, method, argsJson)
    }

    @JavascriptInterface
    fun wifi_proxy_call_async(reqId: Int, baseUrl: String, method: String, argsJson: String) {
        netPool.execute {
            val res = doWifiHttp(baseUrl, method, argsJson)
            val escaped = JSONObject.quote(res)
            activity.runOnUiThread {
                webView.evaluateJavascript("if(window.__onWifiProxyResp) window.__onWifiProxyResp($reqId, $escaped);", null)
            }
        }
    }

    private fun doWifiHttp(baseUrl: String, method: String, argsJson: String): String {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(baseUrl.trimEnd('/') + "/api/call")
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 2000
                readTimeout = 4000
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                setRequestProperty("Connection", "keep-alive")
            }
            val body = JSONObject().put("method", method).put("args", JSONArray(argsJson)).toString()
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { it.write(body) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: JSONObject().put("ok", false).toString()
        } catch (e: Exception) {
            JSONObject().put("ok", false).put("error", e.message ?: "Network error").toString()
        } finally {
            conn?.disconnect()
        }
    }

    @JavascriptInterface
    fun save_wifi_remote_prefs(url: String, enabled: Boolean) {
        QuickActionDispatcher.saveWifiPrefs(activity.applicationContext, url, enabled)
    }

    @JavascriptInterface
    fun exit_app() {
        activity.exitAppCleanly()
    }
}
