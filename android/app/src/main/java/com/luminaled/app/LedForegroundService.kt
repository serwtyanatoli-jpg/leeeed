package com.luminaled.app

import android.Manifest
import android.app.*
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.*

object LuminaAppCore {
    private var controller: AndroidLuminaController? = null

    @Synchronized
    fun get(context: Context): AndroidLuminaController {
        if (controller == null) {
            controller = AndroidLuminaController(context.applicationContext)
        }
        return controller!!
    }
}

class AndroidLuminaController(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("luminaled_prefs", Context.MODE_PRIVATE)
    val ble = BleGattManager(ctx)
    val calibration = ColorCalibration()

    @Volatile var power: Boolean = true
    @Volatile var mode: String = "solid"
    @Volatile var brightness: Int = 100
    @Volatile var solidRgb: Triple<Int, Int, Int> = Triple(255, 30, 66)
    @Volatile var currentRgb: Triple<Int, Int, Int> = Triple(255, 30, 66)
    @Volatile var transitionMs: Int = 360
    @Volatile var activeSceneId: String? = null
    @Volatile var activeSceneSpeed: Double = 1.0
    @Volatile var activeHwMode: Int = 0x8A
    @Volatile var hwSpeed: Int = 60
    @Volatile private var hwBrightnessDirty: Boolean = false

    var autoConnect: Boolean = true
    var lastDeviceAddress: String = ""
    var lastDeviceName: String = ""

    @Volatile private var sleepEndMs: Long = 0L
    @Volatile private var sleepDurationMs: Long = 0L
    @Volatile private var sleepStartBrightness: Int = 100
    @Volatile var alarmEnabled: Boolean = false
    @Volatile var alarmTime: String = "07:30"
    @Volatile var alarmDurationMin: Int = 15
    @Volatile var alarmDaysMask: Int = 127
    @Volatile private var alarmActiveStartMs: Long = 0L
    @Volatile private var alarmPreviewSec: Int? = null
    private var alarmLastDate: String = ""

    var onConnectCallback: ((Boolean, String) -> Unit)? = null

    private var favoriteColors = mutableListOf(
        "#ff0026", "#0048ff", "#00e5ff", "#00e676", "#ffaa00", "#9d00ff", "#ff0099", "#ffe4b5"
    )
    private var favoriteSceneIds = mutableListOf(
        "new_year_gradient", "rouge_room", "passion_night", "sunny_day", "deep_space", "lava_lamp"
    )
    private var scenesArray: JSONArray = JSONArray()

    private val studio = MusicStudio()
    private val studioLinks = java.util.concurrent.ConcurrentHashMap<String, BleGattManager>()
    private val studioLinkPower = java.util.concurrent.ConcurrentHashMap<String, Boolean>()
    @Volatile var studioScreenActive = false
        private set
    val effects = EffectsEngine { rF, gF, bF -> emitSoftwareRgbf(rF, gF, bF) }
    val audio = AudioMicEngine(YandexMusic(ctx.applicationContext), ::onMusicFrame)

    init {
        loadPrefs()
        prefs.getString("audio_config", null)?.let { raw ->
            runCatching { audio.configure(JSONObject(raw)) }
        }
        prefs.getString("music_studio", null)?.let { raw ->
            runCatching { studio.configure(JSONObject(raw), restorePresets = true) }
        }
        startAutomationThread()
    }

    fun configureAudio(config: JSONObject): JSONObject {
        audio.configure(config)
        val result = audio.getConfigJson()
        if (!config.has("solo_band") || config.length() > 1) {
            val saved = JSONObject()
            for (key in result.keys()) {
                if (key !in setOf("running", "telemetry", "last_error", "solo_band", "palettes")) {
                    saved.put(key, result.get(key))
                }
            }
            prefs.edit().putString("audio_config", saved.toString()).apply()
        }
        return result
    }

    private fun loadDefaultScenes(): JSONArray {
        return try {
            val raw = ctx.assets.open("shared/default_scenes.json").bufferedReader().use { it.readText() }
            JSONArray(raw)
        } catch (_: Exception) {
            JSONArray()
        }
    }

    private fun loadPrefs() {
        lastDeviceAddress = prefs.getString("last_addr", "") ?: ""
        lastDeviceName = prefs.getString("last_name", "") ?: ""
        autoConnect = prefs.getBoolean("auto_connect", true)
        ble.autoReconnect = prefs.getBoolean("auto_reconnect", true)
        brightness = prefs.getInt("brightness", 100)
        solidRgb = ColorMath.hexToRgb(prefs.getString("last_color", "#ff1e42"))
        currentRgb = solidRgb

        calibration.gamma = prefs.getFloat("cal_gamma", 1.75f).toDouble()
        calibration.softToe = prefs.getFloat("cal_toe", 0.055f).toDouble()
        calibration.rGain = prefs.getFloat("cal_r", 1.0f).toDouble()
        calibration.gGain = prefs.getFloat("cal_g", 1.0f).toDouble()
        calibration.bGain = prefs.getFloat("cal_b", 1.0f).toDouble()
        calibration.channelOrder = prefs.getString("cal_order", "RGB") ?: "RGB"
        transitionMs = prefs.getInt("transition_ms", 360)
        ble.targetFps = prefs.getInt("ble_fps", 50)

        val favScJson = prefs.getString("fav_scenes", null)
        if (favScJson != null) {
            try {
                val arr = JSONArray(favScJson)
                favoriteSceneIds = MutableList(arr.length()) { arr.getString(it) }
            } catch (_: Exception) {}
        }

        alarmEnabled = prefs.getBoolean("alarm_enabled", false)
        alarmTime = prefs.getString("alarm_time", "07:30") ?: "07:30"
        alarmDurationMin = prefs.getInt("alarm_dur", 15)
        alarmDaysMask = prefs.getInt("alarm_days", 127)

        val favJson = prefs.getString("favorites", null)
        if (favJson != null) {
            try {
                val arr = JSONArray(favJson)
                favoriteColors = MutableList(arr.length()) { arr.getString(it) }
            } catch (_: Exception) {}
        }

        val scJson = prefs.getString("scenes", null)
        val cfgVer = prefs.getInt("cfg_ver", 2)
        scenesArray = try {
            if (scJson.isNullOrBlank()) JSONArray() else JSONArray(scJson)
        } catch (_: Exception) {
            JSONArray()
        }
        if (cfgVer < 5 || scenesArray.length() == 0) {
            val defaults = loadDefaultScenes()
            if (defaults.length() == 0) return
            val stock = (0 until defaults.length()).associate {
                val preset = defaults.getJSONObject(it)
                preset.optString("id") to preset
            }.toMutableMap()
            val merged = JSONArray()
            for (i in 0 until scenesArray.length()) {
                val scene = scenesArray.optJSONObject(i) ?: continue
                val id = scene.optString("id")
                val preset = stock[id]
                val description = scene.optString("description")
                if (preset == null) {
                    merged.put(scene)
                } else if (scene.optString("name") != preset.optString("name") ||
                    description == "Свой генератор эффекта" || description.endsWith(" цветовых узлов")) {
                    stock[id] = scene
                }
            }
            stock.values.forEach { merged.put(it) }
            scenesArray = merged
            prefs.edit().putInt("cfg_ver", 5).putString("scenes", merged.toString()).apply()
        }
    }

    private fun saveScenes() {
        prefs.edit().putString("scenes", scenesArray.toString()).apply()
    }

    fun tryAutoConnect() {
        if (autoConnect && lastDeviceAddress.isNotBlank() && !ble.connected && !ble.connecting) {
            connectDevice(lastDeviceAddress, lastDeviceName)
        }
    }

    private fun syncControllerTime() {
        if (ble.protocolName != "elk") return
        val c = Calendar.getInstance()
        val wd = c.get(Calendar.DAY_OF_WEEK) - 1
        ble.sendCommand(
            BleProtocol.cmdSyncTime(
                c.get(Calendar.HOUR_OF_DAY),
                c.get(Calendar.MINUTE),
                c.get(Calendar.SECOND),
                wd
            )
        )
    }

    private fun prepSoftwareMode() {
        effects.stop()
        audio.stop()
        studio.reset()
        if (studioScreenActive) StudioScreenService.stop(ctx)
        alarmActiveStartMs = 0L
        alarmPreviewSec = null
        if (hwBrightnessDirty) {
            hwBrightnessDirty = false
            ble.sendCommand(BleProtocol.cmdBrightness(100, ble.protocolName))
        }
    }

    private fun emitSoftwareRgbf(rF: Double, gF: Double, bF: Double) {
        if (!power) return
        val now = android.os.SystemClock.elapsedRealtime()
        val source = Triple(rF * 255, gF * 255, bF * 255)
        val (r, g, b) = if (mode == "solid") source else studio.limit(source, now)
        currentRgb = ColorMath.rgbfToRgb(Triple(r / 255, g / 255, b / 255))
        val (or, og, ob) = calibration.applyFloat(r / 255, g / 255, b / 255, brightness.toDouble())
        ble.sendColorFast(or, og, ob)
        for (strip in studio.strips) {
            val link = studioLinks[strip.address] ?: continue
            if (!link.connected) continue
            if (studioLinkPower.put(strip.address, true) != true) {
                link.sendCommand(BleProtocol.cmdPower(true, link.introDevice, link.protocolName))
            }
            val color = studio.routedColor(strip, source, now, mode) ?: continue
            val (rr, gg, bb) = calibration.applyFloat(color.first / 255, color.second / 255,
                color.third / 255, brightness.toDouble())
            link.sendColorFast(rr, gg, bb)
        }
    }

    private fun onMusicFrame(rgb: Triple<Int, Int, Int>, levels: DoubleArray, solo: Boolean) {
        if (!power || mode != "audio") return
        val now = android.os.SystemClock.elapsedRealtime()
        val color = studio.render(Triple(rgb.first.toDouble(), rgb.second.toDouble(), rgb.third.toDouble()),
            levels, now, solo)
        emitSoftwareRgbf(color.first / 255, color.second / 255, color.third / 255)
        studio.sample(currentRgb, levels, now)
    }

    @Synchronized fun configureMusicStudio(config: JSONObject): JSONObject {
        val saved = studio.configure(config)
        val addresses = studio.strips.map { it.address }.toSet()
        for (address in studioLinks.keys) {
            if (address !in addresses) {
                studioLinkPower.remove(address)
                studioLinks.remove(address)?.disconnect()
            }
        }
        prefs.edit().putString("music_studio", saved.toString()).apply()
        if (studioScreenActive && !studio.usesScreen()) StudioScreenService.stop(ctx)
        return saved
    }

    @Synchronized fun editStudioPreset(name: String, channels: JSONObject?): JSONObject {
        val result = studio.editPreset(name, channels)
        if (result.has("presets")) prefs.edit().putString("music_studio", studio.config().toString()).apply()
        return result
    }

    fun canCaptureStudioScreen() = power && mode == "audio" && audio.running && studio.usesScreen()

    fun setStudioScreenActive(active: Boolean) {
        studioScreenActive = active
        if (!active) studio.setScreenColor(null)
    }

    fun setStudioScreenColor(rgb: Triple<Double, Double, Double>) {
        if (canCaptureStudioScreen()) studio.setScreenColor(rgb)
    }

    fun connectStudioStrip(address: String): JSONObject {
        val strip = studio.strips.find { it.address == address.uppercase() }
        if (strip == null || strip.address == ble.deviceAddress) {
            return JSONObject().put("error", "Выберите дополнительную ленту")
        }
        LedForegroundService.ensureRunning(ctx, withMic = false)
        val link = studioLinks.computeIfAbsent(strip.address) { BleGattManager(ctx).apply { targetFps = 30 } }
        if (!link.connected && !link.connecting) {
            link.connect(strip.address, strip.name) {
                if (studioLinks[strip.address] === link) {
                    link.sendCommand(BleProtocol.cmdPower(power, link.introDevice, link.protocolName))
                    studioLinkPower[strip.address] = power
                    link.sendCommand(BleProtocol.cmdBrightness(100, link.protocolName))
                    val (r, g, b) = currentRgb
                    val (rr, gg, bb) = calibration.applyFloat(r / 255.0, g / 255.0, b / 255.0, brightness.toDouble())
                    if (power) link.sendColorFast(rr, gg, bb, force = true)
                }
            }
        }
        return link.getStatusJson()
    }

    fun getStudioLinks(): JSONObject = JSONObject().apply {
        for ((address, link) in studioLinks) put(address, link.getStatusJson())
    }

    fun musicCapture(action: String): JSONObject {
        if (action == "start" && (!power || !audio.running)) {
            return JSONObject().put("error", "Включите цветомузыку для записи")
        }
        return studio.capture(action)
    }

    private fun powerStudioLinks(on: Boolean) {
        for ((address, link) in studioLinks) {
            if (link.connected) {
                link.sendCommand(BleProtocol.cmdPower(on, link.introDevice, link.protocolName))
                studioLinkPower[address] = on
            }
        }
    }

    private fun emitSoftwareRgb(r: Int, g: Int, b: Int) {
        emitSoftwareRgbf(r / 255.0, g / 255.0, b / 255.0)
    }

    private fun startAutomationThread() {
        Thread({
            var lastCircadianMs = 0L
            val dfDay = SimpleDateFormat("yyyy-MM-dd", Locale.US)
            val dfHm = SimpleDateFormat("HH:mm", Locale.US)
            while (true) {
                val now = System.currentTimeMillis()
                if (sleepEndMs > 0L) {
                    val rem = sleepEndMs - now
                    if (rem <= 0L) {
                        sleepEndMs = 0L
                        setPower(false)
                    } else {
                        val frac = (rem.toDouble() / maxOf(1L, sleepDurationMs)).coerceIn(0.0, 1.0)
                        val nb = maxOf(1, (sleepStartBrightness * frac).toInt())
                        if (nb != brightness) {
                            brightness = nb
                            if (mode == "solid") emitSoftwareRgb(solidRgb.first, solidRgb.second, solidRgb.third)
                            else if (mode == "hardware_mode") {
                                hwBrightnessDirty = true
                                ble.sendCommand(BleProtocol.cmdBrightness(brightness, ble.protocolName))
                            }
                        }
                    }
                }
                if (alarmEnabled && alarmActiveStartMs == 0L) {
                    val cal = Calendar.getInstance()
                    // Calendar.MONDAY=2 -> bit0(1), ..., SATURDAY=7 -> bit5(32), SUNDAY=1 -> bit6(64)
                    val dow = cal.get(Calendar.DAY_OF_WEEK)
                    val monIdx = if (dow == Calendar.SUNDAY) 6 else (dow - Calendar.MONDAY)
                    val dayBit = 1 shl monIdx
                    if ((alarmDaysMask and dayBit) != 0) {
                        val d = Date(now)
                        val today = dfDay.format(d)
                        if (dfHm.format(d) == alarmTime && alarmLastDate != today) {
                            alarmLastDate = today
                            alarmActiveStartMs = now
                            alarmPreviewSec = null
                            setPower(true)
                        }
                    }
                }
                if (alarmActiveStartMs > 0L) {
                    val durMs = (alarmPreviewSec?.toLong() ?: (alarmDurationMin * 60L)) * 1000L
                    val prog = ((now - alarmActiveStartMs).toDouble() / maxOf(1000L, durMs)).coerceIn(0.0, 1.0)
                    val (r, g, b) = ColorMath.computeSunrise(prog)
                    brightness = 100
                    emitSoftwareRgb(r, g, b)
                    if (prog >= 1.0) {
                        alarmActiveStartMs = 0L
                        alarmPreviewSec = null
                    }
                } else if (power && mode == "circadian" && now - lastCircadianMs >= 4000L) {
                    lastCircadianMs = now
                    val (rgb, bri) = ColorMath.computeCircadian()
                    brightness = bri
                    emitSoftwareRgb(rgb.first, rgb.second, rgb.third)
                }
                try { Thread.sleep(600L) } catch (_: InterruptedException) {}
            }
        }, "LuminaAuto").apply { isDaemon = true; start() }
    }

    fun connectDevice(address: String, name: String): JSONObject {
        studioLinkPower.remove(address.uppercase())
        studioLinks.remove(address.uppercase())?.disconnect()
        LedForegroundService.ensureRunning(ctx, withMic = false)
        ble.connect(address, name) {
            lastDeviceAddress = ble.deviceAddress ?: address
            lastDeviceName = ble.deviceName.ifBlank { name }
            prefs.edit()
                .putString("last_addr", lastDeviceAddress)
                .putString("last_name", lastDeviceName)
                .apply()
            syncControllerTime()
            if (power) {
                ble.sendCommand(BleProtocol.cmdPower(true, ble.introDevice, ble.protocolName))
                when (mode) {
                    "hardware_mode" -> {
                        hwBrightnessDirty = true
                        ble.sendCommand(BleProtocol.cmdBrightness(brightness, ble.protocolName))
                        ble.sendCommand(BleProtocol.cmdMode(activeHwMode, ble.protocolName))
                        ble.sendCommand(BleProtocol.cmdModeSpeed(hwSpeed, ble.protocolName))
                    }
                    "circadian" -> {
                        hwBrightnessDirty = false
                        ble.sendCommand(BleProtocol.cmdBrightness(100, ble.protocolName))
                        val (rgb, _) = ColorMath.computeCircadian()
                        val (or, og, ob) = calibration.applyFloat(rgb.first / 255.0, rgb.second / 255.0, rgb.third / 255.0, brightness.toDouble())
                        ble.sendColorFast(or, og, ob, force = true)
                    }
                    else -> {
                        hwBrightnessDirty = false
                        ble.sendCommand(BleProtocol.cmdBrightness(100, ble.protocolName))
                        val src = if (mode == "solid") solidRgb else currentRgb
                        val (or, og, ob) = calibration.applyFloat(src.first / 255.0, src.second / 255.0, src.third / 255.0, brightness.toDouble())
                        ble.sendColorFast(or, og, ob, force = true)
                    }
                }
            } else {
                ble.sendCommand(BleProtocol.cmdPower(false, ble.introDevice, ble.protocolName))
            }
            onConnectCallback?.invoke(true, "Подключено к $lastDeviceName!")
        }
        return ble.getStatusJson()
    }

    fun resetBluetoothCache(): JSONObject {
        LedForegroundService.ensureRunning(ctx, withMic = false)
        return ble.resetCacheAndReconnect()
    }

    fun disconnectDevice(): JSONObject {
        ble.disconnect()
        return ble.getStatusJson()
    }

    fun setPower(on: Boolean): JSONObject {
        power = on
        powerStudioLinks(on)
        if (!power) {
            if (studioScreenActive) StudioScreenService.stop(ctx)
            effects.stop()
            audio.stop()
            alarmActiveStartMs = 0L
            alarmPreviewSec = null
            ble.sendCommand(BleProtocol.cmdPower(false, ble.introDevice, ble.protocolName))
        } else {
            LedForegroundService.ensureRunning(ctx, withMic = false)
            ble.sendCommand(BleProtocol.cmdPower(true, ble.introDevice, ble.protocolName))
            restoreOutput()
        }
        return getLiveTickJson()
    }

    fun togglePower(): JSONObject = setPower(!power)

    private fun restoreOutput() {
        when (mode) {
            "solid" -> emitSoftwareRgb(solidRgb.first, solidRgb.second, solidRgb.third)
            "scene" -> activeSceneId?.let { startScene(it) }
            "audio" -> startAudio()
            "circadian" -> startCircadian()
        }
    }

    private val prefHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private var pendingPrefSave: Runnable? = null

    private fun schedulePrefsFlush() {
        pendingPrefSave?.let { prefHandler.removeCallbacks(it) }
        val r = Runnable {
            prefs.edit()
                .putString("last_color", ColorMath.rgbToHex(solidRgb.first, solidRgb.second, solidRgb.third))
                .putInt("brightness", brightness)
                .apply()
        }
        pendingPrefSave = r
        prefHandler.postDelayed(r, 420L)
    }

    fun setSolidColorFast(hex: String) {
        if (mode != "solid") prepSoftwareMode()
        power = true
        mode = "solid"
        activeSceneId = null
        solidRgb = ColorMath.hexToRgb(hex)
        emitSoftwareRgb(solidRgb.first, solidRgb.second, solidRgb.third)
        schedulePrefsFlush()
    }

    fun setSolidColor(hex: String): JSONObject {
        setSolidColorFast(hex)
        return getLiveTickJson()
    }

    fun testCalibrationColor(kind: String): JSONObject {
        val hex = when (kind.lowercase()) {
            "red" -> "#ff0000"
            "green" -> "#00ff00"
            "blue" -> "#0000ff"
            else -> "#ffffff"
        }
        return setSolidColor(hex)
    }

    fun setKelvinFast(k: Int) {
        val (r, g, b) = ColorMath.kelvinToRgb(k)
        setSolidColorFast(ColorMath.rgbToHex(r, g, b))
    }

    fun setKelvin(k: Int): JSONObject {
        setKelvinFast(k)
        return getLiveTickJson()
    }

    fun setBrightnessFast(level: Int) {
        brightness = level.coerceIn(1, 100)
        schedulePrefsFlush()
        if (power) {
            when (mode) {
                "solid" -> emitSoftwareRgb(solidRgb.first, solidRgb.second, solidRgb.third)
                "hardware_mode" -> {
                    hwBrightnessDirty = true
                    ble.sendCommand(BleProtocol.cmdBrightness(brightness, ble.protocolName))
                }
                "circadian" -> {
                    val (rgb, _) = ColorMath.computeCircadian()
                    emitSoftwareRgb(rgb.first, rgb.second, rgb.third)
                }
            }
        }
    }

    fun setBrightness(level: Int): JSONObject {
        setBrightnessFast(level)
        return getLiveTickJson()
    }

    fun setFavoriteColors(arr: JSONArray): JSONArray {
        favoriteColors.clear()
        for (i in 0 until minOf(12, arr.length())) {
            val c = arr.optString(i)
            if (c.startsWith("#")) favoriteColors.add(c)
        }
        val out = JSONArray(favoriteColors)
        prefs.edit().putString("favorites", out.toString()).apply()
        return out
    }

    fun startScene(sceneId: String): JSONObject {
        var found: JSONObject? = null
        for (i in 0 until scenesArray.length()) {
            val sc = scenesArray.getJSONObject(i)
            if (sc.optString("id") == sceneId) { found = sc; break }
        }
        if (found == null) return getLiveTickJson()
        LedForegroundService.ensureRunning(ctx, withMic = false)
        prepSoftwareMode()
        power = true
        mode = "scene"
        activeSceneId = sceneId
        activeSceneSpeed = effects.sceneSpeed(found, found.optDouble("speed", 1.0))
        effects.start(found, activeSceneSpeed)
        return getLiveTickJson()
    }

    fun previewSceneLive(sc: JSONObject): JSONObject {
        LedForegroundService.ensureRunning(ctx, withMic = false)
        prepSoftwareMode()
        power = true
        mode = "scene"
        activeSceneId = "__preview__"
        activeSceneSpeed = effects.sceneSpeed(sc, sc.optDouble("speed", 1.0))
        effects.start(sc, activeSceneSpeed)
        return getLiveTickJson()
    }

    fun stopScenePreview(): JSONObject {
        if (activeSceneId == "__preview__") {
            return setSolidColor(ColorMath.rgbToHex(solidRgb.first, solidRgb.second, solidRgb.third))
        }
        return getLiveTickJson()
    }

    fun toggleFavoriteScene(sceneId: String): JSONArray {
        if (favoriteSceneIds.contains(sceneId)) favoriteSceneIds.remove(sceneId)
        else favoriteSceneIds.add(0, sceneId)
        val out = JSONArray(favoriteSceneIds.take(12))
        prefs.edit().putString("fav_scenes", out.toString()).apply()
        return out
    }

    fun setTransitionMs(ms: Int): JSONObject {
        transitionMs = ms.coerceIn(0, 1500)
        prefs.edit().putInt("transition_ms", transitionMs).apply()
        return JSONObject().put("transition_ms", transitionMs)
    }

    fun setBleFps(fps: Int): JSONObject {
        ble.targetFps = fps.coerceIn(20, 60)
        prefs.edit().putInt("ble_fps", ble.targetFps).apply()
        return JSONObject().put("ble_fps", ble.targetFps)
    }

    fun setSceneSpeed(speed: Double): JSONObject {
        activeSceneSpeed = effects.setSpeed(speed.coerceIn(0.1, 4.0))
        return JSONObject().put("speed", activeSceneSpeed)
    }

    fun saveScene(sc: JSONObject): JSONArray {
        val sid = sc.optString("id").ifBlank { "custom_${System.currentTimeMillis()}" }
        sc.put("id", sid)
        val next = JSONArray()
        var replaced = false
        for (i in 0 until scenesArray.length()) {
            val cur = scenesArray.getJSONObject(i)
            if (cur.optString("id") == sid) { next.put(sc); replaced = true } else { next.put(cur) }
        }
        if (!replaced) {
            val prepended = JSONArray()
            prepended.put(sc)
            for (i in 0 until next.length()) prepended.put(next.getJSONObject(i))
            scenesArray = prepended
        } else {
            scenesArray = next
        }
        saveScenes()
        if (mode == "scene" && activeSceneId == sid) effects.updateScene(sc)
        return scenesArray
    }

    fun deleteScene(sceneId: String): JSONArray {
        if (mode == "scene" && activeSceneId == sceneId) {
            setSolidColor(ColorMath.rgbToHex(solidRgb.first, solidRgb.second, solidRgb.third))
        }
        val next = JSONArray()
        for (i in 0 until scenesArray.length()) {
            val cur = scenesArray.getJSONObject(i)
            if (cur.optString("id") != sceneId) next.put(cur)
        }
        scenesArray = next
        saveScenes()
        return scenesArray
    }

    fun resetDefaultScenes(): JSONArray {
        val defaults = loadDefaultScenes()
        val existing = mutableSetOf<String>()
        for (i in 0 until scenesArray.length()) existing.add(scenesArray.getJSONObject(i).optString("id"))
        for (i in 0 until defaults.length()) {
            val d = defaults.getJSONObject(i)
            if (!existing.contains(d.optString("id"))) scenesArray.put(d)
        }
        saveScenes()
        return scenesArray
    }

    fun exportScenes(): String = scenesArray.toString(2)

    fun importScenes(raw: String): JSONObject {
        return try {
            val trimmed = raw.trim()
            val incoming = if (trimmed.startsWith("{")) JSONArray().put(JSONObject(trimmed)) else JSONArray(trimmed)
            for (i in 0 until incoming.length()) {
                val obj = incoming.optJSONObject(i) ?: continue
                if (obj.optString("name").isNotBlank()) saveScene(obj)
            }
            JSONObject().put("ok", true).put("scenes", scenesArray)
        } catch (e: Exception) {
            JSONObject().put("ok", false).put("error", e.message ?: "JSON error")
        }
    }

    fun startHardwareMode(code: Int): JSONObject {
        effects.stop()
        audio.stop()
        alarmActiveStartMs = 0L
        alarmPreviewSec = null
        power = true
        mode = "hardware_mode"
        activeSceneId = null
        activeHwMode = code
        hwBrightnessDirty = true
        ble.sendCommand(BleProtocol.cmdBrightness(brightness, ble.protocolName))
        ble.sendCommand(BleProtocol.cmdMode(code, ble.protocolName))
        ble.sendCommand(BleProtocol.cmdModeSpeed(hwSpeed, ble.protocolName))
        return getLiveTickJson()
    }

    fun setHardwareSpeed(spd: Int): JSONObject {
        hwSpeed = spd.coerceIn(0, 100)
        if (mode == "hardware_mode") ble.sendCommand(BleProtocol.cmdModeSpeed(hwSpeed, ble.protocolName))
        return JSONObject().put("hw_speed", hwSpeed)
    }

    fun startAudio(): JSONObject {
        LedForegroundService.ensureRunning(ctx, withMic = true)
        prepSoftwareMode()
        studio.reset(clearHistory = true)
        power = true
        mode = "audio"
        activeSceneId = null
        powerStudioLinks(true)
        audio.start()
        return getLiveTickJson()
    }

    fun toggleAudio(): JSONObject {
        return if (mode == "audio" && audio.running) {
            setSolidColor(ColorMath.rgbToHex(solidRgb.first, solidRgb.second, solidRgb.third))
        } else {
            startAudio()
        }
    }

    fun startCircadian(): JSONObject {
        LedForegroundService.ensureRunning(ctx, withMic = false)
        prepSoftwareMode()
        power = true
        mode = "circadian"
        activeSceneId = null
        val (rgb, bri) = ColorMath.computeCircadian()
        brightness = bri
        emitSoftwareRgb(rgb.first, rgb.second, rgb.third)
        return getLiveTickJson()
    }

    fun startSleepTimer(minutes: Double): JSONObject {
        val ms = maxOf(10_000L, (minutes * 60_000.0).toLong())
        sleepDurationMs = ms
        sleepEndMs = System.currentTimeMillis() + ms
        sleepStartBrightness = brightness.coerceIn(5, 100)
        return getAutomationJson()
    }

    fun cancelSleepTimer(): JSONObject {
        sleepEndMs = 0L
        return getAutomationJson()
    }

    fun configureAlarm(enabled: Boolean, timeStr: String, durMin: Int, daysMask: Int): JSONObject {
        alarmEnabled = enabled
        alarmTime = timeStr.ifBlank { "07:30" }
        alarmDurationMin = durMin.coerceIn(1, 60)
        alarmDaysMask = (daysMask and 0x7F).let { if (it == 0) 0x7F else it }
        if (!enabled) {
            alarmActiveStartMs = 0L
            alarmPreviewSec = null
        }
        prefs.edit()
            .putBoolean("alarm_enabled", alarmEnabled)
            .putString("alarm_time", alarmTime)
            .putInt("alarm_dur", alarmDurationMin)
            .putInt("alarm_days", alarmDaysMask)
            .apply()
        return getAutomationJson()
    }

    fun previewSunrise(): JSONObject {
        prepSoftwareMode()
        power = true
        mode = "solid"
        alarmActiveStartMs = System.currentTimeMillis()
        alarmPreviewSec = 20
        return getAutomationJson()
    }

    fun cancelSunrise(): JSONObject {
        alarmActiveStartMs = 0L
        alarmPreviewSec = null
        return getAutomationJson()
    }

    fun sendHardwareTimer(hour: Int, minute: Int, turnOn: Boolean, weeksMask: Int, enabled: Boolean): JSONObject {
        syncControllerTime()
        val pkt = BleProtocol.cmdHardwareTimer(hour, minute, 0, turnOn, weeksMask, enabled)
        ble.sendCommand(pkt)
        return JSONObject().put("ok", true).put("hex", BleProtocol.toHex(pkt))
    }

    fun updateCalibration(cal: JSONObject): JSONObject {
        calibration.gamma = cal.optDouble("gamma", calibration.gamma).coerceIn(0.8, 3.2)
        calibration.softToe = cal.optDouble("soft_toe", calibration.softToe).coerceIn(0.0, 0.2)
        calibration.rGain = cal.optDouble("r_gain", calibration.rGain).coerceIn(0.1, 1.5)
        calibration.gGain = cal.optDouble("g_gain", calibration.gGain).coerceIn(0.1, 1.5)
        calibration.bGain = cal.optDouble("b_gain", calibration.bGain).coerceIn(0.1, 1.5)
        calibration.channelOrder = cal.optString("channel_order", calibration.channelOrder).uppercase()
        prefs.edit()
            .putFloat("cal_gamma", calibration.gamma.toFloat())
            .putFloat("cal_toe", calibration.softToe.toFloat())
            .putFloat("cal_r", calibration.rGain.toFloat())
            .putFloat("cal_g", calibration.gGain.toFloat())
            .putFloat("cal_b", calibration.bGain.toFloat())
            .putString("cal_order", calibration.channelOrder)
            .apply()
        if (power && mode == "solid") emitSoftwareRgb(solidRgb.first, solidRgb.second, solidRgb.third)
        return getCalibrationJson()
    }

    fun setHardwarePinSequence(seq: String): JSONObject {
        ble.sendCommand(BleProtocol.cmdPinSequence(seq))
        return JSONObject().put("ok", true).put("sequence", seq)
    }

    fun updateSettings(cfg: JSONObject): JSONObject {
        if (cfg.has("auto_connect")) autoConnect = cfg.optBoolean("auto_connect", autoConnect)
        if (cfg.has("auto_reconnect")) ble.autoReconnect = cfg.optBoolean("auto_reconnect", ble.autoReconnect)
        prefs.edit()
            .putBoolean("auto_connect", autoConnect)
            .putBoolean("auto_reconnect", ble.autoReconnect)
            .apply()
        return JSONObject().put("auto_connect", autoConnect).put("auto_reconnect", ble.autoReconnect)
    }

    private fun getCalibrationJson(): JSONObject = JSONObject().apply {
        put("gamma", calibration.gamma)
        put("soft_toe", calibration.softToe)
        put("r_gain", calibration.rGain)
        put("g_gain", calibration.gGain)
        put("b_gain", calibration.bGain)
        put("channel_order", calibration.channelOrder)
    }

    private fun getAutomationJson(): JSONObject {
        val remSec = if (sleepEndMs > 0L) maxOf(0L, (sleepEndMs - System.currentTimeMillis()) / 1000L) else 0L
        return JSONObject().apply {
            put("sleep_active", sleepEndMs > 0L && remSec > 0L)
            put("sleep_remaining_sec", remSec)
            put("alarm_enabled", alarmEnabled)
            put("alarm_time", alarmTime)
            put("alarm_duration_min", alarmDurationMin)
            put("alarm_days_mask", alarmDaysMask)
            put("alarm_running", alarmActiveStartMs > 0L)
        }
    }

    fun getLiveTickJson(): JSONObject = JSONObject().apply {
        put("studio_screen_active", studioScreenActive)
        put("power", power)
        put("mode", mode)
        put("brightness", brightness)
        put("active_scene_id", activeSceneId ?: JSONObject.NULL)
        put("live_hex", ColorMath.rgbToHex(currentRgb.first, currentRgb.second, currentRgb.third))
        put("live_rgb", JSONArray(listOf(currentRgb.first, currentRgb.second, currentRgb.third)))
        put("ble", ble.getStatusJson())
        put("audio_telemetry", audio.getTelemetryJson())
        put("audio_running", audio.running)
        put("audio_error", audio.lastError)
        put("ambilight_running", false)
        put("automation", getAutomationJson())
    }

    fun getFullStateJson(): JSONObject {
        val hwArr = JSONArray()
        BleProtocol.HARDWARE_MODES.forEach { (code, name) ->
            hwArr.put(JSONObject().put("code", code).put("name", name))
        }
        return JSONObject().apply {
            put("app", "leeeed")
            put("version", BuildConfig.VERSION_NAME)
            put("power", power)
            put("mode", mode)
            put("brightness", brightness)
            put("transition_ms", transitionMs)
            put("solid_hex", ColorMath.rgbToHex(solidRgb.first, solidRgb.second, solidRgb.third))
            put("live_hex", ColorMath.rgbToHex(currentRgb.first, currentRgb.second, currentRgb.third))
            put("live_rgb", JSONArray(listOf(currentRgb.first, currentRgb.second, currentRgb.third)))
            put("active_scene_id", activeSceneId ?: JSONObject.NULL)
            put("active_scene_speed", activeSceneSpeed)
            put("active_hw_mode", activeHwMode)
            put("hw_speed", hwSpeed)
            put("ble", ble.getStatusJson())
            put("audio", audio.getConfigJson())
            put("music_studio", studio.config())
            put("automation", getAutomationJson())
            put("circadian_curve", ColorMath.getCircadianCurveJson())
            put("calibration", getCalibrationJson())
            put("settings", JSONObject().apply {
                put("auto_connect", autoConnect)
                put("auto_reconnect", ble.autoReconnect)
                put("ble_fps", ble.targetFps)
                put("transition_ms", transitionMs)
                put("last_device_address", lastDeviceAddress)
                put("last_device_name", lastDeviceName)
            })
            put("favorite_colors", JSONArray(favoriteColors))
            put("favorite_scene_ids", JSONArray(favoriteSceneIds))
            put("scenes", scenesArray)
            put("hardware_modes", hwArr)
        }
    }

    fun shutdownAll() {
        StudioScreenService.stop(ctx)
        for (link in studioLinks.values) link.disconnect()
        studioLinks.clear()
        studioLinkPower.clear()
        effects.stop()
        audio.stop()
        ble.disconnect()
    }
}

