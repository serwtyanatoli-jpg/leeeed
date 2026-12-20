package com.luminaled.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.view.View
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import org.json.JSONObject

class MainActivity : AppCompatActivity() {
    private lateinit var webView: WebView
    private lateinit var ctrl: AndroidLuminaController
    private var pendingBleAction: (() -> Unit)? = null
    private var pendingMicAction: (() -> Unit)? = null

    private val blePermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val granted = results.values.all { it }
        if (granted) {
            pendingBleAction?.invoke()
        } else {
            toastJs("Нужны разрешения Bluetooth для поиска и подключения к ленте")
        }
        pendingBleAction = null
    }

    private val micPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            pendingMicAction?.invoke()
        } else {
            toastJs("Нужен доступ к микрофону для цветомузыки")
        }
        pendingMicAction = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ctrl = LuminaAppCore.get(this)

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#050608"))
            setLayerType(View.LAYER_TYPE_HARDWARE, null)
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = true
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            // Native 1:1 viewport scaling (prevents horizontal cropping on Android phones)
            settings.useWideViewPort = false
            settings.loadWithOverviewMode = false
            webViewClient = WebViewClient()
            webChromeClient = WebChromeClient()
        }
        webView.addJavascriptInterface(LuminaBridge(this, webView, ctrl), "LuminaNative")
        setContentView(webView)
        webView.loadUrl("file:///android_asset/web/index.html")

        ctrl.onConnectCallback = { ok, msg ->
            val q = JSONObject.quote(msg)
            runOnUiThread {
                webView.evaluateJavascript("if(window.__onAndroidConnectResult) window.__onAndroidConnectResult($ok, $q);", null)
            }
        }

        ensureBlePermissions {
            LedForegroundService.ensureRunning(this, withMic = false)
            ctrl.tryAutoConnect()
        }
    }

    private fun requiredBlePermissions(): Array<String> {
        val list = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            list.add(Manifest.permission.BLUETOOTH_SCAN)
            list.add(Manifest.permission.BLUETOOTH_CONNECT)
        } else {
            list.add(Manifest.permission.ACCESS_FINE_LOCATION)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            list.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        return list.toTypedArray()
    }

    fun ensureBlePermissions(onGranted: () -> Unit) {
        val missing = requiredBlePermissions().filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) {
            onGranted()
        } else {
            pendingBleAction = onGranted
            runOnUiThread { blePermLauncher.launch(missing.toTypedArray()) }
        }
    }

    fun ensureMicPermission(onGranted: () -> Unit) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            onGranted()
        } else {
            pendingMicAction = onGranted
            runOnUiThread { micPermLauncher.launch(Manifest.permission.RECORD_AUDIO) }
        }
    }

    fun exitAppCleanly() {
        ctrl.shutdownAll()
        LedForegroundService.stop(this)
        runOnUiThread { finishAndRemoveTask() }
    }

    private fun toastJs(msg: String) {
        val q = JSONObject.quote(msg)
        runOnUiThread {
            webView.evaluateJavascript("if(window.__onAndroidToast) window.__onAndroidToast($q);", null)
        }
    }
}
