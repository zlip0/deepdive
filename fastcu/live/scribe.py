"""Scribe v3 Live (ElevenLabs, cloud) as a speech model.

    rec = ScribeRecognizer(read_key=lambda: key, may_send=lambda: listening, on_fail=lambda why: ...)

It is a Recognizer (fastcu.live.voice): start() / feed(chunk) -> [hyp per 80 ms step] / finish() -> hyp.

What leaves the Mac while Scribe is on: the audio of an utterance, from the moment DeepDive is listening
(`may_send`) and hears speech until the command ends. Not the silence between commands. Nothing else is sent: no screen content, no names.

When Scribe can't answer (no key, offline, an error, no final text in time) nothing else hears the audio: `on_fail`
says why, and the utterance is dropped (`failed`), because half a command is none.

Protocol (elevenlabs.io/docs, realtime speech to text, 2026-12-24): a WebSocket; 16 kHz PCM goes up as
input_audio_chunk messages, partial_transcript (the whole text since the last commit) comes back while the person
speaks, and a chunk with commit=true is answered by committed_transcript. Two facts shape the code:
- the first 2 s of a connection's audio are only collected, longer than many commands: a new connection
  starts with 2 s of silence (LEAD_S);
- the server hangs up 15 s after the last message: a connection is kept for the next command until IDLE_S.

One thread per connection owns the socket (an SSL socket must not be read and written from two threads). Standard
library only. Not yet measured against the real service with a key: tests/test_scribe.py talks to a local server.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import selectors
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from collections import deque

import numpy as np

from .voice import SR, STEP

URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
DEFAULT_MODEL = "scribe_v3_live"
DRAFT_CONF = 0.6            # a partial's words: the commit rule waits for them to settle
SEND_STEPS = 2              # 160 ms per message (the docs: 0.1 to 1 s)
LEAD_S = 2.0                # silence at the start of a connection
CONNECT_S = 3.0             # from the utterance's start: no connection by then (and it is over): it failed
FINAL_S = 1.5               # from the commit to the final text
EARLY_GAP_S = 1.0           # the final words of what was said so far are asked for early at most this often
REST_MAX = 64               # refused twice in a row and more often: it is left alone for 4, 16, at most so many utterances
IDLE_S = 12.0               # a quiet connection is closed by us before the server does (15 s)

ERRORS = {
    "auth_error": "the ElevenLabs key was not accepted",
    "quota_exceeded": "the ElevenLabs account has no credit left",
    "unaccepted_terms": "ElevenLabs' terms must be accepted on its website first",
    "rate_limited": "ElevenLabs says too many requests",
    "commit_throttled": "ElevenLabs says too many requests",
    "queue_overflow": "ElevenLabs is overloaded",
    "resource_exhausted": "ElevenLabs is overloaded",
    "session_time_limit_exceeded": "the ElevenLabs session ran out",
    "input_error": "ElevenLabs could not read the audio",
    "invalid_request": "ElevenLabs did not accept the request",
    "chunk_size_exceeded": "ElevenLabs did not accept the request",
    "transcriber_error": "ElevenLabs had an error",
    "error": "ElevenLabs had an error",
}
NOTHING_SAID = "insufficient_audio_activity"       # an answer, not a failure


class ScribeError(RuntimeError):
    """Scribe did not answer; the message is short and safe to show (it never holds the key). `code`: the
    server's error type, or ""."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------------------------------ WebSocket (RFC 6455)

TEXT, CLOSE, PING, PONG = 0x1, 0x8, 0x9, 0xA
MAX_MESSAGE = 4 << 20


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()


def frame(op: int, payload: bytes) -> bytes:
    """One final client frame (clients always mask)."""
    n = len(payload)
    head = bytes([0x80 | op])
    head += (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 1 << 16
             else bytes([0x80 | 127]) + struct.pack(">Q", n))
    mask = os.urandom(4)
    data = np.frombuffer(payload, np.uint8) ^ np.resize(np.frombuffer(mask, np.uint8), n)
    return head + mask + data.tobytes()


