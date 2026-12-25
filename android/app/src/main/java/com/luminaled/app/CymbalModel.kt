package com.luminaled.app

import kotlin.math.*

internal object CymbalModel {
    private val labels = arrayOf("closed_hat", "open_hat", "ride", "crash")

    fun classify(input: DoubleArray): String? {
        val weights = CymbalWeights
        val normalized = DoubleArray(input.size) { i ->
            (input[i].coerceIn(0.0, 3.0) - weights.center[i]) / weights.scale[i]
        }
        val hidden = DoubleArray(weights.b1.size) { j ->
            tanh(weights.b1[j] + normalized.indices.sumOf { i -> normalized[i] * weights.w1[i][j] })
        }
        val logits = DoubleArray(labels.size) { j ->
            weights.b2[j] + hidden.indices.sumOf { i -> hidden[i] * weights.w2[i][j] }
        }
        val best = logits.indices.maxBy { logits[it] }
        val confidence = 1 / logits.sumOf { exp(it - logits[best]) }
        return labels[best].takeIf { confidence >= 0.62 }
    }
}