class LedForegroundService : Service() {
    companion object {
        private const val CHANNEL_ID = "luminaled_fg"
        private const val NOTIF_ID = 7742
        private const val ACTION_TOGGLE = "com.luminaled.app.TOGGLE"
        private const val ACTION_STOP = "com.luminaled.app.STOP"
        private const val EXTRA_MIC = "with_mic"

        fun ensureRunning(ctx: Context, withMic: Boolean = false) {
            val intent = Intent(ctx, LedForegroundService::class.java).putExtra(EXTRA_MIC, withMic)
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    ctx.startForegroundService(intent)
                } else {
                    ctx.startService(intent)
                }
            } catch (_: Exception) {}
        }

        fun stop(ctx: Context) {
            try {
                ctx.stopService(Intent(ctx, LedForegroundService::class.java))
            } catch (_: Exception) {}
        }
    }

    private var wakeLock: PowerManager.WakeLock? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "LuminaLED::EffectsLock").apply {
            setReferenceCounted(false)
            acquire(12 * 60 * 60 * 1000L)
        }
        promoteForeground(withMic = false)
    }

    private fun promoteForeground(withMic: Boolean) {
        val notif = buildNotification()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                var types = ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                val hasMic = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
                if (withMic && hasMic) {
                    types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                }
                startForeground(NOTIF_ID, notif, types)
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
            } else {
                startForeground(NOTIF_ID, notif)
            }
        } catch (_: Exception) {
            try {
                startForeground(NOTIF_ID, notif)
            } catch (_: Exception) {
                stopSelf()
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.getBooleanExtra(EXTRA_MIC, false) == true) {
            promoteForeground(withMic = true)
        }
        when (intent?.action) {
            ACTION_TOGGLE -> LuminaAppCore.get(this).togglePower()
            ACTION_STOP -> {
                LuminaAppCore.get(this).shutdownAll()
                stopSelf()
                return START_NOT_STICKY
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {}
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "LuminaLED — Фоновая подсветка",
                NotificationManager.IMPORTANCE_LOW
            )
            ch.description = "Поддерживает плавные градиенты и цветомузыку при выключенном экране"
            getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
    }

    private fun buildNotification(): Notification {
        val openPi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val togglePi = PendingIntent.getService(
            this, 1, Intent(this, LedForegroundService::class.java).setAction(ACTION_TOGGLE),
            PendingIntent.FLAG_IMMUTABLE
        )
        val stopPi = PendingIntent.getService(
            this, 2, Intent(this, LedForegroundService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("leeeed активна")
            .setContentText("Плавная подсветка работает в фоне")
            .setSmallIcon(R.drawable.ic_launcher_orb)
            .setContentIntent(openPi)
            .setOngoing(true)
            .addAction(0, "Вкл / Выкл", togglePi)
            .addAction(0, "Стоп", stopPi)
            .build()
    }
}
