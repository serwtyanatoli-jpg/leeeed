"""Short causal tail analysis for cymbals and adaptive percussion."""

import math


CYMBALS = ("closed_hat", "open_hat", "ride", "crash")


class CymbalDetail:
    def __init__(self):
        self.started = None
        self.last_event = None
        self.last_features = None
        self.last_onset = None
        self.background = 0.0
        self.last_crash = -10.0
        self.hf_average = 0.0
        self.body_average = 0.0

    def adaptive_gain(self, high, body, dt):
        if high + body > 0.005:
            retain = math.exp(-dt / 2.5)
            self.hf_average = high + (self.hf_average - high) * retain
            self.body_average = body + (self.body_average - body) * retain
        total = self.hf_average + self.body_average
        if total < 0.05:
            return 1.0, 1.0
        return (max(0.90, min(1.16, 1.18 - 0.42 * self.hf_average / total)),
                max(0.93, min(1.12, 1.17 - 0.32 * self.body_average / total)))

    def step(self, now, dt, event, high, snap, air, spread, reference, crash_gain, neural=False):
        self.last_event = self.last_features = None
        if self.started is not None:
            age = now - self.started
            if age >= 0.048 or event is not None:
                # The initial peak and residual energy carry different
                # information from a second attack over a cymbal tail.
                excess = max(0.0, self.tail - self.floor * 0.85)
                tail_ratio = min(3.0, excess / max(0.0001, self.peak - self.floor * 0.85))
                features = [
                    self.peak / self.ref, self.initial_snap / self.ref, self.air_share,
                    self.initial_spread, min(1.0, self.floor / max(self.peak, 0.0001)), tail_ratio,
                    self.tail_snap / max(0.0001, self.initial_snap), self.tail_spread, self.ringing / 0.05,
                ]
                label = self.candidate
                if label == "hat":
                    label = "open_hat" if tail_ratio >= 0.25 and self.ringing >= 0.028 else "closed_hat"
                if (label in ("open_hat", "ride") and self.ringing >= 0.038
                        and tail_ratio > 0.46 and self.peak > 0.15 * self.ref
                        and self.tail_snap > 0.64 * self.initial_snap
                        and self.initial_spread > 0.68 and self.tail_spread > 0.69):
                    label = "crash"
                if neural:
                    from .cymbal_model import classify
                    label = classify(features) or label
                if label == "crash" and (crash_gain <= 0 or now - self.last_crash < 0.13):
                    label = "closed_hat" if self.candidate == "hat" else self.candidate if self.candidate == "ride" else None
                if label == "crash":
                    self.last_crash = now
                self.last_event, self.last_features = label, features
                self.last_onset = self.started
                self.started = None
            else:
                self.peak = max(self.peak, high)
                self.tail, self.tail_snap, self.tail_spread = high, snap, spread
                if high > max(self.floor * 1.10, 0.18 * self.peak):
                    self.ringing += dt
        if event is not None:
            self.started, self.candidate = now, event
            self.floor = self.background
            self.peak = self.tail = high
            self.initial_snap = self.tail_snap = snap
            self.initial_spread = self.tail_spread = spread
            self.air_share = min(1.0, air / max(high, 0.0001))
            self.ref = max(0.008, reference)
            self.ringing = 0.0
        alpha = 1 - math.exp(-dt / 0.10)
        self.background += (high - self.background) * alpha
        return self.last_event
