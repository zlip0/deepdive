"""The microphone (or a sound file) -> Scribe -> words, once they are final -> WordEvents.

    MicInput | WavInput    16 kHz mono, 80 ms blocks
    Listener               a level detector finds speech and its end; the recogniser only runs in between
    Committer              turns the changing hypothesis into words that are emitted once
    VoiceSource            the source of words for the session

A word is emitted when it is complete (a later word has started, or the speaker paused) and either sure or unchanged for a
while. At the end of speech (eos_ms of silence) the rest follows, then the whole utterance as it was finally read when that
differs (REVISE), then one `end`. Sooner, after PAUSE_MS of silence, a `pause` tells the words so far: they may be all.
"""
from __future__ import annotations

import math
import queue
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Protocol

import numpy as np

from .speech import BROKEN, END, PAUSE, REVISE, WORD, WordEvent

SR = 16000
STEP = 1280                     # 80 ms
STEP_S = STEP / SR
INSTALL = "pip install -r requirements.txt"


class VoiceUnavailable(RuntimeError):
    """A voice prerequisite is missing (package, microphone); the message says how to fix it."""


# ------------------------------------------------------------------------------------------ text

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen twenty").split()
_KEEP_JOINED = {"wi-fi": "wifi", "e-mail": "email", "x-ray": "xray"}
_TLD = r"(com|org|net|io|ai|dev|app|co|edu|gov|me|tv|uk)"


def normalize(text: str) -> list[str]:
    """Recognizer text -> plain words:
    lowercase, no punctuation, apostrophes dropped ("don't" -> "dont"), "Wi-Fi" -> "wifi", other hyphens
    split ("flip-flop" -> "flip flop"), "github.com" -> "github dot com", "50%" -> "50 percent",
    "&" -> "and", "3,000" -> "3000", whole numbers 0..20 as words ("at 8" -> "at eight"), larger numbers as
    digits ("port 3000"), "8:30" -> "eight 30"."""
    s = text.lower().replace("’", "'").replace("‘", "'")
    for k, v in _KEEP_JOINED.items():
        s = s.replace(k, v)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)                     # 3,000 -> 3000
    s = re.sub(r"([a-z0-9])\.(?=" + _TLD + r"\b)", r"\1 dot ", s)  # github.com -> github dot com
    s = s.replace("%", " percent ").replace("&", " and ").replace("+", " plus ")
    s = s.replace("'", "")
    s = re.sub(r"(?<=\d)\.(?=\d)", " point ", s)                  # 2.5 -> 2 point 5
    s = re.sub(r"[^a-z0-9]+", " ", s)
    out = []
    for w in s.split():
        if w.isdigit() and len(w) <= 2 and int(w) <= 20:
            w = _ONES[int(w)]
        out.append(w)
    return out


def normalize_words(words: Iterable[tuple[str, float]]) -> list[tuple[str, float]]:
    """[(raw word, confidence)] -> [(normalized word, confidence)]; a raw word may give 0..n words, each
    keeping the raw word's confidence."""
    out = []
    for w, c in words:
        out.extend((n, float(c)) for n in normalize(w))
    return out


# ------------------------------------------------------------------------------------------ audio

def to_mono_16k(x, sr: int) -> np.ndarray:
    """One channel at 16 kHz. What 16 kHz can't hold is filtered out first: it would come back as noise at other pitches."""
    x = np.asarray(x, dtype=np.float32)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if sr == SR or not len(x):
        return x
    if sr > SR:
        half = int(16 * sr / SR)                                  # a windowed sinc, 32 periods of 16 kHz long
        t = np.arange(-half, half + 1) * 0.92 * SR / sr
        h = np.sinc(t) * np.hamming(len(t))
        x = np.convolve(np.pad(x, half, mode="edge"), h / h.sum(), mode="valid")
    n = int(round(len(x) * SR / sr))
    return np.interp(np.arange(n) * sr / SR, np.arange(len(x)), x).astype(np.float32)


