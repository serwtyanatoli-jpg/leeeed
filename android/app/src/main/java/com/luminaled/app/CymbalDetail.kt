package com.luminaled.app

import kotlin.math.*

internal class CymbalDetail {
    private var started = -1L
    private var candidate = ""
    private var background = 0.0
    private var floor = 0.0
    private var peak = 0.0
    private var tail = 0.0
    private var initialSnap = 0.0
    private var tailSnap = 0.0
    private var airShare = 0.0
    private var initialSpread = 0.0
    private var tailSpread = 0.0
    private var ref = 0.008
    private var ringing = 0.0
    private var lastCrash = -10000L
    private var highAverage = 0.0
    private var bodyAverage = 0.0

    fun adaptiveGain(high: Double, body: Double, dt: Double): Pair<Double, Double> {
        if (high + body > 0.005) {
            val retain = exp(-dt / 2.5)
            highAverage = high + (highAverage - high) * retain
            bodyAverage = body + (bodyAverage - body) * retain
        }
        val total = highAverage + bodyAverage
        return if (total < 0.05) 1.0 to 1.0 else
            (1.18 - 0.42 * highAverage / total).coerceIn(0.90, 1.16) to
                (1.17 - 0.32 * bodyAverage / total).coerceIn(0.93, 1.12)
    }

    fun step(now: Long, dt: Double, event: String?, high: Double, snap: Double, air: Double,
             spread: Double, reference: Double, crashGain: Double, neural: Boolean, continuous: Boolean): String? {
        var result: String? = null
        if (started >= 0) {
            val age = now - started
            if (!continuous && event == null && age in 25L..110L) {
                tail = high
                tailSnap = snap
                tailSpread = spread
                if (high > max(floor * 1.10, 0.18 * peak)) ringing = 0.035
            }
            if (age >= 48 || event != null) {
                val excess = max(0.0, tail - floor * 0.85)
                val tailRatio = min(3.0, excess / max(0.0001, peak - floor * 0.85))
                val features = doubleArrayOf(peak / ref, initialSnap / ref, airShare, initialSpread,
                    min(1.0, floor / max(peak, 0.0001)), tailRatio, tailSnap / max(0.0001, initialSnap),
                    tailSpread, ringing / 0.05)
                result = if (candidate == "hat") {
                    if (tailRatio >= 0.25 && ringing >= 0.028) "open_hat" else "closed_hat"
                } else candidate
                if ((result == "open_hat" || result == "ride") && ringing >= 0.038 &&
                    tailRatio > 0.46 && peak > 0.15 * ref && tailSnap > 0.64 * initialSnap &&
                    initialSpread > 0.68 && tailSpread > 0.69) result = "crash"
                if (neural && continuous) result = CymbalModel.classify(features) ?: result
                if (result == "crash" && (crashGain <= 0 || now - lastCrash < 130)) {
                    result = when (candidate) { "hat" -> "closed_hat"; "ride" -> "ride"; else -> null }
                }
                if (result == "crash") lastCrash = now
                started = -1L
            } else {
                peak = max(peak, high)
                tail = high
                tailSnap = snap
                tailSpread = spread
                if (high > max(floor * 1.10, 0.18 * peak)) ringing += dt
            }
        }
        if (event != null) {
            started = now
            candidate = event
            floor = background
            peak = high; tail = high
            initialSnap = snap; tailSnap = snap
            initialSpread = spread; tailSpread = spread
            airShare = min(1.0, air / max(high, 0.0001))
            ref = max(0.008, reference)
            ringing = 0.0
        }
        background += (high - background) * (1 - exp(-dt / 0.10))
        return result
    }
}
