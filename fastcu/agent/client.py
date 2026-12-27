"""Asking a model over Chat Completions: one JSON answer per call, over a connection that stays open between the
steps of a task (a new one costs 60 to 150 ms). Of 112 answers 6 took 4 to 13 seconds instead of 1.3 (25 December 2026): when none
came after AGAIN_S the same is asked once more, on another connection, and the first answer counts. Standard library only.
"""
from __future__ import annotations

import base64
import http.client
import json
import queue
import socket
import ssl
import threading
import time
import uuid

from ..settings import OFF

AGAIN_S = 3.0             # no answer by then: ask once more
QUICK = (OFF, "low")      # with more thinking than this an answer may well take longer
STATIC_KEYS = ("commands", "earlier", "controls")   # of a question: the same when it is asked again about the same screen
ADDENDUM = "\n\nThis "    # so begin the instructions for one question only (HEAR, QUICK): they go last


class ModelError(RuntimeError):
    """The model did not answer; the message is short and safe to show (it never holds the key). code: the HTTP status."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _connect(host: str, timeout: float):
    return http.client.HTTPSConnection(host, timeout=timeout, context=ssl.create_default_context())


class Client:
    """A provider of the reasoning model, over Chat Completions."""
    NAME, HOST, PREFIX, MODEL = "", "", "", ""
    WHY: dict = {}                                   # status -> what to say
    MOST, TIMEOUT_S = 1500, 20.0                     # of an answer without thinking
    MOST_THINKING, TIMEOUT_THINKING_S = 8000, 60.0
    AGAIN_S = AGAIN_S                                # subclass (Fireworks) can retry sooner
    WARM = 2                                         # keep 2 TLS connections ready for parallel quick + thinking / retries

    def __init__(self, key_fn, thinking: str = OFF, connect=_connect):
        """key_fn() -> the API key (read for every call: a new one counts at once)."""
        self.key_fn, self.thinking, self.connect = key_fn, thinking, connect
        self.plain = False                           # it does not take "answer in JSON" as a setting (the instructions ask for it too)
        self._last_used: dict = {}                   # fallback when read from another thread
        self._tls = threading.local()                # per-thread usage so parallel quick + thinking never overwrite each other
        self.idle: list = []                         # open connections not in use
        self.lock = threading.Lock()
        self.session_id = uuid.uuid4().hex           # a random number: the host sends all with the same one to where its cache is

    @property
    def used(self) -> dict:
        return getattr(self._tls, "used", self._last_used)

    @used.setter
    def used(self, value: dict) -> None:
        self._tls.used = value
        self._last_used = value

    def check(self) -> None:
        """Is the key good? A free request; ModelError when not."""
        raise NotImplementedError

    def options(self, effort: str, most: int) -> dict:
        """What is this provider's own in a request."""
        raise NotImplementedError

    def body(self, system: str, user: str, image, thinking: str) -> dict:
        """The fixed instructions and the screen come first, what was said last: a beginning that was seen before is reused, also
        when the same picture is asked about again."""
        off = thinking == OFF
        base_sys, extra_sys = _split_system(system)
        content = _user_content(user, image, extra_sys)
        return {"model": self.MODEL, "stream": True,
                **({} if self.plain else {"response_format": {"type": "json_object"}, "stream_options": {"include_usage": True}}),
                **self.options("none" if off else thinking, self.MOST if off else self.MOST_THINKING),
                "messages": [{"role": "system", "content": base_sys}, {"role": "user", "content": content}]}

    def complete(self, system: str, user: str, image=None, quick: bool = False) -> str:
        """The answer's text. image: a picture, or two: (before the last steps, now). quick: without thinking, whatever is set."""
        thinking = OFF if quick else self.thinking
        try:
            out, which = self.ask(self.body(system, user, image, thinking), thinking)
        except ModelError as e:
            if e.code != 400 or self.plain:
                raise
            self.plain = True
            out, which = self.ask(self.body(system, user, image, thinking), thinking)
        self.used = self.usage(out, thinking) | ({"asked_twice": f"answer {which} came first"} if which else {})
        try:
            return str(out["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelError(f"{self.NAME}'s answer could not be read") from None

    def ask(self, body: dict, thinking: str) -> tuple[dict, int]:
        """(the answer, which of the two requests it came from; 0 when one was enough).
        Only sends a backup request after AGAIN_S if the first stream has not produced a token yet."""
        seconds = self.TIMEOUT_S if thinking == OFF else self.TIMEOUT_THINKING_S
        if thinking not in QUICK:
            return self.send("POST", "/chat/completions", body, seconds), 0
        came: queue.Queue = queue.Queue()
        started = threading.Event()

        def start(which: int) -> None:
            def run():
                try:
                    if which == 1:
                        out = self._send_stream(body, seconds, started)
                    else:
                        out = self.send("POST", "/chat/completions", body, seconds)
                    came.put((which, out, None))
                except Exception as e:               # noqa: BLE001 - raised below, where the answer is waited for
                    came.put((which, None, e))
            threading.Thread(target=run, name="fastcu-ask", daemon=True).start()
        start(1)
        try:
            _, out, error = came.get(timeout=min(self.AGAIN_S, AGAIN_S))
            which = 0
        except queue.Empty:
            if started.is_set():                     # already streaming tokens: don't pile a duplicate onto the worker
                _, out, error = came.get()
                which = 0
            else:
                start(2)
                which, out, error = came.get()
                if error is not None:                # the other one may still answer; when neither does, the first says why
                    other = came.get()
                    which, out, error = other if other[2] is None or other[0] == 1 else (which, out, error)
        if error is not None:
            raise error
        return out, which

    def _send_stream(self, body: dict, timeout: float, started: threading.Event) -> dict:
        """Call send() passing `started` when subclasses haven't overridden send() with a 4-arg signature."""
        self._tls.started = started
        try:
            return self.send("POST", "/chat/completions", body, timeout)
        finally:
            self._tls.started = None

    def usage(self, out: dict, thinking: str) -> dict:
        """Tokens: sent, of them seen before; answered, of them thinking."""
        def at(*path):
            v = out.get("usage")
            for k in path:
                v = v.get(k) if isinstance(v, dict) else None
            return v
        u = {"model": self.MODEL, "thinking": thinking, "sent": at("prompt_tokens"), "seen": at("prompt_tokens_details", "cached_tokens"),
             "answered": at("completion_tokens"), "thought": at("completion_tokens_details", "reasoning_tokens")}
        timing = out.get("_timing")
        if isinstance(timing, dict):
            if timing.get("ttft_ms") is not None:
                u["ttft_ms"] = timing["ttft_ms"]
            if timing.get("content_ms") is not None:
                u["content_ms"] = timing["content_ms"]
        return u

    def warm(self) -> None:
        """Open up to WARM connections while the person is still speaking. Nothing is sent."""
        with self.lock:
            need = self.WARM - len(self.idle)
            if need <= 0 or not self.key_fn():
                return

        def run():
            try:
                conn = self.connect(self.HOST, 5.0)
                conn.connect()
                _nodelay(conn)
            except (OSError, http.client.HTTPException):
                return                               # the request itself will say what is wrong
            with self.lock:
                if len(self.idle) < self.WARM:
                    self.idle.append(conn)
                else:
                    conn.close()
        for _ in range(need):
            threading.Thread(target=run, name="fastcu-warm", daemon=True).start()

    def send(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        key = self.key_fn()
        if not key:
            raise ModelError(f"no {self.NAME} API key")
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "DeepDive",
                   "x-session-affinity": self.session_id}
        data = None if body is None else json.dumps(body).encode()
        got, status, reusable = None, 0, True
        while True:
            with self.lock:
                conn = self.idle.pop() if self.idle else None
            reused = conn is not None
            try:
                conn = conn or self.connect(self.HOST, timeout)
                conn.timeout = timeout
                if getattr(conn, "sock", None) is not None:
                    conn.sock.settimeout(timeout)
                    _nodelay(conn)
                t0, sent_at = time.perf_counter(), time.time()
                conn.request(method, self.PREFIX + path, data, headers)
                _nodelay(conn)
                r = conn.getresponse()
                status = r.status
                ctype = (r.getheader("content-type") or "").lower() if hasattr(r, "getheader") else ""
                if status == 200 and "text/event-stream" in ctype and hasattr(r, "readline"):
                    got, reusable = _read_sse(r, t0, sent_at, self.NAME, getattr(self._tls, "started", None))
                else:
                    raw = r.read()
                    try:
                        got = json.loads(raw)
                    except ValueError:
                        got = None
                break
            except ModelError:
                if conn is not None:
                    conn.close()
                raise
            except TimeoutError:
                if conn is not None:
                    conn.close()
                raise ModelError(f"{self.NAME} did not answer in time") from None
            except (OSError, http.client.HTTPException) as e:
                if conn is not None:
                    conn.close()
                if not reused:                       # else it was closed while idle: once more on another connection
                    raise ModelError(f"no connection to {self.NAME} ({type(e).__name__})") from None
        if status != 200:
            conn.close()
            raise ModelError(self.WHY.get(status, f"{self.NAME} answered {status}"), status)
        if reusable:
            with self.lock:
                self.idle.append(conn)
        else:
            conn.close()
        if not isinstance(got, dict):
            raise ModelError(f"{self.NAME}'s answer could not be read")
        return got


def _nodelay(conn) -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None and hasattr(sock, "setsockopt"):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass


def _read_sse(r, t0: float, sent_at: float, name: str, started: threading.Event | None = None) -> tuple[dict, bool]:
    """Read an OpenAI-style SSE stream -> (Chat Completions dict with _timing, connection reusable)."""
    parts, usage, about, perf, ttft_ms, content_ms = [], None, None, None, None, None
    while True:
        line = r.readline()
        if not line:
            break
        s = line.decode("utf-8", errors="replace").strip()
        if not s.startswith("data:"):
            continue
        payload = s[5:].strip()
        if payload == "[DONE]":
            r.read()                                 # drain trailing chunked terminator so keep-alive stays clean
            break
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            raise ModelError(f"{name}'s answer could not be read")
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        perf = chunk.get("perf_metrics") or perf
        choices = chunk.get("choices")
        if isinstance(choices, list) and choices:
            delta = choices[0].get("delta") or {}
            about = delta.get("provider_metadata") or about      # (comes with the last of them)
            text = delta.get("content") or ""
            reason = delta.get("reasoning") or delta.get("reasoning_content") or ""
            if (text or reason) and ttft_ms is None:
                ttft_ms = round((time.perf_counter() - t0) * 1000, 1)
                if started is not None:
                    started.set()
            if text:
                if content_ms is None:
                    content_ms = round((time.perf_counter() - t0) * 1000, 1)
                parts.append(text)
    out: dict = {"choices": [{"message": {"content": "".join(parts), "provider_metadata": about}}],
                 "_timing": {"ttft_ms": ttft_ms, "content_ms": content_ms, "sent_at": sent_at}}
    if usage is not None:
        out["usage"] = usage
    if perf is not None:
        out["perf_metrics"] = perf
    reusable = bool(r.isclosed()) if hasattr(r, "isclosed") else True
    return out, reusable


def _split_system(system: str) -> tuple[str, str]:
    """(the instructions that are always the same, those for this question only)"""
    i = system.find(ADDENDUM)
    return (system[:i], system[i:]) if i != -1 else (system, "")


def _split_user(user: str) -> tuple[str, str] | None:
    """DeepDive's own question (JSON with "asked") -> (what is about the screen, what is about the request); None for another one."""
    if not isinstance(user, str) or not user.startswith("{"):
        return None
    try:
        d = json.loads(user)
    except ValueError:
        return None
    if not isinstance(d, dict) or "asked" not in d:
        return None
    static = {k: d[k] for k in STATIC_KEYS if k in d}
    dynamic = {k: v for k, v in d.items() if k not in STATIC_KEYS}
    return json.dumps(static, ensure_ascii=False) if static else "", json.dumps(dynamic, ensure_ascii=False)


def _user_content(user: str, image, extra_sys: str):
    """The question with its pictures: the screen first, then what was said, then the instructions for this question only."""
    split = _split_user(user) if image is not None else None
    if split is not None:
        static_text, dynamic_text = split
        tail = dynamic_text + extra_sys
        head = [{"type": "text", "text": static_text}] if static_text else []
        if isinstance(image, bytes):
            return head + [{"type": "image_url", "image_url": {"url": data_url(image)}}, {"type": "text", "text": tail}]
        before, now = image
        return head + [
            {"type": "text", "text": "The screen before your last steps:"},
            {"type": "image_url", "image_url": {"url": data_url(before)}},
            {"type": "text", "text": "The screen now. What is different is what those steps did:"},
            {"type": "image_url", "image_url": {"url": data_url(now)}},
            {"type": "text", "text": tail}]
    text = user + extra_sys
    if image is None:
        return text
    return [{"type": "text", "text": p} if isinstance(p, str) else
            {"type": "image_url", "image_url": {"url": data_url(p)}} for p in parts(text, image)]


def parts(user: str, image) -> list:
    """The question and its picture; of two, the first is how it was before."""
    if isinstance(image, bytes):
        return [user, image]
    before, now = image
    return [user, "The screen before your last steps:", before, "The screen now. What is different is what those steps did:", now]


def data_url(image: bytes) -> str:
    kind = "png" if image[:4] == b"\x89PNG" else "jpeg"
    return f"data:image/{kind};base64,{base64.b64encode(image).decode()}"
