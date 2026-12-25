"""Inference for an optional local cymbal classifier."""

import numpy as np

from .cymbal_detail import CYMBALS
from .cymbal_weights import B1, B2, CENTER, SCALE, W1, W2

_CENTER, _SCALE = np.array(CENTER), np.array(SCALE)
_W1, _B1, _W2, _B2 = (np.array(value) for value in (W1, B1, W2, B2))


def classify(features):
    centered = (np.clip(features, 0, 3) - _CENTER) / _SCALE
    hidden = np.tanh(centered @ _W1 + _B1)
    logits = hidden @ _W2 + _B2
    choice = int(logits.argmax())
    confidence = 1 / np.exp(logits - logits[choice]).sum()
    return CYMBALS[choice] if confidence >= 0.62 else None
