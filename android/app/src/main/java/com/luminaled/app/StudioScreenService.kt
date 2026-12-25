package com.luminaled.app

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.view.WindowManager
import androidx.core.content.ContextCompat
import kotlin.math.*

/** Samples screen color; frames stay in the ImageReader and are never saved. */
class StudioScreenService : Service() {
    companion object {
        private const val CHANNEL = "leeeed_screen_color"
        private const val PERMISSION_DATA = "screen_projection_result"

        fun start(context: Context, data: Intent) {
            ContextCompat.startForegroundService(context,
                Intent(context, StudioScreenService::class.java).putExtra(PERMISSION_DATA, data))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, StudioScreenService::class.java))
        }
    }

    private val handler = Handler(Looper.getMainLooper())
    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private lateinit var controller: AndroidLuminaController
    private var lastSample = 0L
    private var smoothed: Triple<Double, Double, Double>? = null
    private val callback = object : MediaProjection.Callback() {
        override fun onStop() { stopSelf() }
        override fun onCapturedContentResize(width: Int, height: Int) { resize(width, height) }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (projection != null) return START_NOT_STICKY
        controller = LuminaAppCore.get(this)
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "Цвет экрана", NotificationManager.IMPORTANCE_LOW))
        val notification = Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_tile_leeeed)
            .setContentTitle("Экран + музыка").setContentText("Цвет экрана используется для подсветки")
            .setOngoing(true).build()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(7743, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
            } else {
                startForeground(7743, notification)
            }
            @Suppress("DEPRECATION")
            val data = intent?.getParcelableExtra<Intent>(PERMISSION_DATA)
            if (data == null || !controller.canCaptureStudioScreen()) {
                stopSelf()
                return START_NOT_STICKY
            }
            val active = getSystemService(MediaProjectionManager::class.java)
                .getMediaProjection(Activity.RESULT_OK, data) ?: error("Screen capture unavailable")
            projection = active
            active.registerCallback(callback, handler)
            val (width, height) = screenSize()
            val target = captureSize(width, height)
            val imageReader = createReader(target.first, target.second)
            reader = imageReader
            display = active.createVirtualDisplay("leeeed screen color", target.first, target.second, density(),
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, imageReader.surface, null, handler)
                ?: error("Virtual display unavailable")
            controller.setStudioScreenActive(true)
        } catch (e: Exception) {
            android.util.Log.w("leeeed.screen", "Screen capture unavailable", e)
            stopSelf()
        }
        return START_NOT_STICKY
    }

    @Suppress("DEPRECATION")
    private fun screenSize(): Pair<Int, Int> {
        val windows = getSystemService(WindowManager::class.java)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val bounds = windows.maximumWindowMetrics.bounds
            bounds.width() to bounds.height()
        } else {
            val real = android.util.DisplayMetrics()
            windows.defaultDisplay.getRealMetrics(real)
            real.widthPixels to real.heightPixels
        }
    }

    private fun density() = resources.configuration.densityDpi

    private fun captureSize(width: Int, height: Int): Pair<Int, Int> {
        val scale = 72.0 / max(1, max(width, height))
        return max(8, (width * scale).roundToInt()) to max(8, (height * scale).roundToInt())
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (Build.VERSION.SDK_INT < 34) {
            val (width, height) = screenSize()
            resize(width, height)
        }
    }

    private fun resize(width: Int, height: Int) {
        val active = display ?: return
        val (w, h) = captureSize(width, height)
        if (reader?.width == w && reader?.height == h) return
        val next = createReader(w, h)
        val old = reader
        try {
            active.resize(w, h, density())
            active.surface = next.surface
            reader = next
            old?.close()
        } catch (e: RuntimeException) {
            next.close()
            stopSelf()
        }
    }

    private fun createReader(width: Int, height: Int): ImageReader =
        ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2).apply {
            setOnImageAvailableListener({ source ->
                if (source !== reader) return@setOnImageAvailableListener
                source.acquireLatestImage()?.use { image ->
                    val now = SystemClock.elapsedRealtime()
                    if (now - lastSample < 80) return@use
                    lastSample = now
                    val plane = image.planes[0]
                    val buffer = plane.buffer
                    var r = 0.0; var g = 0.0; var b = 0.0; var total = 0.0
                    for (y in 0 until image.height step 2) {
                        for (x in 0 until image.width step 2) {
                            val index = y * plane.rowStride + x * plane.pixelStride
                            if (index + 2 >= buffer.limit()) continue
                            val rr = buffer[index].toInt() and 255
                            val gg = buffer[index + 1].toInt() and 255
                            val bb = buffer[index + 2].toInt() and 255
                            val light = maxOf(rr, gg, bb)
                            if (light <= 10) continue
                            val weight = 1.0 + (light - minOf(rr, gg, bb)) / 120.0
                            r += rr * weight; g += gg * weight; b += bb * weight; total += weight
                        }
                    }
                    val divisor = max(1.0, total)
                    val previous = smoothed ?: Triple(r / divisor, g / divisor, b / divisor)
                    val color = Triple(previous.first * 0.55 + r / divisor * 0.45,
                        previous.second * 0.55 + g / divisor * 0.45, previous.third * 0.55 + b / divisor * 0.45)
                    smoothed = color
                    controller.setStudioScreenColor(color)
                }
            }, handler)
        }

    override fun onDestroy() {
        if (::controller.isInitialized) controller.setStudioScreenActive(false)
        display?.release()
        reader?.close()
        reader = null
        projection?.unregisterCallback(callback)
        projection?.stop()
        super.onDestroy()
    }
}