class Frames:
    """Bytes from the server in, whole messages [(opcode, payload)] out."""

    def __init__(self, first: bytes = b""):
        self.buf, self.op, self.parts = bytearray(first), 0, bytearray()

    def push(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        out = []
        while len(self.buf) >= 2:
            fin, op, n, at = self.buf[0] & 0x80, self.buf[0] & 0x0F, self.buf[1] & 0x7F, 2
            masked = self.buf[1] & 0x80
            if n >= 126:
                size = 2 if n == 126 else 8
                if len(self.buf) < at + size:
                    break
                n, at = int.from_bytes(self.buf[at:at + size], "big"), at + size
            if masked or n > MAX_MESSAGE or len(self.parts) + n > MAX_MESSAGE:
                raise ScribeError("ElevenLabs sent something unexpected")
            if len(self.buf) < at + n:
                break
            payload = bytes(self.buf[at:at + n])
            del self.buf[:at + n]
            if op >= 0x8:                              # a control frame may come between two parts
                out.append((op, payload))
                continue
            if op:
                self.op, self.parts = op, bytearray()
            self.parts += payload
            if fin:
                out.append((self.op, bytes(self.parts)))
                self.parts = bytearray()
        return out


def dial(url: str, headers: dict, timeout: float) -> tuple[socket.socket, bytes]:
    """An open WebSocket: (the socket, bytes that came right after the handshake)."""
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "wss" else 80)
    sock = socket.create_connection((u.hostname, port), timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if u.scheme == "wss":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        host = u.hostname if port in (80, 443) else f"{u.hostname}:{port}"
        lines = [f"GET {u.path}?{u.query} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"] + [f"{k}: {v}" for k, v in headers.items()]
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            more = sock.recv(4096)
            if not more or len(data) > 1 << 16:
                raise ScribeError("ElevenLabs closed the connection")
            data += more
        head, rest = data.split(b"\r\n\r\n", 1)
        first, *fields = head.decode("latin-1").split("\r\n")
        status = first.split()[1] if len(first.split()) > 1 else ""
        if status != "101":
            code = {"401": "auth_error", "403": "auth_error", "402": "quota_exceeded", "429": "rate_limited"}.get(status, "")
            raise ScribeError(ERRORS.get(code) or f"ElevenLabs answered {status or 'nothing useful'}", code)
        got = {k.strip().lower(): v.strip() for k, _, v in (f.partition(":") for f in fields)}
        if got.get("sec-websocket-accept") != accept_key(key):
            raise ScribeError("ElevenLabs sent something unexpected")
        return sock, rest
    except BaseException:
        sock.close()
        raise


# ------------------------------------------------------------------------------------------ one connection

def pcm(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def chunk_message(audio: np.ndarray, commit: bool = False) -> str:
    return json.dumps({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm(audio)).decode(),
                       "commit": commit, "sample_rate": SR})


class Connection:
    """One WebSocket and the thread that owns it. Utterances follow each other on it: begin(), send()...,
    send(commit=True), wait_final(). `error` is set (and stays) when it can't be used any more."""

    def __init__(self, key: str, model: str = DEFAULT_MODEL, url: str = URL, language: str = "en",
                 timeout: float = CONNECT_S, idle_s: float = IDLE_S):
        q = {"model_id": model, "audio_format": f"pcm_{SR}", "commit_strategy": "manual"}
        if language:
            q["language_code"] = language
        self.url, self.key = url + "?" + urllib.parse.urlencode(q), key
        self.timeout, self.idle_s = timeout, idle_s
        self.cv = threading.Condition()
        self.out: deque[str] = deque()
        self.ready = self.closing = False
        self.error: ScribeError | None = None
        self.parts: list[str] = []
        self.partial = ""
        self.awaiting, self.final = 0, False
        self.over = ""                                 # the message after which it was closed
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_w.setblocking(False)
        self.thread = threading.Thread(target=self._run, name="fastcu-scribe", daemon=True)
        self.thread.start()

    # -- used by the voice thread
    @property
    def usable(self) -> bool:
        return self.error is None and not self.closing

    def begin(self) -> None:
        with self.cv:
            self.parts, self.partial, self.awaiting, self.final = [], "", 0, False      # awaiting: commits without an answer yet

    def send(self, audio: np.ndarray, commit: bool = False) -> None:
        msg = chunk_message(audio, commit)
        with self.cv:
            if commit:
                self.awaiting, self.final = self.awaiting + 1, False
            self.out.append(msg)
        self._wake()

    def _answered(self) -> None:
        self.final, self.awaiting = self.awaiting == 1, max(0, self.awaiting - 1)

    def words(self) -> list[tuple[str, float]]:
        with self.cv:
            return ([(w, 1.0) for w in spoken(" ".join(self.parts))] + [(w, DRAFT_CONF) for w in spoken(self.partial)])

    def wait(self, done, until: float, going=lambda: True) -> bool:
        """Until done() or an error; False at the time `until`, or as soon as going() is False."""
        with self.cv:
            while not done() and self.error is None:
                left = until - time.monotonic()
                if left <= 0 or not going():
                    return False
                self.cv.wait(min(left, 0.05))
            return self.error is None

    def close(self) -> None:
        self.closing = True
        self._wake()

    def _wake(self) -> None:
        try:
            self._wake_w.send(b"x")
        except OSError:                                # full (it will wake anyway) or closed
            pass

    # -- the connection's own thread
    def _run(self) -> None:
        sock = None
        try:
            sock, rest = dial(self.url, {"xi-api-key": self.key, "User-Agent": "DeepDive"}, self.timeout)
            self._loop(sock, Frames(), rest)
            why = ScribeError("the connection was closed", self.over)
        except ScribeError as e:
            why = e
        except (TimeoutError, socket.timeout):
            why = ScribeError("ElevenLabs took too long to answer")
        except (OSError, ValueError):
            why = ScribeError("can't reach ElevenLabs (offline?)")
        except Exception as e:                         # noqa: BLE001  the voice thread must never wait for a dead one
            why = ScribeError(f"Scribe failed ({type(e).__name__})")
        with self.cv:
            self.error = self.error or why
            self.cv.notify_all()
        for s in (sock, self._wake_r, self._wake_w):
            if s is not None:
                s.close()

    def _loop(self, sock, frames: Frames, rest: bytes) -> None:
        last = time.monotonic()
        with selectors.DefaultSelector() as sel:
            sel.register(sock, selectors.EVENT_READ, "socket")
            sel.register(self._wake_r, selectors.EVENT_READ, "wake")
            for op, payload in frames.push(rest):
                if not self._message(sock, op, payload):
                    return
            while True:
                if self.closing or time.monotonic() - last > self.idle_s:
                    sock.sendall(frame(CLOSE, struct.pack(">H", 1000)))
                    return
                while self.ready:
                    with self.cv:
                        msg = self.out.popleft() if self.out else None
                    if msg is None:
                        break
                    sock.sendall(frame(TEXT, msg.encode()))
                    last = time.monotonic()
                for key, _ in sel.select(1.0):
                    if key.data == "wake":
                        self._wake_r.recv(4096)
                        continue
                    while True:
                        data = sock.recv(65536)
                        if not data:
                            raise ScribeError("ElevenLabs closed the connection")
                        for op, payload in frames.push(data):
                            if not self._message(sock, op, payload):
                                return
                        if not (hasattr(sock, "pending") and sock.pending()):
                            break

    def _message(self, sock, op: int, payload: bytes) -> bool:
        """False: the connection is over."""
        if op == PING:
            sock.sendall(frame(PONG, payload))
            return True
        if op == CLOSE:
            raise ScribeError("ElevenLabs closed the connection")
        if op != TEXT:
            return True
        m = json.loads(payload.decode())
        kind = m.get("message_type")
        text = str(m.get("text") or "")
        with self.cv:
            if kind == "session_started":
                self.ready = True
                silence = np.zeros(SR, np.float32)     # ahead of what was said while the connection was made
                self.out.extendleft([chunk_message(silence)] * int(LEAD_S))
            elif kind == "partial_transcript":
                if text.strip():                       # an empty one is only a keep-alive
                    self.partial = text
            elif kind == "committed_transcript":
                if text.strip():
                    self.parts.append(text)
                self.partial = ""
                self._answered()
            elif kind == NOTHING_SAID and self.awaiting:
                self.partial, self.closing, self.over = "", True, kind
                self._answered()
            elif kind in ERRORS or kind == NOTHING_SAID:
                raise ScribeError(ERRORS.get(kind, "ElevenLabs heard no speech"), kind)
            self.cv.notify_all()
        return True


def spoken(text: str) -> list[str]:
    """The words of a transcript, without what was not said ("(laughs)", "[music]")."""
    return re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text).split()


