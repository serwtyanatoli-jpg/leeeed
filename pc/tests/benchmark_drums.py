"""Evaluate the live DSP on local IDMT-SMT-Drums-v2 mixes and SVL annotations.

Usage: python pc/tests/benchmark_drums.py path/to/directory
Place each NAME#MIX.wav next to NAME#KD.svl, NAME#SD.svl and NAME#HH.svl.
For MDB Drums, use --mdb with MusicDelta_*_MIX.wav and *_class.txt.
Use --cymbals for MDB *_subclass.txt, or --annotated with e.g. 'mix-*.wav'
and a same-stem JSON file mapping each channel to its onset times in seconds.
For isolated IDMT stems (#KD.wav, #SD.wav, #HH.wav), --quiet-db 12 lowers
snare and hat by 12 dB while leaving the kick at its original relative level.
The recordings are not part of this repository.
"""
import argparse
import json
import sys
import time
import wave
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lumina.audio_sync import AudioDspProcessor

CHANNELS = {"kick": "KD", "snare": "SD", "hat": "HH"}
SUBCLASSES = {
    "kick": ("KD",), "snare": ("SD", "SDG", "SDB", "SDF", "SDD", "SDNS"),
    "hat": ("CHH", "OHH", "PHH"), "ride": ("RDC", "RDB"), "crash": ("CRC",),
}
HOP = 512


def read_pcm(path):
    with wave.open(str(path)) as audio:
        if audio.getsampwidth() != 2:
            raise ValueError(f"{path} requires 16-bit PCM")
        rate = audio.getframerate()
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
        mono = samples.astype(np.float32).reshape(-1, audio.getnchannels()).mean(1) / 32768
    return mono, rate


def quiet_mix(path, db):
    name = path.name.removesuffix("#KD.wav")
    kick, rate = read_pcm(path)
    snare, sr = read_pcm(path.with_name(name + "#SD.wav"))
    hat, hr = read_pcm(path.with_name(name + "#HH.wav"))
    if not (rate == sr == hr and len(kick) == len(snare) == len(hat)):
        raise ValueError(f"{name} requires aligned stems")
    # Identical headroom for every attenuation, including the 0 dB control.
    scale = 0.9 / max(1.0, np.max(np.abs(kick) + np.abs(snare) + np.abs(hat)))
    mix = (kick + (snare + hat) * 10 ** (-db / 20)) * scale
    return np.rint(mix * 32767).astype(np.float32) / 32768, rate


def annotations(path, rate, code):
    if isinstance(code, tuple):
        label = path.with_name(path.name.removesuffix("_MIX.wav") + "_subclass.txt")
        rows = (line.split() for line in label.read_text().splitlines() if line.strip())
        return [float(t) for t, instrument in rows if instrument in code]
    if path.name.endswith("_MIX.wav"):
        label = path.with_name(path.name.removesuffix("_MIX.wav") + "_class.txt")
        rows = (line.split() for line in label.read_text().splitlines() if line.strip())
        return [float(t) for t, instrument in rows if instrument == code]
    name = path.name.rsplit("#", 1)[0]
    model = ElementTree.parse(path.with_name(f"{name}#{code}.svl"))
    return [int(p.attrib["frame"]) / rate for p in model.iter("point")]


def analyze(path, gains, quiet_db=None, channels=CHANNELS):
    mono, rate = read_pcm(path) if quiet_db is None else quiet_mix(path, quiet_db)
    dsp = AudioDspProcessor(sample_rate=rate)
    hits = {key: [] for key in channels}
    previous = dict.fromkeys(channels, 0)
    start = time.process_time()
    for i in range(0, len(mono) - HOP + 1, HOP):
        dsp.push_mono_samples(mono[i:i + HOP])
        _, tick = dsp.step(True, 1 + i / rate, **gains)
        for key in channels:
            if previous[key] < 0.62 <= tick[key]:
                hits[key].append((i + HOP) / rate)
        previous = tick
    return hits, rate, len(mono) // HOP, time.process_time() - start


def evaluate(paths, quiet_db=None, *, cymbals=False, annotated=False, **gains):
    channels = SUBCLASSES if cymbals or annotated else CHANNELS
    counts = {key: [0, 0] for key in channels}
    offsets = {key: [] for key in channels}
    frames = seconds = 0
    for path in paths:
        hits, rate, steps, duration = analyze(path, gains, quiet_db, channels)
        frames += steps
        seconds += duration
        labels = json.loads(path.with_suffix(".json").read_text()) if annotated else None
        for key, code in channels.items():
            truth = labels[key] if annotated else annotations(path, rate, code)
            counts[key][0] += len(truth)
            counts[key][1] += len(hits[key])
            for hit in hits[key]:
                if not truth:
                    break
                closest = min(truth, key=lambda t: abs(t - hit))
                if abs(closest - hit) <= 0.05:
                    offsets[key].append(hit - closest)
                    truth.remove(closest)
    print(f"{len(paths)} mixes, {frames} frames, {seconds * 1000 / frames:.3f} CPU ms/frame")
    for key, (actual, predicted) in counts.items():
        correct = len(offsets[key])
        delay = np.mean(offsets[key]) * 1000 if correct else float("nan")
        f1 = 2 * correct / max(1, actual + predicted)
        print(f"{key:5} TP={correct} FP={predicted-correct} FN={actual-correct} "
              f"F1={f1:.3f} mean offset={delay:.1f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--mdb", action="store_true", help="Use MDB Drums full mixes")
    source.add_argument("--quiet-db", type=int, choices=range(61), metavar="DB",
                        help="Attenuate IDMT snare and hat stems by 0 to 60 dB")
    source.add_argument("--cymbals", action="store_true", help="Use MDB Drums subclass labels")
    source.add_argument("--annotated", metavar="GLOB", help="WAV glob with adjacent JSON annotations")
    for channel in SUBCLASSES:
        parser.add_argument(f"--{channel}", type=int, default=100, help="Sensitivity in percent (0 to 200)")
    parser.add_argument("--adaptive", action="store_true", help="Adapt percussion sensitivity to the recent spectral balance")
    parser.add_argument("--quiet-attacks", action="store_true", help="Enable extra detection for quiet, isolated attacks")
    args = parser.parse_args()
    gains = {key + "_gain": getattr(args, key) / 100 for key in SUBCLASSES}
    if not all(0 <= gain <= 2 for gain in gains.values()):
        parser.error("Sensitivity must be between 0 and 200 percent")
    gains.update(adaptive_percussion=args.adaptive, quiet_percussion=args.quiet_attacks)
    if args.mdb or args.cymbals:
        pattern = "*_MIX.wav"
    else:
        pattern = args.annotated or ("*#KD.wav" if args.quiet_db is not None else "*#MIX.wav")
    files = sorted(args.directory.glob(pattern))
    if not files:
        parser.error(f"No {pattern} files in this directory")
    evaluate(files, args.quiet_db, cymbals=args.cymbals, annotated=bool(args.annotated), **gains)
