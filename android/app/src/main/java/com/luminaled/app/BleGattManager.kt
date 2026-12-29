package com.luminaled.app

import android.annotation.SuppressLint
import android.bluetooth.*
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

class BleGattManager(private val context: Context) {
    private val btManager = context.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
    private val adapter: BluetoothAdapter? get() = btManager.adapter
    private val mainHandler = Handler(Looper.getMainLooper())
    private val tsFmt = SimpleDateFormat("HH:mm:ss", Locale.US)

    @Volatile var connected = false
        private set
    @Volatile var connecting = false
        private set
    @Volatile var watchdogActive = false
        private set
    @Volatile var stateText: String = "Не подключено"
        private set
    @Volatile var deviceAddress: String? = null
        private set
    @Volatile var deviceName: String = ""
        private set
    @Volatile var deviceRssi: Int? = null
        private set
    @Volatile var lastError: String = ""
        private set
    @Volatile var packetsSent: Long = 0L
        private set
    @Volatile var reconnectCount: Int = 0
        private set
    @Volatile var lastHex: String = ""
        private set
    @Volatile var autoReconnect: Boolean = true
    @Volatile var writeNoResponse: Boolean = true
        private set
    @Volatile var encrypted: Boolean = false
        private set
    @Volatile var introDevice: Boolean = false
        private set
    @Volatile var protocolName: String = "elk"
        private set

    private var manualDisconnect = false
    private var gatt: BluetoothGatt? = null
    private var writeChar: BluetoothGattCharacteristic? = null
    private var readyCallback: (() -> Unit)? = null
    private var currentAttempt: Int = 0
    private var connectTimeoutRunnable: Runnable? = null
    private var reconnectRunnable: Runnable? = null
    private var fastScanCallback: ScanCallback? = null
    private var fastScanTimeoutRunnable: Runnable? = null
    private val connectGen = AtomicInteger(0)

    private val priorityQueue = LinkedBlockingQueue<ByteArray>(64)
    private val pendingColor = AtomicReference<ByteArray?>(null)
    @Volatile private var pendingForce: Boolean = false
    @Volatile private var lastSentColor: ByteArray? = null
    @Volatile var targetFps: Int = 50
        set(value) {
            field = value.coerceIn(20, 60)
            rssiFpsCap = computeAdaptiveFpsCeiling(field, deviceRssi)
            effectiveFps = minOf(field, rssiFpsCap)
        }
    @Volatile var effectiveFps: Int = 50
        private set
    @Volatile private var rssiFpsCap: Int = 50
    @Volatile var liveFps: Double = 0.0
    @Volatile var writeMs: Double = 0.0
    private val recentWriteTimes = ArrayDeque<Long>(64)
    private val recentDursMs = ArrayDeque<Double>(25)
    private val wakeLockObj = Object()
    @Volatile private var writeLatch: CountDownLatch? = null
    @Volatile private var lastWriteStatus: Int = BluetoothGatt.GATT_SUCCESS
    @Volatile private var writerAlive = true
    @Volatile private var consecutiveWriteErrors = 0
    @Volatile private var consecutiveGattFailures = 0
    @Volatile private var gattDeadlock = false
    @Volatile private var lastThrottleMs = 0L

    private val eventsLock = Any()
    private val events = ArrayDeque<JSONObject>(80)
    @Volatile var eventSeq: Int = 0
        private set

    private var scanCallback: ScanCallback? = null

    init {
        logEvent("info", "Android BLE-модуль готов")
        Thread({ writerLoop() }, "LuminaBleWriter").apply { isDaemon = true; start() }
    }

    private fun logEvent(level: String, msg: String) {
        val ts = synchronized(tsFmt) { tsFmt.format(Date()) }
        val obj = JSONObject().apply {
            put("ts", ts)
            put("level", level)
            put("msg", msg)
        }
        synchronized(eventsLock) {
            if (events.size >= 80) events.removeFirst()
            events.addLast(obj)
            eventSeq++
        }
    }

    fun getBleLogJson(): JSONObject {
        val arr = JSONArray()
        synchronized(eventsLock) {
            events.forEach { arr.put(it) }
        }
        return JSONObject().apply {
            put("events", arr)
            put("log_path", "")
        }
    }