# ------------------------------------------------------------------------------------------ the recogniser

class ScribeRecognizer:
    name = "scribe"

    def __init__(self, read_key, may_send=None, model: str = DEFAULT_MODEL, log=None, connect=Connection,
                 clock=time.monotonic, on_fail=None):
        """read_key() -> the ElevenLabs key or None (read once and kept; reload_key() after a change).
        may_send() -> False while nothing may leave the Mac (not listening): the audio waits here.
        on_fail(message): this utterance could not be heard, and why (called once for it)."""
        self.read_key, self.model = read_key, model
        self.may_send = may_send or (lambda: True)
        self.log = log or (lambda s: None)
        self.on_fail = on_fail or (lambda why: None)
        self.connect, self.clock = connect, clock
        self.conn: Connection | None = None
        self.failed = False                            # this utterance was not heard: what came of it is no command
        self.audio: list[np.ndarray] = []
        self.sent = 0                                  # blocks sent to Scribe
        self.quick = True                              # may the final words of this utterance be asked for early?
        self.refused = self.rest = 0                   # how often in a row that went wrong; for so many utterances it is not tried
        self.early = False                             # they were, in this utterance
        self.committed = 0.0                           # when they were asked for last
        self.begun = False
        self.started = 0.0
        self.last: list[tuple[str, float]] = []
        self.last_error, self.last_ms = "", None
        self.calls = self.failures = 0
        self._key = None
        self.reload_key()

    def reload_key(self) -> None:
        try:
            key = str(self.read_key() or "").strip()
        except Exception:                              # noqa: BLE001
            key = ""
        self._key = key if key and not any(c.isspace() for c in key) else None
        self.last_error = ""
        self._drop()

    def has_key(self) -> bool:
        return self._key is not None

    def status(self) -> dict:
        return {"on": self.has_key(), "error": self.last_error, "ms": self.last_ms, "calls": self.calls,
                "failures": self.failures}

    # -- Recognizer
    def start(self) -> None:
        self.audio, self.sent, self.last = [], 0, []
        self.failed, self.begun, self.early, self.started = False, False, False, self.clock()
        self.quick, self.rest = not self.rest, max(0, self.rest - 1)

    def feed(self, chunk: np.ndarray) -> list:
        block = np.asarray(chunk, np.float32).reshape(-1).copy()
        self.audio.append(block)
        steps = max(1, len(block) // STEP)
        if not self.failed:
            if not self.may_send():
                return []
            why = self._to_scribe()
            if why is not None and self._again(why):
                why = self._to_scribe()
            c = self.conn
            if why is None and c is not None:
                self.last = c.words()
                return [list(self.last) for _ in range(steps)]
            self._fail(why or ScribeError("the connection was closed"))
        return []

    @property
    def awaiting_early(self) -> bool:
        """An early commit is in flight: wait for its final words before firing a guess on an interim draft."""
        return bool(self.early and self.conn is not None and self.conn.awaiting)

    def pause(self) -> bool:
        """The person may have finished: ask for the final words of what was said so far now. More can still be said after it.
        True when `finish(asked=True)` has nothing left to ask for if nothing more is said."""
        c = self.conn
        if self.failed or not self.quick or not self.begun or c is None or not c.ready or not c.usable or not self.last or \
                c.awaiting or self.clock() - self.committed < EARLY_GAP_S or not self.may_send():
            return False
        self.early, self.committed = True, self.clock()
        return self._to_scribe(commit=True) is None

    def _again(self, why: ScribeError) -> bool:
        """Asking early went wrong: all of the utterance goes to a new connection. It is tried again with the next one; when it
        keeps going wrong, less and less often, as each time costs about a second."""
        if not self.early:
            return False
        self.refused += 1
        self.rest = 0 if self.refused == 1 else min(4 ** (self.refused - 1), REST_MAX)
        self.log(f"voice: Scribe did not take a pause in the middle ({why.code or why}); what was said is sent once more, as a whole")
        self._drop()
        self.quick = self.early = self.begun = False
        self.sent, self.started = 0, self.clock()
        return True

    def finish(self, asked: bool = False) -> list[tuple[str, float]]:
        """asked: `pause` asked for these words already, and nothing was said since."""
        if not self.audio:
            return []
        try:
            if not self.may_send():                    # stopped: nobody wants the words
                self._drop()
                return []
            if not self.failed:
                why = self._final(asked and self.early)
                if why not in (None, "stopped") and self._again(why):
                    why = self._final(False)
                c = self.conn
                if why is None:
                    if self.early:
                        self.refused = 0
                    self.calls += 1
                    self.last_error = ""
                    return c.words()
                if why == "stopped":
                    self._drop()
                    return []
                self._fail(why)
            return []
        finally:
            self.audio = []

    # -- Scribe
    def _final(self, asked: bool):
        """The final words are there: None. Else why not."""
        c = self.conn
        if asked and c is not None:                           # never ask again before it has answered: it refuses that (commit_throttled)
            why = self._wait_final(c)
            if why is None and not c.parts:                    # there were words: one more look at all of it
                return ScribeError("ElevenLabs heard no speech")
            if why is not None or not c.partial:               # (a partial after the answer: it heard something the level detector did not)
                return why
        why = self._to_scribe(commit=True)
        return why or (self._wait_final(self.conn) if self.conn is not None else ScribeError("the connection was closed"))

    def _to_scribe(self, commit: bool = False):
        """Send what was not sent yet. None, or why Scribe can't hear this utterance (a ScribeError)."""
        if not self.begun:
            if self._key is None:
                return ScribeError("no ElevenLabs key", "no_key")
            if self.conn is None or not self.conn.usable:
                self.conn = self.connect(self._key, self.model)
            self.conn.begin()
            self.begun = True
        c = self.conn
        if c is None:                                  # the key was changed meanwhile (Settings, another thread)
            return ScribeError("the connection was closed")
        if c.error is not None:
            return c.error
        if commit or len(self.audio) - self.sent >= SEND_STEPS:
            rest = self.audio[self.sent:]
            self.sent = len(self.audio)
            c.send(np.concatenate(rest) if rest else np.zeros(0, np.float32), commit)
        return None

    def _wait_final(self, c):
        t = time.monotonic()
        if not c.ready:
            c.wait(lambda: c.ready, t + max(0.0, CONNECT_S - (self.clock() - self.started)), self.may_send)
        if c.ready:
            c.wait(lambda: c.final, time.monotonic() + FINAL_S, self.may_send)
        if c.final:
            self.last_ms = (time.monotonic() - t) * 1000
            self.log(f"voice: Scribe's final words came {self.last_ms:.0f} ms after the end")
            return None
        if c.error is not None:
            return c.error
        return ScribeError("ElevenLabs took too long to answer") if self.may_send() else "stopped"

    def _drop(self) -> None:
        c, self.conn = self.conn, None                 # a late answer never lands in the next command
        if c is not None:
            c.close()

    def _fail(self, why: ScribeError) -> None:
        self._drop()
        self.failed = True
        self.failures += 1
        self.last_error = str(why)
        self.log(f"voice: {why}; what was just said is dropped")
        self.on_fail("Add an ElevenLabs key in Settings > Accounts." if why.code == "no_key"
                     else self.last_error[:1].upper() + self.last_error[1:] + ".")


def check(key: str | None, model: str = DEFAULT_MODEL, connect=Connection, timeout: float = 8.0) -> tuple[bool, str]:
    """The Test button: connect, and nothing is sent. (ok, message for the person)."""
    if not key:
        return False, "Add a key first."
    t = time.monotonic()
    c = connect(key, model)
    ok = c.wait(lambda: c.ready, t + timeout)
    c.close()
    if ok:
        return True, f"Connected in {(time.monotonic() - t) * 1000:.0f} ms."
    msg = str(c.error or "ElevenLabs took too long to answer")
    return False, msg[:1].upper() + msg[1:] + "."
