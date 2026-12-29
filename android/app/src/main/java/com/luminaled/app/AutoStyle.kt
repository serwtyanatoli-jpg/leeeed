package com.luminaled.app

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

/** Keep the same three-second windows and hysteresis as PC AutoStyle. */
class AutoStyle {
    @Volatile var style = "energy_glow"
        private set
    @Volatile var bpm = 0
        private set
    private var start = -1L
    private var last = -1L
    private val intervals = ArrayDeque<Long>()
    private var pending: String? = null
    private var n = 0
    private var kicks = 0
    private var snares = 0
    private var bass = 0.0
    private var sub = 0.0
    private var mid = 0.0
    private var high = 0.0
    private var drop = 0.0

    val smoothing get() = when {
        style == "energy_glow" -> .78
        bpm >= 120 || style == "drop_rush" || style == "kick_snare" -> .25
        else -> .46
    }

    fun step(now: Long, b: Double, s: Double, m: Double, h: Double,
             kick: Boolean, snare: Boolean, heat: Double) {
        if (start < 0) start = now
        if (last >= 0 && now - last > 1250) {
            last = -1
            intervals.clear()
            bpm = 0
        }
        if (kick) {
            kicks++
            if (last >= 0 && now - last in 300L..1000L) {
                if (intervals.size == 8) intervals.removeFirst()
                intervals.addLast(now - last)
                if (intervals.size >= 4) {
                    val sorted = intervals.sorted()
                    val median = (sorted[sorted.size / 2] + sorted[(sorted.size - 1) / 2]) / 2.0
                    val stable = sorted.count { abs(it - median) < median * .1 }
                    bpm = if (stable * 4 >= sorted.size * 3) (60000 / median).roundToInt() else 0
                }
            }
            last = now
        }
        n++
        bass += b
        sub += s
        mid += m
        high += h
        if (snare) snares++
        drop = max(drop, heat)
        if (now - start < 3000) return
        val pick = when {
            maxOf(bass, mid, high) < .09 * n -> "energy_glow"
            kicks >= 3 && drop > .6 -> "drop_rush"
            sub > maxOf(.2 * n, mid * 1.25, high * 1.25) -> "sub_808"
            kicks >= 4 && snares >= 3 -> "kick_snare"
            kicks >= 4 -> if (bpm >= 120) "kick_invert" else "bass_punch"
            mid > max(bass, high) * 1.3 -> "vocal_spark"
            kicks >= 2 || snares >= 2 -> "freq_flow"
            else -> "energy_glow"
        }
        if (pending == null || pending == pick) style = pick
        pending = pick
        start = now
        n = 0
        kicks = 0
        snares = 0
        bass = 0.0
        sub = 0.0
        mid = 0.0
        high = 0.0
        drop = 0.0
    }
}