def read_audio(path: str) -> np.ndarray:
    """A WAV file as 16 kHz mono float32."""
    import wave
    try:
        with wave.open(path, "rb") as w:
            sr, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, EOFError) as e:
        raise VoiceUnavailable(f"{path} is not a WAV file that can be read ({e})") from None
    if width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise VoiceUnavailable(f"{path}: {8 * width}-bit WAV can't be read; 16-bit can")
    return to_mono_16k(x.reshape(-1, ch), sr)


class AudioInput(Protocol):
    def chunks(self) -> Iterator[np.ndarray]: ...       # 16 kHz mono float32 blocks (any size)
    def close(self) -> None: ...


class WavInput:
    """A sound file through the same path as the microphone. realtime=True paces the blocks at the speed
    they were recorded (what a microphone does); False runs as fast as the recognizer can go. tail_s of
    silence is appended so end of speech can be detected after the last word."""

    def __init__(self, path: str, realtime: bool = False, block: int = STEP, tail_s: float = 1.0,
                 sleep=time.sleep, clock=time.monotonic, audio: np.ndarray | None = None):
        self.path, self.realtime, self.block, self.tail_s = path, realtime, block, tail_s
        self.sleep, self.clock, self._audio = sleep, clock, audio
        self.closed = False

    def chunks(self) -> Iterator[np.ndarray]:
        x = self._audio if self._audio is not None else read_audio(self.path)
        x = np.concatenate([x.astype(np.float32), np.zeros(int(self.tail_s * SR), np.float32)])
        t0 = self.clock()
        for i, a in enumerate(range(0, len(x), self.block)):
            if self.closed:
                return
            if self.realtime:
                wait = t0 + (i + 1) * self.block / SR - self.clock()   # a block exists once it was "heard"
                if wait > 0:
                    self.sleep(wait)
            yield x[a: a + self.block]

    def close(self) -> None:
        self.closed = True


HEADSET_WORDS = ("airpods", "beats", "hands-free", "handsfree", "headset", "headphone", "earbuds", "buds", "bose",
                 "jabra", "sony w", "bluetooth")
BUILTIN_WORDS = ("macbook", "built-in", "builtin", "imac", "studio display")


def pick_input(devices, default) -> tuple[int | None, str]:
    """Which microphone to open when none was asked for: (device index, why) or (None, "") for the system's
    default. A Bluetooth headset as the default input is passed over for the computer's own microphone when
    there is one: a headset's microphone takes about half a second to switch on each time it is opened (the
    first word is lost), sounds like a phone call, and drops the headset's own playback to call quality while
    it is open (measured with AirPods Pro, 2026-12-15)."""
    try:
        devs = [dict(d) for d in devices]
        name = str(devs[default]["name"]) if default is not None and 0 <= default < len(devs) else ""
    except Exception:
        return None, ""
    if not any(w in name.lower() for w in HEADSET_WORDS):
        return None, ""
    for i, d in enumerate(devs):
        n = str(d.get("name", "")).lower()
        if d.get("max_input_channels", 0) > 0 and "microphone" in n and any(w in n for w in BUILTIN_WORDS):
            return i, (f"the default microphone is {name} (a headset: slow to switch on, call quality); using "
                       f"{d['name']} instead (--mic-device default: the system's default anyway)")
    return None, ""