    fun clearEvents() {
        synchronized(eventsLock) {
            events.clear()
            eventSeq++
        }
    }

    private fun statusCodeLabel(status: Int): String = when (status) {
        8 -> "таймаут радиоканала (8)"
        19 -> "лента закрыла соединение (19)"
        22 -> "разрыв на стороне телефона (22)"
        129 -> "внутренняя ошибка GATT (129)"
        133 -> "сбой стека BLE Android (133)"
        257 -> "GATT-ошибка (257)"
        else -> "статус $status"
    }

    private fun computeAdaptiveFpsCeiling(target: Int, rssi: Int?): Int {
        val tgt = target.coerceIn(20, 60)
        if (rssi == null || rssi > -84) return tgt
        if (rssi >= -87) return minOf(tgt, 40)
        return minOf(tgt, 35)
    }

    fun getStatusJson(): JSONObject = JSONObject().apply {
        put("connected", connected)
        put("connecting", connecting)
        put("watchdog_active", watchdogActive)
        put("state_text", stateText)
        put("address", deviceAddress ?: "")
        put("name", deviceName)
        if (deviceRssi != null) put("rssi", deviceRssi) else put("rssi", JSONObject.NULL)
        put("encrypted", encrypted)
        put("protocol", protocolName)
        put("no_response", writeNoResponse)
        put("last_error", lastError)
        put("packets_sent", packetsSent)
        put("reconnect_count", reconnectCount)
        put("last_hex", lastHex)
        put("auto_reconnect", autoReconnect)
        put("can_reset_bt", true)
        put("can_hard_reset_bt", false)
        put("gatt_deadlock", gattDeadlock)
        put("gatt_stuck_hint", consecutiveGattFailures >= 2 || gattDeadlock)
        put("target_fps", targetFps)
        put("effective_fps", effectiveFps)
        put("live_fps", liveFps)
        put("write_ms", writeMs)
        put("event_seq", eventSeq)
    }

    private fun refreshDeviceCache(g: BluetoothGatt) {
        try {
            val m = g.javaClass.getMethod("refresh")
            m.invoke(g)
            logEvent("info", "GATT-кэш Android очищен (refresh)")
        } catch (_: Exception) {}
    }

