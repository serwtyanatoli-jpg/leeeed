"""Recreate the annotated cymbal benchmark without bundling recordings.

Usage: python pc/tests/make_drum_mixes.py path/to/samples path/to/output
Provide one WAV per kit and voice, named KIT_*VOICE.wav (e.g. db_dbs12ride.wav)
and the cowbell 808_CB.WAV. Use the Dirt-Samples kits in CYMBALS_BENCHMARK.md.
"""
import argparse
import json
from pathlib import Path
import wave

import numpy as np


RATE = 44100
KITS = [
    ("phonk", "hh", 140), ("phonk", "hardcore", 155),
    ("trap", "hh27", 142), ("trap", "ab", 130),
    ("dnb", "jungle", 174), ("dnb", "db", 168),
    ("edm", "electro1", 126), ("edm", "tech", 132),
]
VARIATIONS = [
    ("phonk", "tech", 149), ("trap", "db", 135),
    ("dnb", "hh", 176), ("edm", "jungle", 128),
]
KICKS = {
    "phonk": ([0, 4, 8, 11, 12], [0, 3, 6, 8, 12]),
    "trap": ([0, 6, 9, 14], [0, 7, 10, 13]),
    "dnb": ([0, 10], [0, 9, 14]),
    "edm": ([0, 4, 8, 12], [0, 4, 8, 12]),
}


def read_sample(path):
    with wave.open(str(path)) as stream:
        width = stream.getsampwidth()
        rate = stream.getframerate()
        raw = stream.readframes(stream.getnframes())
        if width == 3:
            data = np.frombuffer(raw, np.uint8).reshape(-1, 3)
            padded = np.column_stack((np.zeros(len(data), np.uint8), data))
            x = padded.view("<i4").astype(np.float32) / 2147483648
        elif width == 1:
            x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
        else:
            x = np.frombuffer(raw, dtype=f"<i{width}").astype(np.float32) / 2**(8 * width - 1)
        x = x.reshape(-1, stream.getnchannels()).mean(1)
        if rate != RATE:
            x = np.interp(np.arange(0, len(x) - 1, rate / RATE), np.arange(len(x)), x).astype(np.float32)
        return x


def voice(folder, kit, name):
    if name == "openhh" and kit == "hh27":
        name = "closedhh"
    path, = folder.glob(f"{kit}_*{name}.wav")
    x = read_sample(path)
    x = x[np.flatnonzero(abs(x) > abs(x).max() * 0.04)[0]:]
    return x / abs(x).max()


def save(stem, mix, labels):
    with wave.open(str(stem.with_suffix(".wav")), "wb") as stream:
        stream.setparams((1, 2, RATE, len(mix), "NONE", "not compressed"))
        stream.writeframes(np.rint(mix * (29000 / max(0.95, abs(mix).max()))).astype("<i2").tobytes())
    stem.with_suffix(".json").write_text(json.dumps(labels), encoding="utf-8")


def generate(folder, output, genre, kit, bpm, rng=None):
    varied = rng is not None
    sounds = {name: voice(folder, kit, name)
              for name in ("kick1", "snare1", "closedhh", "openhh", "ride", "crash")}
    cowbell = read_sample(folder / "808_CB.WAV")
    dt = 60 / bpm / 4
    start = 0.31 if varied else 0.25
    mix = np.zeros(int((128 * dt + (1.5 if varied else 1.6)) * RATE))
    labels = {key: [] for key in ("kick", "snare", "hat", "ride", "crash")}

    def overlay(time, y, gain):
        offset = round(time * RATE)
        n = min(len(y), len(mix) - offset)
        mix[offset:offset + n] += y[:n] * gain

    def add(step, key, gain, sound=None):
        if varied:
            step += rng.uniform(-0.05, 0.05)
            gain *= rng.uniform(0.68, 1.10)
        time = start + step * dt
        labels[key].append(time)
        overlay(time, sounds[sound or key], gain)

    for i in range(128):
        bar, j = divmod(i, 16)
        if j in KICKS[genre][int(varied)]:
            add(i, "kick", 0.62 if varied else 0.6, "kick1")
        if j in ([8] if genre == "trap" else [4, 12]):
            add(i, "snare", 0.42, "snare1")
        if genre == "dnb" and j in ([2, 11] if varied else [7, 15]):
            add(i, "snare", 0.12 if varied else 0.095, "snare1")
        if varied:
            if i in (0, 28, 64, 92, 112):
                add(i, "crash", 0.35)
            elif bar in (1, 4, 5, 7) and j % 2 == 0:
                add(i, "ride", 0.25)
            elif j % 2 == 0 or (genre in ("dnb", "trap") and j in (3, 5, 13, 15)):
                add(i, "hat", 0.18 if j % 2 == 0 else 0.085, "openhh" if j == 6 else "closedhh")
        elif i % 32 == 0:
            add(i, "crash", 0.32)
        elif bar in (2, 3, 6):
            if j % 2 == 0:
                add(i, "ride", 0.28 if j % 4 else 0.18)
        elif j % 2 == 0 or (genre in ("dnb", "trap") and j in (9, 11, 13, 15)):
            add(i, "hat", 0.16 if j % 2 == 0 else 0.075, "openhh" if j == 14 else "closedhh")
        if i % 4:
            continue
        t = np.arange(int(dt * 4 * RATE)) / RATE
        if varied:
            f = rng.choice([36.7, 41.2, 46.25, 55, 61.74])
        else:
            f = [41.2, 49, 55, 43.65, 41.2, 49, 61.74, 55][(i // 4) % 8]
        bass = np.sin(2 * np.pi * f * t + 1.6 * (1 - np.exp(-42 * t)))
        time = start + i * dt
        if varied:
            overlay(time, 0.28 * np.tanh(2 * bass) * np.exp(-2 * t), 1)
            if genre == "phonk":
                overlay(time, cowbell, 0.09)
            else:
                overlay(time, 0.08 * np.sin(2 * np.pi * 9 * f * t) * np.exp(-4 * t), 1)
        else:
            overlay(time, np.tanh(2 * bass) * np.exp(-2 * t), 0.30)
            if genre == "phonk":
                overlay(time, cowbell[::1 if i % 12 else 2], 0.11)
            else:
                overlay(time, np.sin(2 * np.pi * 8 * f * t) * np.exp(-5 * t), 0.075)

    save(output / f"{'check' if varied else 'mix'}-{genre}-{kit}", mix, labels)
    if varied:
        return
    mix = np.zeros(RATE * 7)
    labels = {key: [] for key in labels}
    for i, key in enumerate(("hat", "ride", "crash") * 2):
        time = 0.2 + i
        overlay(time, sounds["closedhh" if key == "hat" else key][:35000], 0.22 if i < 3 else 0.07)
        labels[key].append(time)
    save(output / f"solo-{kit}", mix, labels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for spec in KITS:
        generate(args.samples, args.output, *spec)
    random = np.random.default_rng(15207)
    for spec in VARIATIONS:
        generate(args.samples, args.output, *spec, rng=random)