class MicInput:
    """The default (or `device`) microphone through sounddevice (PortAudio), 16 kHz mono float32 in 80 ms
    blocks. If the device refuses 16 kHz it is opened at its own rate and resampled here. With no device asked
    for, a headset's microphone is passed over for the computer's own (`pick_input`); "default" is the system's
    default whatever it is."""

    def __init__(self, device=None, block: int = STEP, log=None):
        self.device, self.block, self.log = device, block, log
        self.closed = False
        self.overflows = 0
        self.rate = SR
        self.using = ""                         # what pick_input said last (logged when it changes)

    @staticmethod
    def check() -> None:
        try:
            import sounddevice  # noqa: F401
        except ImportError as e:
            raise VoiceUnavailable(f"the microphone needs the sounddevice package ({e}): {INSTALL}") from e
        except OSError as e:                    # the package is there but PortAudio is not
            raise VoiceUnavailable(f"sounddevice cannot load PortAudio ({e})") from e

    def chunks(self) -> Iterator[np.ndarray]:
        self.check()
        import sounddevice as sd
        q: queue.Queue = queue.Queue()

        def callback(indata, frames, time_info, status):
            if status and status.input_overflow:
                self.overflows += 1
            q.put(indata[:, 0].copy())

        dev = int(self.device) if isinstance(self.device, str) and self.device.isdigit() else self.device
        if dev in (None, "", "auto"):
            dev, why = pick_input(sd.query_devices(), sd.default.device[0])
            if why != self.using and self.log:
                self.log("voice: " + (why or "back to the system's default microphone"))
            self.using = why
        elif dev == "default":
            dev = None
        try:
            stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=self.block,
                                    device=dev, callback=callback)
            self.rate = SR
        except sd.PortAudioError:
            rate = int(sd.query_devices(dev, "input")["default_samplerate"])
            stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                                    blocksize=int(self.block * rate / SR), device=dev, callback=callback)
            self.rate = rate
        with stream:
            while not self.closed:
                try:
                    x = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                yield x if self.rate == SR else to_mono_16k(x, self.rate)

    def close(self) -> None:
        self.closed = True


def list_devices() -> str:
    MicInput.check()
    import sounddevice as sd
    return str(sd.query_devices())


# ------------------------------------------------------------------------------------------ recognizer

Hyp = list  # [(word, confidence)] for the whole utterance so far; the last word may be unfinished


class Recognizer(Protocol):
    def start(self) -> None: ...                        # a new utterance
    def feed(self, chunk: np.ndarray) -> list[Hyp]: ... # one hypothesis per completed 80 ms step
    def finish(self) -> Hyp: ...                        # the final hypothesis of the utterance


# ------------------------------------------------------------------------------------------ which words are final

PAUSE_MS, PAUSES = 240, 4   # so much silence may be the end already; told at most so many times in one utterance
SURE, STABLE = 0.9, 4      # this confident, or unchanged for this many steps


@dataclass
class Commit:
    word: str
    conf: float
    t: float                 # audio time (s) at which it was emitted
    shown_t: float           # audio time at which this word was first shown at this place
    index: int               # place in the utterance
    flushed: bool = False    # emitted by the end-of-speech flush, not by the rule


