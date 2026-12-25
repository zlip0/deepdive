"""Asking a model over Chat Completions: one JSON answer per call, over a connection that stays open between the
steps of a task (a new one costs 60 to 150 ms). Standard library only.
"""
from __future__ import annotations

import base64
import http.client
import json
import ssl
import threading

from ..settings import OFF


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

    def __init__(self, key_fn, thinking: str = OFF, connect=_connect):
        """key_fn() -> the API key (read for every call: a new one counts at once)."""
        self.key_fn, self.thinking, self.connect = key_fn, thinking, connect
        self.plain = False                           # it does not take "answer in JSON" as a setting (the instructions ask for it too)
        self.used: dict = {}                         # what the last answer took, for the log
        self.idle: list = []                         # open connections not in use
        self.lock = threading.Lock()

    def check(self) -> None:
        """Is the key good? A free request; ModelError when not."""
        raise NotImplementedError

    def options(self, effort: str, most: int) -> dict:
        """What is this provider's own in a request."""
        raise NotImplementedError

    def body(self, system: str, user: str, image=None) -> dict:
        """The fixed instructions come first: a beginning that was seen before is reused."""
        off = self.thinking == OFF
        content = user if image is None else [{"type": "text", "text": p} if isinstance(p, str) else
                                              {"type": "image_url", "image_url": {"url": data_url(p)}} for p in parts(user, image)]
        return {"model": self.MODEL, "stream": False, **({} if self.plain else {"response_format": {"type": "json_object"}}),
                **self.options("none" if off else self.thinking, self.MOST if off else self.MOST_THINKING),
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}

    def complete(self, system: str, user: str, image=None) -> str:
        """The answer's text. image: a picture, or two: (before the last steps, now)."""
        seconds = self.TIMEOUT_S if self.thinking == OFF else self.TIMEOUT_THINKING_S
        try:
            out = self.send("POST", "/chat/completions", self.body(system, user, image), seconds)
        except ModelError as e:
            if e.code != 400 or self.plain:
                raise
            self.plain = True
            out = self.send("POST", "/chat/completions", self.body(system, user, image), seconds)
        self.used = self.usage(out)
        try:
            return str(out["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelError(f"{self.NAME}'s answer could not be read") from None

    def usage(self, out: dict) -> dict:
        """Tokens: sent, of them seen before; answered, of them thinking."""
        def at(*path):
            v = out.get("usage")
            for k in path:
                v = v.get(k) if isinstance(v, dict) else None
            return v
        return {"model": self.MODEL, "thinking": self.thinking, "sent": at("prompt_tokens"), "seen": at("prompt_tokens_details", "cached_tokens"),
                "answered": at("completion_tokens"), "thought": at("completion_tokens_details", "reasoning_tokens")}

    def warm(self) -> None:
        """Open a connection while the person is still speaking. Nothing is sent."""
        with self.lock:
            if self.idle or not self.key_fn():
                return

        def run():
            try:
                conn = self.connect(self.HOST, 5.0)
                conn.connect()
            except (OSError, http.client.HTTPException):
                return                               # the request itself will say what is wrong
            with self.lock:
                self.idle.append(conn)
        threading.Thread(target=run, name="fastcu-warm", daemon=True).start()

    def send(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        key = self.key_fn()
        if not key:
            raise ModelError(f"no {self.NAME} API key")
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "OpenDive"}
        data = None if body is None else json.dumps(body).encode()
        while True:
            with self.lock:
                conn = self.idle.pop() if self.idle else None
            reused = conn is not None
            try:
                conn = conn or self.connect(self.HOST, timeout)
                conn.timeout = timeout
                if getattr(conn, "sock", None) is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, self.PREFIX + path, data, headers)
                r = conn.getresponse()
                raw, status = r.read(), r.status
                break
            except TimeoutError:
                if conn is not None:
                    conn.close()
                raise ModelError(f"{self.NAME} did not answer in time") from None
            except (OSError, http.client.HTTPException) as e:
                if conn is not None:
                    conn.close()
                if not reused:                       # else it was closed while idle: once more on another connection
                    raise ModelError(f"no connection to {self.NAME} ({type(e).__name__})") from None
        try:
            got = json.loads(raw)
        except ValueError:
            got = None
        if status != 200:
            conn.close()
            raise ModelError(self.WHY.get(status, f"{self.NAME} answered {status}"), status)
        with self.lock:
            self.idle.append(conn)
        if not isinstance(got, dict):
            raise ModelError(f"{self.NAME}'s answer could not be read")
        return got


def parts(user: str, image) -> list:
    """The question and its picture; of two, the first is how it was before."""
    if isinstance(image, bytes):
        return [user, image]
    before, now = image
    return [user, "The screen before your last steps:", before, "The screen now. What is different is what those steps did:", now]


def data_url(image: bytes) -> str:
    kind = "png" if image[:4] == b"\x89PNG" else "jpeg"
    return f"data:image/{kind};base64,{base64.b64encode(image).decode()}"
