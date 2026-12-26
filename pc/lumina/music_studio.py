"""Runtime state for music mixing, lighting capture and strip routing."""

import collections
import datetime
import math
import re
import threading

from .effects import hex_to_rgb


CHANNELS = {
    "sub": "#ff253e", "kick": "#ff6d38", "snare": "#b17cff", "vocal": "#624bff",
    "closed_hat": "#00bdff", "open_hat": "#58fff0", "ride": "#72a6ff", "crash": "#ffffff",
}
ROLES = {
    "bass": ("sub", "kick"),
    "drums": ("kick", "snare", "closed_hat", "open_hat", "ride", "crash"),
}
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
MAX_PRESETS = 24


def bounded(value, default, low, high):
    try:
        value = float(value)
    except (ValueError, TypeError):
        return default
    return max(low, min(high, value)) if math.isfinite(value) else default


def normalize_channels(channels):
    channels = channels if isinstance(channels, dict) else {}
    result = {}
    for key, default in CHANNELS.items():
        channel = channels.get(key) if isinstance(channels.get(key), dict) else {}
        color = channel.get("color")
        result[key] = {
            "color": color if isinstance(color, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", color) else default,
            "gain": bounded(channel.get("gain"), 0.6 if key == "vocal" else 1, 0, 2),
            "release_ms": int(bounded(channel.get("release_ms"), 90, 15, 1200)),
        }
    return result


def studio_config(raw):
    raw = raw if isinstance(raw, dict) else {}
    night = raw.get("night") if isinstance(raw.get("night"), dict) else {}
    strips = raw.get("strips") if isinstance(raw.get("strips"), list) else []
    result = {
        "mixer": raw.get("mixer") is True,
        "screen_mix": bounded(raw.get("screen_mix"), 0, 0, 1),
        "channels": normalize_channels(raw.get("channels")),
        "night": {
            "enabled": night.get("enabled") is True,
            "start": int(bounded(night.get("start"), 22 * 60, 0, 1439)),
            "end": int(bounded(night.get("end"), 7 * 60, 0, 1439)),
            "brightness": bounded(night.get("brightness"), 0.25, 0.01, 1),
            "fade_ms": int(bounded(night.get("fade_ms"), 450, 150, 2000)),
        },
        "strips": [],
    }
    seen = set()
    for strip in strips[:3]:
        if not isinstance(strip, dict):
            continue
        address = str(strip.get("address", "")).upper()
        if not MAC.fullmatch(address) or address in seen:
            continue
        seen.add(address)
        role = strip.get("role")
        result["strips"].append({
            "address": address, "name": str(strip.get("name", ""))[:80],
            "role": role if role in ("mirror", "screen", "bass", "drums") else "mirror",
            "delay_ms": int(bounded(strip.get("delay_ms"), 0, 0, 500)),
        })
    return result


class MusicStudio:
    def __init__(self, config=None):
        self.lock = threading.RLock()
        presets = config.get("presets") if isinstance(config, dict) else None
        self.config = {"presets": {}}
        if isinstance(presets, dict):
            for name, channels in presets.items():
                if 1 <= len(name.strip()) <= 40 and isinstance(channels, dict):
                    self.config["presets"][name.strip()] = normalize_channels(channels)
                    if len(self.config["presets"]) == MAX_PRESETS:
                        break
        self.configure(config)
        self.recording = None
        self.history = collections.deque(maxlen=540)
        self.reset(clear_history=True)

    def configure(self, config):
        with self.lock:
            self.config = {**studio_config(config), "presets": self.config["presets"]}
            self.colors = {key: hex_to_rgb(value["color"]) for key, value in self.config["channels"].items()}
            return self.config

    def edit_preset(self, name, channels):
        name = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(name) <= 40:
            return {"error": "Введите название до 40 символов"}
        with self.lock:
            presets = self.config["presets"].copy()
            if channels is None:
                presets.pop(name, None)
            else:
                if not isinstance(channels, dict):
                    return {"error": "Некорректные настройки пресета"}
                if name in presets:
                    return {"error": "Пресет с таким названием уже есть"}
                if len(presets) >= MAX_PRESETS:
                    return {"error": "Можно сохранить до 24 пресетов"}
                presets[name] = normalize_channels(channels)
            self.config = {**self.config, "presets": presets}
            return {"presets": presets}

    def reset(self, *, clear_history=False):
        with self.lock:
            self.levels = dict.fromkeys(CHANNELS, 0.0)
            if clear_history:
                self.history.clear()
            self.last_frame = 0.0
            self.screen = None
            self.night_colors = {}
            self.delay = {}
            if self.recording is not None:
                self.recording["active"] = False

    def set_screen(self, rgb):
        with self.lock:
            self.screen = tuple(component * 255 for component in rgb) if rgb is not None else None

    def blend(self, levels, keys):
        weights = [(key, levels[key] * self.config["channels"][key]["gain"]) for key in keys]
        total = max(1.0, sum(weight for _, weight in weights))
        return tuple(sum(self.colors[key][i] * w for key, w in weights) / total for i in range(3))

    def render(self, rgb, telemetry, now, solo=False):
        with self.lock:
            dt = min(0.25, max(0.0, now - self.last_frame)) if self.last_frame else 0.02
            self.last_frame = now
            raw = [float(telemetry.get("studio_" + key, telemetry.get(key, 0))) for key in CHANNELS]
            for key, value in zip(CHANNELS, raw):
                retain = math.exp(-1000 * dt / self.config["channels"][key]["release_ms"])
                self.levels[key] = max(value, self.levels[key] * retain)
            if self.config["mixer"] and not solo:
                rgb = self.blend(self.levels, CHANNELS)
            if self.screen is not None and not solo:
                mix = self.config["screen_mix"]
                accent = max(max(rgb) / 255, self.levels["kick"] * 0.7, self.levels["snare"] * 0.55)
                rgb = tuple(audio * (1 - mix) + screen * mix * (0.25 + 0.75 * accent)
                            for audio, screen in zip(rgb, self.screen))
            return rgb, raw

    def limit(self, rgb, now, output="primary", minute=None):
        with self.lock:
            cfg = self.config["night"]
            if not cfg["enabled"]:
                self.night_colors.pop(output, None)
                return rgb
            if minute is None:
                local = datetime.datetime.now()
                minute = local.hour * 60 + local.minute
            if (minute - cfg["start"]) % 1440 >= ((cfg["end"] - cfg["start"]) % 1440 or 1440):
                self.night_colors.pop(output, None)
                return rgb
            cap = cfg["brightness"] * 255
            target = tuple(c * min(1.0, cap / max(1, max(rgb))) for c in rgb)
            prev, last = self.night_colors.get(output, ((0, 0, 0), now - 0.02))
            gain = 1 - math.exp(-max(0.0, now - last) * 1000 / cfg["fade_ms"])
            result = tuple(min(cap, a + (b - a) * gain) for a, b in zip(prev, target))
            self.night_colors[output] = result, now
            return result

    def routed_color(self, address, role, delay_ms, rgb, now, mode):
        with self.lock:
            color = rgb
            if mode == "solid":
                self.delay.pop(address, None)
                return color
            if role in ROLES and mode == "audio":
                color = self.blend(self.levels, ROLES[role])
            elif role == "screen" and self.screen is not None:
                color = self.screen
            queue = self.delay.setdefault(address, collections.deque(maxlen=128))
            queue.append((now, color))
            due = now - delay_ms / 1000
            if queue[0][0] > due:
                return None
            while len(queue) > 1 and queue[1][0] <= due:
                queue.popleft()
            return self.limit(queue[0][1], now, address)

    def sample(self, rgb, levels, now):
        with self.lock:
            ms = round(now * 1000)
            frame = [ms, *[round(c) for c in rgb], *[round(v, 3) for v in levels]]
            self.history.append(frame)
            while self.history and self.history[0][0] < ms - 10000:
                self.history.popleft()
            if self.recording and self.recording["active"]:
                frames = self.recording["frames"]
                if frames and ms - frames[0][0] >= 60000:
                    self.recording["active"] = False
                else:
                    frames.append(frame)

    def capture(self, action):
        with self.lock:
            if action == "start":
                if self.recording and self.recording["active"]:
                    return {"active": True}
                self.recording = {"active": True, "frames": []}
                return {"active": True}
            if action == "stop" and self.recording:
                self.recording["active"] = False
                return {"frames": self._relative_frames(self.recording["frames"])}
            if action == "recent":
                return {"frames": self._relative_frames(self.history)}
            return {"active": bool(self.recording and self.recording["active"])}

    @staticmethod
    def _relative_frames(frames):
        if not frames:
            return []
        start = frames[0][0]
        return [[frame[0] - start, *frame[1:]] for frame in frames]