class Committer:
    """Hypotheses in, final words out, in order, each word once. Positional: the k-th emitted word is
    the k-th word of the hypothesis when it was emitted; if the hypothesis later changes an emitted word,
    that word stays emitted and the change is recorded in `revisions` (place, emitted, now shown)."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.committed: list[Commit] = []
        self.prev: list[str] = []
        self.since: list[int] = []
        self.first: list[float] = []
        self.n = 0
        self.revisions: list[tuple[int, str, str]] = []
        self._rev_seen: set[tuple[int, str, str]] = set()

    def _track(self, words: list[str], t: float) -> None:
        self.n += 1
        since, first = [], []
        changed = False
        for i, w in enumerate(words):
            changed = changed or i >= len(self.prev) or self.prev[i] != w
            since.append(self.n if changed else self.since[i])
            first.append(t if changed else self.first[i])
        self.prev, self.since, self.first = list(words), since, first
        for c in self.committed:
            if c.index < len(words) and words[c.index] != c.word:
                key = (c.index, c.word, words[c.index])
                if key not in self._rev_seen:
                    self._rev_seen.add(key)
                    self.revisions.append(key)

    def _final(self, k: int, hyp: list[tuple[str, float]], silent: int) -> bool:
        complete = k < len(hyp) - 1 or silent >= 1
        return complete and (hyp[k][1] >= SURE or self.n - self.since[k] + 1 >= STABLE)

    def update(self, hyp: list[tuple[str, float]], t: float, silent: int = 0) -> list[Commit]:
        """One step's normalized hypothesis [(word, confidence)] at audio time t; `silent`: how many steps
        the audio has been silent (the speaker paused)."""
        self._track([w for w, _ in hyp], t)
        out = []
        k = len(self.committed)
        while k < len(hyp) and self._final(k, hyp, silent):
            out.append(self._emit(hyp, k, t))
            k += 1
        return out

    def flush(self, hyp: list[tuple[str, float]], t: float) -> list[Commit]:
        """End of speech: every word of the final hypothesis not yet emitted."""
        self._track([w for w, _ in hyp], t)
        return [self._emit(hyp, k, t, flushed=True) for k in range(len(self.committed), len(hyp))]

    def _emit(self, hyp, k, t, flushed=False) -> Commit:
        c = Commit(hyp[k][0], hyp[k][1], t, self.first[k], k, flushed)
        self.committed.append(c)
        return c


# ------------------------------------------------------------------------------------------ end of speech

class EnergyVad:
    """Speech / not speech per 80 ms block from its level: speech when the RMS level is above both
    `min_db` (dBFS) and the noise floor + `margin_db`. The noise floor is the quietest block of the last
    `window_s` seconds (minimum statistics), so it follows a steady fan or room noise both up and down,
    and speech from the first block on counts (see `floor`)."""

    def __init__(self, min_db: float = -50.0, margin_db: float = 12.0, window_s: float = 5.0,
                 seed_s: float = 1.0):
        self.min_db, self.margin_db = min_db, margin_db
        self.levels: deque = deque(maxlen=max(1, int(window_s / STEP_S)))
        self.level = -120.0
        self.n = 0
        self.seed_n = int(round(seed_s / STEP_S))

    @property
    def floor(self) -> float:
        """For the first `seed_s` a quiet level (min_db - margin_db) counts too, so speech from the very
        first block is heard; after that only what was measured."""
        f = min(self.levels) if self.levels else self.min_db - self.margin_db
        return min(f, self.min_db - self.margin_db) if self.n <= self.seed_n else f

    def __call__(self, block: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if len(block) else 0.0
        db = 20 * math.log10(rms) if rms > 1e-6 else -120.0
        self.level = db
        self.n += 1
        self.levels.append(db)
        return db > max(self.min_db, self.floor + self.margin_db)


def level01(block, floor_db: float = -55.0, top_db: float = -15.0) -> float:
    """The level of an audio block for a meter: its RMS in dBFS mapped from [floor_db, top_db] to 0..1."""
    rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if len(block) else 0.0
    db = 20 * math.log10(rms) if rms > 1e-6 else -120.0
    return min(1.0, max(0.0, (db - floor_db) / (top_db - floor_db)))


@dataclass
class Heard:
    """What the Listener produces: a word or an end, with audio times for measurement."""
    kind: str                       # word | pause | end | revise (the final reading, right before the end)
    text: str = ""
    t: float = 0.0                  # audio time (s) when it was emitted
    conf: float | None = None
    shown_t: float | None = None
    flushed: bool = False
    info: dict = field(default_factory=dict)   # end: final hypothesis, revisions, speech end time


class Listener:
    """Blocks of audio in, Heard words and ends out. Outside an utterance only the level detector runs
    (the last `preroll_ms` are kept); the first speech block starts the recognizer on the pre-roll. After
    `eos_ms` without speech (or at `max_utt_s`, or at the end of the input) the held words are flushed from
    the final hypothesis and one `end` follows, if the utterance had any word."""

    def __init__(self, recognizer: Recognizer, eos_ms: int = 500, vad=None, preroll_ms: int = 320, max_utt_s: float = 15.0, on_hyp=None, pause_ms: int = 0):
        """pause_ms: this much silence is told as a `pause`, with the words so far (0: never)."""
        self.rec = recognizer
        self.committer = Committer()
        self.eos_steps = max(1, int(round(eos_ms / (STEP_S * 1000))))
        self.pause_steps = int(round(pause_ms / (STEP_S * 1000)))
        self.asked = False                      # the recognizer was asked for its final words, and nothing was said since
        self.peeked = False                     # the screen was asked to be captured while waiting for Scribe's early commit
        self.told, self.pauses = "", 0          # the words the last `pause` of this utterance told, and how many there were
        self.vad = vad or EnergyVad()
        self.pre_n = max(0, int(round(preroll_ms / (STEP_S * 1000))))
        self.max_steps = int(max_utt_s / STEP_S)
        self.on_hyp = on_hyp                    # called with (normalized hyp, audio time) at each step
        self.buf = np.zeros(0, np.float32)
        self.samples = 0
        self.pre: list[np.ndarray] = []
        self.active = False
        self.silent = 0
        self.steps = 0
        self.last_speech_t = 0.0
        self.hyp: list[tuple[str, float]] = []
        self.utterances = 0
        self.rewrite = None                     # optional: [(word, conf)] -> [(word, conf)]

    @property
    def now(self) -> float:
        return self.samples / SR

    def push(self, audio: np.ndarray) -> list[Heard]:
        self.buf = np.concatenate([self.buf, np.asarray(audio, np.float32).reshape(-1)])
        out: list[Heard] = []
        while len(self.buf) >= STEP:
            block, self.buf = self.buf[:STEP], self.buf[STEP:]
            out += self._block(block)
        return out

    def close(self) -> list[Heard]:
        out = []
        if len(self.buf):
            out += self._block(np.concatenate([self.buf, np.zeros(STEP - len(self.buf), np.float32)]))
            self.buf = np.zeros(0, np.float32)
        if self.active:
            out += self._end()
        return out

    def _block(self, block: np.ndarray) -> list[Heard]:
        self.samples += len(block)
        speech = self.vad(block)
        if not self.active:
            self.pre.append(block)
            if len(self.pre) > self.pre_n + 1:
                self.pre.pop(0)
            if not speech:
                return []
            self.active, self.silent, self.steps = True, 0, 0
            self.rec.start()
            self.committer.reset()
            self.hyp, self.told, self.pauses, self.asked, self.peeked = [], "", 0, False, False
            feed, self.pre = self.pre, []
        else:
            feed = [block]
        if speech:
            self.silent, self.asked, self.peeked = 0, False, False
            self.last_speech_t = self.now
        else:
            self.silent += 1
        out = []
        for b in feed:
            for raw in self.rec.feed(b):
                out += self._hyp(raw)
        self.steps += 1
        if self.silent >= self.eos_steps or self.steps >= self.max_steps:
            out += self._end()
        elif self.pause_steps and self.silent >= self.pause_steps:
            out += self._pause()
        return out

    def _pause(self) -> list[Heard]:
        """The words so far, once; again when they are read otherwise while the silence goes on."""
        if not self.asked and self.hyp and hasattr(self.rec, "pause"):      # (no draft yet, or asked a moment ago: at the next block)
            self.asked = self.rec.pause()        # ask Scribe for its final words now so they arrive before EOS
        if getattr(self.rec, "awaiting_early", False):
            if not self.peeked:
                self.peeked = True
                return [Heard(PAUSE, "", self.now)]  # look at the screen now while Scribe commits; ask once final words arrive
            return []                                # wait for Scribe's committed final words instead of guessing on a messy draft
        said = " ".join(w for w, _ in self.hyp)
        if not said or said == self.told or self.pauses >= PAUSES:
            return []
        self.told, self.pauses = said, self.pauses + 1
        return [Heard(PAUSE, said, self.now)]

    def _written(self, hyp):
        return hyp if self.rewrite is None else list(self.rewrite(hyp))

    def _hyp(self, raw: Hyp) -> list[Heard]:
        self.hyp = self._written(normalize_words(raw))
        if self.on_hyp:
            self.on_hyp(self.hyp, self.now)
        return [Heard(WORD, c.word, c.t, c.conf, c.shown_t)
                for c in self.committer.update(self.hyp, self.now, self.silent)]

    def _end(self) -> list[Heard]:
        final = self._written(normalize_words(self.rec.finish(asked=True) if self.asked else self.rec.finish())) if self.steps else []
        if getattr(self.rec, "failed", False):       # the speech model could not hear it: no words, not even its drafts
            said = [c.word for c in self.committer.committed]
            self.active, self.pre, self.silent = False, [], 0
            self.committer.reset()
            return [Heard(END, BROKEN, self.now, info={"final": [], "emitted": said, "revisions": [],
                                                       "speech_end_t": self.last_speech_t})] if said else []
        if final or not self.hyp:
            self.hyp = final
        if self.on_hyp:
            self.on_hyp(self.hyp, self.now)
        out = [Heard(WORD, c.word, c.t, c.conf, c.shown_t, flushed=True)
               for c in self.committer.flush(self.hyp, self.now)]
        self.active, self.pre, self.silent = False, [], 0
        if self.committer.committed and self.hyp:
            said = [w for w, _ in self.hyp]
            if said != [c.word for c in self.committer.committed]:
                out.append(Heard(REVISE, " ".join(said), self.now, flushed=True))
        if self.committer.committed:
            self.utterances += 1
            out.append(Heard(END, t=self.now, info={
                "final": [w for w, _ in self.hyp],
                "emitted": [c.word for c in self.committer.committed],
                "revisions": list(self.committer.revisions),
                "speech_end_t": self.last_speech_t}))
        self.committer.reset()
        return out


# ------------------------------------------------------------------------------------------ the source

class VoiceSource:
    """A SpeechSource (fastcu/live/speech.py): final words and one `end` per utterance, from an audio
    input through the recognizer. `log` (e.g. print to stderr) gets one line per
    utterance: what was emitted and, if the model changed its mind after a word was emitted, what it
    finally heard."""

    def __init__(self, audio: AudioInput, recognizer: Recognizer, eos_ms: int = 480, vad=None, log=None, clock=time.monotonic, silence_warn_s: float = 3.0,
                 pause_ms: int = PAUSE_MS):
        self.audio, self.rec, self.log, self.clock = audio, recognizer, log, clock
        self.listener = Listener(recognizer, eos_ms=eos_ms, vad=vad, pause_ms=pause_ms)
        self.silence_warn_steps = int(silence_warn_s / STEP_S)
        self.heard: list[Heard] = []
        self.on_level = None                    # optional: called with the level (0..1) of every audio block
        self.listening = None                   # optional: () -> is the interface listening (else: always)
        self.warn = None                        # optional: (text, more) -> None, says it on the capsule

    def events(self) -> Iterator[WordEvent]:
        zero_steps, warned = 0, False
        try:
            for chunk in self.audio.chunks():
                if not warned and self.log:
                    if np.any(chunk):
                        warned = True
                    else:
                        zero_steps += max(1, round(len(chunk) / STEP))
                        if zero_steps >= self.silence_warn_steps:
                            warned = True
                            self.log("voice: the microphone gives exact silence: on macOS allow the microphone "
                                     "(System Settings > Privacy & Security > Microphone)")
                if self.on_level is not None:
                    self.on_level(level01(chunk))
                yield from self._out(self.listener.push(chunk))
            yield from self._out(self.listener.close())
        finally:
            self.audio.close()

    def _out(self, heard: list[Heard]) -> Iterator[WordEvent]:
        for h in heard:
            self.heard.append(h)
            if h.kind == END and self.log:
                said = " ".join(h.info["emitted"])
                final = " ".join(h.info["final"])
                self.log(f"voice: heard \"{said}\"" + (f" (model's final: \"{final}\")" if final != said else ""))
            yield WordEvent(h.kind, h.text, self.clock())