    @SuppressLint("MissingPermission")
    fun scanDevices(showAll: Boolean, onDone: (JSONArray) -> Unit) {
        val bt = adapter
        if (bt == null || !bt.isEnabled) {
            lastError = "Bluetooth выключен на телефоне"
            logEvent("error", lastError)
            onDone(JSONArray())
            return
        }
        val scanner = bt.bluetoothLeScanner
        if (scanner == null) {
            lastError = "BLE-сканер недоступен"
            logEvent("error", lastError)
            onDone(JSONArray())
            return
        }

        stopScan()
        logEvent("info", "Сканирование BLE (4.5с)...")
        val found = ConcurrentHashMap<String, JSONObject>()
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val dev = result.device ?: return
                val addr = dev.address ?: return
                val name = (result.scanRecord?.deviceName ?: dev.name ?: "").trim()
                val uuids = result.scanRecord?.serviceUuids?.map { it.uuid.toString().lowercase() } ?: emptyList()
                val supported = BleProtocol.isSupportedDevice(name, uuids)
                if (!showAll && !supported) return
                val connectable = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) result.isConnectable else true
                val obj = JSONObject().apply {
                    put("address", addr)
                    put("name", if (name.isNotEmpty()) name else "BLE ${addr.takeLast(5)}")
                    put("rssi", result.rssi)
                    put("supported", supported)
                    put("encrypted", BleProtocol.isEncryptedDevice(name))
                    put("protocol", BleProtocol.detectProtocolHint(name, uuids))
                    put("connectable", connectable)
                }
                found[addr] = obj
            }

            override fun onScanFailed(errorCode: Int) {
                lastError = "Ошибка сканирования BLE (код $errorCode)"
                logEvent("error", lastError)
            }
        }
        scanCallback = cb

        try {
            val settings = ScanSettings.Builder()
                .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
                .build()
            scanner.startScan(null, settings, cb)
            mainHandler.postDelayed({
                stopScan()
                val sorted = found.values.sortedWith(
                    compareBy<JSONObject> { !it.optBoolean("supported", false) }
                        .thenByDescending { it.optInt("rssi", -100) }
                )
                val arr = JSONArray()
                sorted.forEach { arr.put(it) }
                logEvent("info", "Найдено BLE-устройств: ${arr.length()}")
                onDone(arr)
            }, 4500L)
        } catch (e: Exception) {
            lastError = "Нет разрешения на сканирование Bluetooth: ${e.message}"
            logEvent("error", lastError)
            onDone(JSONArray())
        }
    }

    @SuppressLint("MissingPermission")
    fun stopScan() {
        val cb = scanCallback
        if (cb != null) {
            scanCallback = null
            try { adapter?.bluetoothLeScanner?.stopScan(cb) } catch (_: Exception) {}
        }
        stopFastScan()
    }

    @SuppressLint("MissingPermission")
    private fun stopFastScan() {
        fastScanTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
        fastScanTimeoutRunnable = null
        val fcb = fastScanCallback
        if (fcb != null) {
            fastScanCallback = null
            try { adapter?.bluetoothLeScanner?.stopScan(fcb) } catch (_: Exception) {}
        }
    }

    /** Targeted early-exit BLE scan so Android refreshes its address cache and Watchdog avoids GATT 133 spam. */
    @SuppressLint("MissingPermission")
    private fun findDeviceFast(
        normAddr: String,
        timeoutMs: Long,
        gen: Int,
        onDone: (BluetoothDevice?, Int?) -> Unit
    ) {
        stopFastScan()
        val scanner = adapter?.bluetoothLeScanner
        if (scanner == null) {
            onDone(null, null)
            return
        }
        var delivered = false
        val deliver: (BluetoothDevice?, Int?) -> Unit = { dev, rssi ->
            if (!delivered) {
                delivered = true
                stopFastScan()
                if (connectGen.get() == gen && !manualDisconnect) {
                    onDone(dev, rssi)
                }
            }
        }
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val d = result.device ?: return
                if (d.address.equals(normAddr, ignoreCase = true)) {
                    val nm = (result.scanRecord?.deviceName ?: d.name ?: "").trim()
                    if (nm.isNotEmpty() && (deviceName.isBlank() || deviceName.startsWith("BLE "))) {
                        deviceName = nm
                    }
                    deliver(d, result.rssi)
                }
            }
            override fun onScanFailed(errorCode: Int) {
                deliver(null, null)
            }
        }
        fastScanCallback = cb
        val timeoutRun = Runnable { deliver(null, null) }
        fastScanTimeoutRunnable = timeoutRun
        mainHandler.postDelayed(timeoutRun, timeoutMs)
        try {
            val filter = ScanFilter.Builder().setDeviceAddress(normAddr).build()
            val settings = ScanSettings.Builder()
                .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
                .build()
            scanner.startScan(listOf(filter), settings, cb)
        } catch (_: Exception) {
            deliver(null, null)
        }
    }

    private fun cancelScheduledTimers() {
        connectTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
        connectTimeoutRunnable = null
        reconnectRunnable?.let { mainHandler.removeCallbacks(it) }
        reconnectRunnable = null
        stopFastScan()
    }

    @SuppressLint("MissingPermission")
    fun resetCacheAndReconnect(): JSONObject {
        val bt = adapter
        if (bt == null || !bt.isEnabled) {
            lastError = "Включите Bluetooth на телефоне"
            logEvent("error", lastError)
            return JSONObject().put("ok", false).put("error", lastError).put("status", getStatusJson())
        }
        manualDisconnect = false
        consecutiveGattFailures = 0
        gattDeadlock = false
        logEvent("warn", "Очистка GATT-кэша Android и переподключение...")
        gatt?.let { refreshDeviceCache(it) }
        disconnectInternal(keepFlags = true)
        val addr = deviceAddress
        if (!addr.isNullOrBlank()) {
            mainHandler.postDelayed({
                if (!manualDisconnect) {
                    connectAttempt(addr, attempt = 1, isWatchdog = false, preScan = true)
                }
            }, 420L)
        }
        return JSONObject()
            .put("ok", true)
            .put("message", "GATT-кэш Android очищен — переподключаюсь...")
            .put("status", getStatusJson())
    }

    @SuppressLint("MissingPermission")
    fun connect(address: String, name: String = "", onReady: (() -> Unit)? = null) {
        val bt = adapter
        if (bt == null || !bt.isEnabled) {
            lastError = "Включите Bluetooth на телефоне"
            logEvent("error", lastError)
            return
        }
        manualDisconnect = false
        watchdogActive = false
        consecutiveGattFailures = 0
        gattDeadlock = false
        readyCallback = onReady
        val normAddr = address.trim().uppercase()
        deviceAddress = normAddr
        if (name.isNotBlank()) deviceName = name.trim()
        connectAttempt(normAddr, attempt = 1, isWatchdog = false, preScan = false)
    }

    @SuppressLint("MissingPermission")
    private fun connectAttempt(normAddr: String, attempt: Int, isWatchdog: Boolean, preScan: Boolean = false) {
        val bt = adapter
        if (bt == null || !bt.isEnabled) {
            connecting = false
            connected = false
            lastError = "Bluetooth выключен на телефоне"
            stateText = "Нет подключения"
            return
        }
        val gen = connectGen.incrementAndGet()
        cancelScheduledTimers()
        stopScan()
        disconnectInternal(keepFlags = true)

        currentAttempt = attempt
        connecting = true
        connected = false
        watchdogActive = isWatchdog
        if (attempt == 1) lastError = ""

        if (preScan) {
            stateText = if (isWatchdog) "Watchdog · поиск..." else "Попытка $attempt/3 · поиск..."
            findDeviceFast(normAddr, if (isWatchdog) 3500L else 4200L, gen) { scannedDev, rssi ->
                if (connectGen.get() != gen || manualDisconnect) return@findDeviceFast
                if (rssi != null) deviceRssi = rssi
                if (scannedDev == null && isWatchdog) {
                    // Strip is powered off or held by PC — stay quiet and avoid GATT 133 spam!
                    scheduleWatchdog(normAddr, 9500L)
                    return@findDeviceFast
                }
                if (scannedDev != null) {
                    logEvent("info", "Лента найдена в эфире (RSSI ${rssi ?: "?"} dBm) — открываю GATT...")
                }
                mainHandler.postDelayed({
                    if (connectGen.get() == gen && !manualDisconnect) {
                        openGattInternal(bt, scannedDev ?: bt.getRemoteDevice(normAddr), normAddr, attempt, isWatchdog, gen)
                    }
                }, 160L)
            }
            return
        }

        openGattInternal(bt, bt.getRemoteDevice(normAddr), normAddr, attempt, isWatchdog, gen)
    }

    @SuppressLint("MissingPermission")
    private fun openGattInternal(
        bt: BluetoothAdapter,
        remote: BluetoothDevice,
        normAddr: String,
        attempt: Int,
        isWatchdog: Boolean,
        gen: Int
    ) {
        stateText = if (isWatchdog) "Watchdog · GATT..." else "Попытка $attempt/3 · BLE..."
        logEvent("info", "Попытка $attempt/3 подключения к $normAddr...")

        // Hard 12-second connect+discover timeout so Android never hangs forever!
        val timeoutTask = Runnable {
            if (connectGen.get() != gen || connected || manualDisconnect) return@Runnable
            consecutiveGattFailures++
            val wasDiscovering = stateText.contains("GATT")
            if (wasDiscovering) gattDeadlock = true
            logEvent("warn", "Таймаут подключения (12с) на попытке $attempt/3")
            val staleGatt = gatt
            if (staleGatt != null) refreshDeviceCache(staleGatt)
            disconnectInternal(keepFlags = true)
            val msg = if (wasDiscovering) {
                "GATT-тупик: радиоканал открылся, но лента не отдала сервисы. Перевключите питание ленты на 15 сек или нажмите «Сброс кэша»."
            } else {
                "Таймаут подключения к ленте (возможно занята ПК или выключена)"
            }
            handleConnectFailure(normAddr, attempt, msg, isWatchdog)
        }
        connectTimeoutRunnable = timeoutTask
        mainHandler.postDelayed(timeoutTask, 12_000L)

        try {
            if (deviceName.isBlank() && !remote.name.isNullOrBlank()) {
                deviceName = remote.name.trim()
            }
            encrypted = BleProtocol.isEncryptedDevice(deviceName)
            introDevice = deviceName.uppercase().contains("INTRO")

            gatt = remote.connectGatt(context, false, object : BluetoothGattCallback() {
                override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
                    if (connectGen.get() != gen) {
                        try { g.close() } catch (_: Exception) {}
                        return
                    }
                    if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                        stateText = "Чтение GATT..."
                        logEvent("info", "Радиоканал открыт, стабилизация 350 мс...")
                        try { g.requestConnectionPriority(BluetoothGatt.CONNECTION_PRIORITY_HIGH) } catch (_: Exception) {}
                        // Classic Android BLE 350ms settle delay prevents empty services / status 129-133
                        mainHandler.postDelayed({
                            if (connectGen.get() == gen && gatt === g && !manualDisconnect) {
                                g.discoverServices()
                            }
                        }, 350L)
                    } else {
                        val wasConn = connected
                        connectTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
                        connectTimeoutRunnable = null
                        connected = false
                        connecting = false
                        writeChar = null
                        if (status != BluetoothGatt.GATT_SUCCESS) {
                            consecutiveGattFailures++
                            refreshDeviceCache(g)
                        }
                        try { g.close() } catch (_: Exception) {}
                        if (gatt === g) gatt = null

                        if (manualDisconnect) {
                            stateText = "Не подключено"
                            return
                        }
                        val reason = if (status != BluetoothGatt.GATT_SUCCESS) {
                            "Разрыв BLE: ${statusCodeLabel(status)}"
                        } else {
                            "Соединение с лентой закрыто"
                        }
                        if (wasConn) {
                            lastError = reason
                            stateText = "Связь потеряна"
                            logEvent("warn", reason)
                            if (autoReconnect) {
                                scheduleWatchdog(normAddr, 2500L)
                            }
                        } else {
                            logEvent("warn", "Попытка $attempt/3 сорвалась: $reason")
                            handleConnectFailure(normAddr, attempt, reason, isWatchdog)
                        }
                    }
                }

                override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
                    if (connectGen.get() != gen) return
                    connectTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
                    connectTimeoutRunnable = null

                    if (status != BluetoothGatt.GATT_SUCCESS || g.services.isEmpty()) {
                        consecutiveGattFailures++
                        val err = if (g.services.isEmpty()) {
                            "Пустая таблица GATT-сервисов — очищаю кэш Android"
                        } else {
                            "Не удалось прочитать GATT-сервисы (${statusCodeLabel(status)})"
                        }
                        logEvent("warn", err)
                        refreshDeviceCache(g)
                        disconnectInternal(keepFlags = true)
                        handleConnectFailure(normAddr, attempt, err, isWatchdog)
                        return
                    }
                    var foundChar = g.getService(BleProtocol.SERVICE_UUID)
                        ?.getCharacteristic(BleProtocol.WRITE_CHAR_UUID)
                    var detectedProto = "elk"
                    if (foundChar == null) {
                        outer@ for (svc in g.services) {
                            val su = svc.uuid.toString().lowercase()
                            for (ch in svc.characteristics) {
                                val cu = ch.uuid.toString().lowercase()
                                if (cu == BleProtocol.GOVEE_WRITE_CHAR_UUID) { foundChar = ch; detectedProto = "govee"; break@outer }
                                if (cu.contains("ffd9") || cu.contains("ffe9")) { foundChar = ch; detectedProto = "triones"; break@outer }
                                if (cu.contains("ee02")) { foundChar = ch; detectedProto = "bjled"; break@outer }
                            }
                            if (listOf("fff0", "ffd5", "ffe5", "ffe0", "ffb0", "ae30", "ee01", "ffff").any { su.contains(it) }) {
                                for (ch in svc.characteristics) {
                                    val props = ch.properties
                                    if ((props and BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE) != 0 ||
                                        (props and BluetoothGattCharacteristic.PROPERTY_WRITE) != 0
                                    ) {
                                        foundChar = ch
                                        detectedProto = when {
                                            su.contains("ffd5") || su.contains("ffe5") -> "triones"
                                            su.contains("ee01") -> "bjled"
                                            else -> "elk"
                                        }
                                        break@outer
                                    }
                                }
                            }
                        }
                    }
                    if (foundChar == null) {
                        consecutiveGattFailures++
                        val err = "Не найдена характеристика управления LED"
                        logEvent("warn", "$err — очищаю GATT-кэш")
                        refreshDeviceCache(g)
                        disconnectInternal(keepFlags = true)
                        handleConnectFailure(normAddr, attempt, err, isWatchdog)
                        return
                    }
                    writeChar = foundChar
                    protocolName = detectedProto
                    encrypted = (detectedProto == "elk") && BleProtocol.isEncryptedDevice(deviceName)
                    writeNoResponse = (foundChar.properties and BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE) != 0
                    lastSentColor = null
                    consecutiveWriteErrors = 0
                    consecutiveGattFailures = 0
                    gattDeadlock = false
                    recentDursMs.clear()
                    recentWriteTimes.clear()
                    lastThrottleMs = System.currentTimeMillis()
                    rssiFpsCap = computeAdaptiveFpsCeiling(targetFps, deviceRssi)
                    effectiveFps = if ((deviceRssi ?: -60) <= -84) minOf(rssiFpsCap, 30) else rssiFpsCap
                    connected = true
                    connecting = false
                    watchdogActive = false
                    lastError = ""
                    stateText = "Подключено"
                    if (isWatchdog) reconnectCount++
                    logEvent("info", "Подключено к ${deviceName.ifBlank { "ELK-BLEDOM" }} (proto=$detectedProto, no_resp=$writeNoResponse)")
                    try { g.readRemoteRssi() } catch (_: Exception) {}
                    readyCallback?.invoke()
                }

                override fun onReadRemoteRssi(g: BluetoothGatt, rssi: Int, status: Int) {
                    if (status == BluetoothGatt.GATT_SUCCESS && gatt === g) {
                        deviceRssi = rssi
                        rssiFpsCap = computeAdaptiveFpsCeiling(targetFps, rssi)
                        if (effectiveFps > rssiFpsCap) effectiveFps = rssiFpsCap
                    }
                }

                override fun onCharacteristicWrite(
                    g: BluetoothGatt,
                    characteristic: BluetoothGattCharacteristic,
                    status: Int
                ) {
                    lastWriteStatus = status
                    writeLatch?.countDown()
                }
            }, BluetoothDevice.TRANSPORT_LE)
        } catch (e: Exception) {
            connectTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
            connectTimeoutRunnable = null
            connecting = false
            connected = false
            val err = "Ошибка подключения BLE: ${e.message}"
            logEvent("error", err)
            handleConnectFailure(normAddr, attempt, err, isWatchdog)
        }
    }

    private fun handleConnectFailure(normAddr: String, attempt: Int, reason: String, isWatchdog: Boolean) {
        if (manualDisconnect) return
        lastError = reason
        if (!isWatchdog && attempt < 3) {
            val delayMs = 1200L * attempt
            stateText = "Повтор ${attempt + 1}/3..."
            val task = Runnable {
                if (!manualDisconnect && !connected) {
                    // Use scan-assisted connect on retry 2 & 3 to refresh Android's BLE address/type cache!
                    connectAttempt(normAddr, attempt + 1, isWatchdog = false, preScan = true)
                }
            }
            reconnectRunnable = task
            mainHandler.postDelayed(task, delayMs)
        } else if (autoReconnect) {
            scheduleWatchdog(normAddr, if (isWatchdog) 10_000L else 5500L)
        } else {
            connecting = false
            watchdogActive = false
            stateText = "Нет подключения"
        }
    }

    private fun scheduleWatchdog(normAddr: String, delayMs: Long) {
        if (manualDisconnect || !autoReconnect) return
        connecting = false
        watchdogActive = true
        stateText = "Ожидание ленты..."
        val task = Runnable {
            if (!manualDisconnect && !connected && !connecting && autoReconnect) {
                // Passive scan first so Android Watchdog doesn't trigger GATT 133 while PC owns the strip!
                connectAttempt(normAddr, attempt = 1, isWatchdog = true, preScan = true)
            }
        }
        reconnectRunnable = task
        mainHandler.postDelayed(task, delayMs)
    }

    fun disconnect() {
        manualDisconnect = true
        watchdogActive = false
        connectGen.incrementAndGet()
        cancelScheduledTimers()
        logEvent("info", "Отключение по запросу пользователя")
        disconnectInternal(keepFlags = false)
    }

    @SuppressLint("MissingPermission")
    private fun disconnectInternal(keepFlags: Boolean) {
        connected = false
        connecting = false
        if (!keepFlags) {
            watchdogActive = false
            stateText = "Не подключено"
        }
        writeChar = null
        pendingColor.set(null)
        pendingForce = false
        lastSentColor = null
        writeLatch?.countDown()
        val g = gatt
        gatt = null
        if (g != null) {
            try { g.disconnect() } catch (_: Exception) {}
            // Give Android BLE stack 120ms to send LL_TERMINATE_IND before closing clientIf handle!
            mainHandler.postDelayed({
                try { g.close() } catch (_: Exception) {}
            }, 120L)
        }
    }

    fun sendColorFast(r: Int, g: Int, b: Int, force: Boolean = false) {
        if (!connected) return
        val pkt = BleProtocol.cmdColor(r, g, b, protocolName)
        if (pkt.isEmpty()) return
        val last = lastSentColor
        if (!force && last != null && last.contentEquals(pkt) && pendingColor.get() == null) return
        pendingForce = force
        pendingColor.set(pkt)
        synchronized(wakeLockObj) { wakeLockObj.notifyAll() }
    }

    fun sendCommand(pkt: ByteArray) {
        if (!connected || pkt.isEmpty()) return
        lastSentColor = null
        if (pkt.size == 9 && (pkt[0].toInt() and 0xFF) == 0x7E) {
            val cmd = pkt[2].toInt() and 0xFF
            if (cmd == 0x03 || cmd == 0x04) pendingColor.set(null)
        }
        if (!priorityQueue.offer(pkt)) {
            priorityQueue.poll()
            priorityQueue.offer(pkt)
        }
        synchronized(wakeLockObj) { wakeLockObj.notifyAll() }
    }

    @SuppressLint("MissingPermission")
    @Suppress("DEPRECATION")
    private fun writerLoop() {
        var lastWriteMs = 0L
        var lastWriteStartNs = 0L
        var lastRssiPollMs = 0L
        while (writerAlive) {
            if (priorityQueue.isEmpty() && pendingColor.get() == null) {
                synchronized(wakeLockObj) {
                    if (priorityQueue.isEmpty() && pendingColor.get() == null) {
                        try { wakeLockObj.wait(1000L) } catch (_: InterruptedException) {}
                    }
                }
                val now = System.currentTimeMillis()
                if (connected) {
                    if (now - lastRssiPollMs > 8000L) {
                        lastRssiPollMs = now
                        try { gatt?.readRemoteRssi() } catch (_: Exception) {}
                    }
                    val last = lastSentColor
                    if (last != null && lastWriteMs > 0L && now - lastWriteMs >= 18_000L) {
                        pendingForce = true
                        pendingColor.set(last)
                        continue
                    }
                }
                continue
            }

            if (priorityQueue.isEmpty()) {
                val minGap = maxOf(16L, 1000L / effectiveFps.coerceIn(20, 60))
                val waitMs = minGap - (System.nanoTime() - lastWriteStartNs) / 1_000_000L
                if (waitMs > 0L) {
                    try { Thread.sleep(waitMs) } catch (_: InterruptedException) {}
                }
            }

            var pkt = priorityQueue.poll()
            val isColor = pkt == null
            val force = if (isColor) pendingForce else true
            if (pkt == null) {
                pendingForce = false
                pkt = pendingColor.getAndSet(null)
            }
            if (pkt == null) continue
            if (isColor && !force && lastSentColor?.contentEquals(pkt) == true) continue

            val g = gatt
            val ch = writeChar
            if (!connected || g == null || ch == null) continue

            val wire = BleProtocol.encodeForDevice(pkt, encrypted, protocolName)
            val writeType = if (writeNoResponse) {
                BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE
            } else {
                BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
            }

            val latch = CountDownLatch(1)
            writeLatch = latch
            lastWriteStatus = BluetoothGatt.GATT_SUCCESS
            val t0 = System.nanoTime()
            val started = try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    g.writeCharacteristic(ch, wire, writeType) == BluetoothStatusCodes.SUCCESS
                } else {
                    ch.writeType = writeType
                    ch.value = wire
                    g.writeCharacteristic(ch)
                }
            } catch (e: Exception) {
                lastError = "Ошибка записи BLE: ${e.message}"
                false
            }

            if (started) {
                val acked = try { latch.await(260L, TimeUnit.MILLISECONDS) } catch (_: InterruptedException) { false }
                val writeOk = acked && lastWriteStatus == BluetoothGatt.GATT_SUCCESS
                val nowMs = System.currentTimeMillis()
                val dur = (System.nanoTime() - t0) / 1_000_000.0
                writeMs = Math.round(dur * 10.0) / 10.0
                lastWriteStartNs = t0
                lastWriteMs = nowMs
                if (writeOk) {
                    consecutiveWriteErrors = 0
                    if (isColor) lastSentColor = pkt
                    packetsSent++
                    lastHex = BleProtocol.toHex(wire)
                    recentWriteTimes.addLast(nowMs)
                    while (recentWriteTimes.isNotEmpty() && nowMs - recentWriteTimes.first() > 1000L) {
                        recentWriteTimes.removeFirst()
                    }
                    liveFps = recentWriteTimes.size.toDouble()

                    if (recentDursMs.size >= 25) recentDursMs.removeFirst()
                    recentDursMs.addLast(dur)
                    if (recentDursMs.size >= 10) {
                        val avg = recentDursMs.average()
                        val fpsCap = minOf(targetFps, rssiFpsCap)
                        if (avg > 28.0 && effectiveFps > 25 && nowMs - lastThrottleMs > 5000L) {
                            lastThrottleMs = nowMs
                            effectiveFps = maxOf(25, effectiveFps - 5)
                            logEvent("warn", "Адаптивный поток: $effectiveFps FPS (задержка ${Math.round(avg)} мс)")
                        } else if (avg < 11.0 && effectiveFps < fpsCap && nowMs - lastThrottleMs > 18_000L) {
                            lastThrottleMs = nowMs
                            effectiveFps = minOf(fpsCap, effectiveFps + 5)
                        }
                    }
                } else {
                    consecutiveWriteErrors++
                    val errKind = if (!acked) "таймаут ответа записи" else statusCodeLabel(lastWriteStatus)
                    logEvent("warn", "Сбой записи BLE ($consecutiveWriteErrors/5): $errKind")
                    if (consecutiveWriteErrors >= 5 && connected && !manualDisconnect) {
                        logEvent("error", "Завис канал записи BLE — перезапуск соединения")
                        val addr = deviceAddress
                        disconnectInternal(keepFlags = true)
                        if (addr != null && autoReconnect) {
                            mainHandler.post { scheduleWatchdog(addr, 2500L) }
                        }
                    }
                }
            } else {
                consecutiveWriteErrors++
                if (consecutiveWriteErrors >= 4 && connected && !manualDisconnect) {
                    logEvent("error", "Серия сбоев записи BLE — перезапуск соединения")
                    val addr = deviceAddress
                    disconnectInternal(keepFlags = true)
                    if (addr != null && autoReconnect) {
                        mainHandler.post { scheduleWatchdog(addr, 2000L) }
                    }
                }
                try { Thread.sleep(45L) } catch (_: InterruptedException) {}
            }
        }
    }

    fun shutdown() {
        writerAlive = false
        stopScan()
        disconnect()
        synchronized(wakeLockObj) { wakeLockObj.notifyAll() }
    }
}
