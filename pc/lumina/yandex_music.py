"""Only the native Yandex Music session. No account, network or audio recording."""
import asyncio
import base64
import colorsys
import hashlib
import io
import statistics
import threading
from collections import Counter, deque

from PIL import Image


def cover_colors(image):
    bins = Counter()
    for count, (r, g, b) in image.resize((40, 40)).getcolors(1600):
        hue, saturation, value = colorsys.rgb_to_hsv(r, g, b)
        if value >= 35 and saturation >= .2:
            bins[round(hue * 24) % 24] += count * saturation * value
    hues = []
    for h, _ in bins.most_common():
        if all(min(abs(h - prev), 24 - abs(h - prev)) >= 3 for prev in hues):
            hues.append(h)
            if len(hues) == 3:
                break
    if not hues:
        return ["#65708b", "#bac6d8", "#f0f3ff"]
    if len(hues) == 1:
        hues.append((hues[0] + 2) % 24)
    if len(hues) == 2:
        hues.append(hues[0])
    return ["#%02x%02x%02x" % tuple(round(x) for x in colorsys.hsv_to_rgb(h / 24, s, v))
            for h, s, v in zip(hues, (.92, .76, .48), (210, 235, 255))]


async def artwork(ref):
    from winrt.windows.storage.streams import DataReader
    with await ref.open_read_async() as stream:
        if not 0 < stream.size <= 8_000_000:
            return {}
        with DataReader(stream) as reader:
            buf = bytearray(await reader.load_async(stream.size))
            reader.read_bytes(buf)
    with Image.open(io.BytesIO(buf)) as image:
        if image.width * image.height > 16_000_000:
            return {}
        image.thumbnail((180, 180))
        image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, "JPEG", quality=85)
        return {"art": base64.b64encode(out.getvalue()).decode(), "colors": cover_colors(image)}


def is_yandex(source):
    return source.lower().split("\\")[-1] in {
        "ru.yandex.desktop.music", "яндекс музыка.exe", "yandexmusic.exe", "yandex music.exe"
    }


async def read_track(manager, previous):
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status
    matches = [s for s in manager.get_sessions() if is_yandex(s.source_app_user_model_id)]
    if not matches:
        return {}
    def playing(session):
        return session.get_playback_info().playback_status == Status.PLAYING
    session = max(matches, key=playing)
    p = await session.try_get_media_properties_async()
    if not p or not p.title.strip():
        return {}
    title, artist = p.title.strip()[:256], p.artist.strip()[:256]
    key = hashlib.sha256(f"{artist}\0{title}".encode()).hexdigest()
    result = dict(key=key, title=title, artist=artist, playing=playing(session))
    if previous.get("key") == key and previous.get("art"):
        result.update(art=previous["art"], colors=previous["colors"])
    elif p.thumbnail:
        try:
            result.update(await artwork(p.thumbnail))
        except Exception:
            pass  # Some players publish the thumbnail after the title.
    return result


class AutoStyle:
    """Compare sustained levels over several beats, keeping short accents in the DSP."""
    def __init__(self):
        self.style = "energy_glow"
        self.bpm = 0
        self.last = self.start = None
        self.intervals = deque(maxlen=8)
        self.pending = None
        self.reset_window()

    def reset_window(self):
        self.n = self.kicks = self.snares = 0
        self.bass = self.sub = self.mid = self.high = self.drop = 0

    def step(self, now, bass, sub, mid, high, kick, snare, drop):
        if self.start is None:
            self.start = now
        if self.last is not None and now - self.last > 1.25:
            self.last = None
            self.intervals.clear()
            self.bpm = 0
        if kick:
            self.kicks += 1
            if self.last is not None and .30 <= now - self.last <= 1:
                self.intervals.append(now - self.last)
                if len(self.intervals) >= 4:
                    median = statistics.median(self.intervals)
                    stable = sum(abs(i - median) < median * .1 for i in self.intervals)
                    self.bpm = round(60 / median) if stable * 4 >= len(self.intervals) * 3 else 0
            self.last = now
        self.n += 1
        self.bass += bass
        self.sub += sub
        self.mid += mid
        self.high += high
        self.snares += int(snare)
        self.drop = max(self.drop, drop)
        if now - self.start < 3:
            return
        if max(self.bass, self.mid, self.high) < .09 * self.n:
            pick = "energy_glow"
        elif self.kicks >= 3 and self.drop > .6:
            pick = "drop_rush"
        elif self.sub > max(.2 * self.n, self.mid * 1.25, self.high * 1.25):
            pick = "sub_808"
        elif self.kicks >= 4 and self.snares >= 3:
            pick = "kick_snare"
        elif self.kicks >= 4:
            pick = "kick_invert" if self.bpm >= 120 else "bass_punch"
        elif self.mid > max(self.bass, self.high) * 1.3:
            pick = "vocal_spark"
        else:
            pick = "freq_flow" if self.kicks >= 2 or self.snares >= 2 else "energy_glow"
        if self.pending is None or self.pending == pick:
            self.style = pick
        self.pending = pick
        self.start = now
        self.reset_window()

    @property
    def smoothing(self):
        if self.style == "energy_glow":
            return .78
        return .25 if self.bpm >= 120 or self.style in ("drop_rush", "kick_snare") else .46


class YandexMusic:
    def __init__(self):
        self.mode = "off"
        self.pins = {}
        self.track = {}
        self.running = False
        self.closed = threading.Event()
        self.thread = None
        self.analysis = AutoStyle()
        self._active_key = None

    def configure(self, mode, running):
        self.mode, self.running = mode, running
        if mode == "off" or not running:
            self.track = {}
            self._active_key = None
        elif self.thread is None:
            self.thread = threading.Thread(target=self._worker, name="YandexMusic", daemon=True)
            self.thread.start()

    def _worker(self):
        async def watch():
            manager = None
            while not self.closed.is_set():
                if self.mode != "off" and self.running:
                    try:
                        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
                        if manager is None:
                            manager = await asyncio.wait_for(GlobalSystemMediaTransportControlsSessionManager.request_async(), 4)
                        track = await asyncio.wait_for(read_track(manager, self.track), 4)
                    except Exception:
                        manager = None
                        track = {"error": "session"}
                    if self.mode != "off" and self.running:
                        self.track = track
                else:
                    manager = None
                await asyncio.sleep(.9)
        asyncio.run(watch())

    def active(self):
        track = self.track
        key = track.get("key") if track.get("playing") and self.mode != "off" else None
        if key != self._active_key:
            self._active_key = key
            self.analysis = AutoStyle()
        return track if key else None

    def status(self, known):
        data = self.track.copy()
        key = data.get("key")
        if known == key:
            data.pop("art", None)
        data.update(mode=self.mode, pin=self.pins.get(key, ""))
        if key and key == self._active_key:
            data.update(style=self.analysis.style, bpm=self.analysis.bpm)
        return data
