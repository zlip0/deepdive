"""API keys, kept out of the settings file.

On macOS they are in the login Keychain (generic passwords, service "DeepDive"), written and read with Apple's own
/usr/bin/security tool. A key never appears on a command line: the commands go to `security -i` on its standard input, and
the value is base64 (no quoting questions). Elsewhere (Linux, the tests) a file next to the settings file, readable by its
owner only, stands in. Nothing here logs or prints a key. An environment variable (AI_GATEWAY_API_KEY ...) wins.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading

SERVICE = "DeepDive"
ELEVENLABS_KEY = "elevenlabs-api-key"      # Scribe
VERCEL_KEY = "vercel-api-key"              # DeepSeek
FIREWORKS_KEY = "fireworks-api-key"        # the same, asked directly
ENV = {ELEVENLABS_KEY: "ELEVENLABS_API_KEY", VERCEL_KEY: "AI_GATEWAY_API_KEY", FIREWORKS_KEY: "FIREWORKS_API_KEY"}
NAMES = tuple(ENV)
SECURITY = "/usr/bin/security"
NOT_FOUND = 44                         # security's exit status for "the specified item could not be found"
MAX_LEN = 900                          # base64 characters: `security -i` reads each command into a short line buffer


class SecretError(RuntimeError):
    """The store could not be read or written (the message never holds a value)."""


def _check_name(name: str) -> None:
    if name not in NAMES:
        raise SecretError(f"unknown secret {name!r}")


class MemoryStore:
    """In memory only (tests, and a run with no Keychain)."""

    where = "memory"

    def __init__(self, values: dict | None = None):
        self.values = dict(values or {})

    def get(self, name: str) -> str | None:
        _check_name(name)
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        self.values[name] = str(value)

    def delete(self, name: str) -> None:
        _check_name(name)
        self.values.pop(name, None)


class FileStore:
    """A JSON file, mode 0600 (not macOS). Default: next to the settings file (~/.config/fastcu/secrets.json)."""

    where = "file"

    def __init__(self, path: str | None = None):
        if path is None:
            from .settings import default_path
            path = os.path.join(os.path.dirname(default_path()), "secrets.json")
        self.path = path
        self.lock = threading.Lock()

    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise SecretError(f"cannot read {self.path} ({type(e).__name__})") from None

    def _write(self, d: dict) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get(self, name: str) -> str | None:
        _check_name(name)
        with self.lock:
            return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        with self.lock:
            d = self._read()
            d[name] = str(value)
            self._write(d)

    def delete(self, name: str) -> None:
        _check_name(name)
        with self.lock:
            d = self._read()
            if d.pop(name, None) is not None:
                self._write(d)


class KeychainStore:
    """The macOS login Keychain through /usr/bin/security. Values are cached in this process after the first read
    (the settings window and every availability check ask often; a Keychain read is a subprocess)."""

    where = "keychain"

    def __init__(self, service: str = SERVICE, run=None):
        self.service = service
        self.run = run or self._run
        self.cache: dict[str, str | None] = {}
        self.lock = threading.Lock()

    @staticmethod
    def _run(args: list[str], stdin: str | None = None) -> tuple[int, str]:
        try:
            p = subprocess.run([SECURITY, *args], input=stdin, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SecretError(f"the Keychain could not be reached ({type(e).__name__})") from None
        return p.returncode, p.stdout

    def _read(self, account: str) -> str | None:
        code, out = self.run(["find-generic-password", "-s", self.service, "-a", account, "-w"])
        if code == NOT_FOUND:
            return None
        if code != 0:
            raise SecretError(f"the Keychain refused to read {account} (status {code})")
        return out.strip()

    def get(self, name: str) -> str | None:
        _check_name(name)
        with self.lock:
            if name in self.cache:
                return self.cache[name]
            raw = self._read(name)
            value = _decode(raw) if raw is not None else None
            self.cache[name] = value
            return value

    def _write(self, account: str, enc: str) -> int:
        # -U: update the item when it exists. The command goes on stdin: the value is never in a process listing.
        line = f"add-generic-password -U -s {self.service} -a {account} -l \"{self.service} ({account})\" -w {enc}\n"
        code, _ = self.run(["-i"], stdin=line)
        return code

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        b64 = base64.b64encode(str(value).encode("utf-8")).decode("ascii")
        with self.lock:
            if len(b64) > MAX_LEN:
                raise SecretError(f"{name} is too long for a key")
            code = self._write(name, "b64:" + b64)
            if code != 0:
                raise SecretError(f"the Keychain refused to save {name} (status {code})")
            self.cache[name] = str(value)

    def delete(self, name: str) -> None:
        _check_name(name)
        with self.lock:
            code, _ = self.run(["delete-generic-password", "-s", self.service, "-a", name])
            if code not in (0, NOT_FOUND):
                raise SecretError(f"the Keychain refused to remove {name} (status {code})")
            self.cache[name] = None


def _decode(stored: str) -> str:
    if stored.startswith("b64:"):
        try:
            return base64.b64decode(stored[4:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raise SecretError("a Keychain item could not be decoded") from None
    return stored


_STORE = None


def store():
    """The store for this process: the Keychain on macOS, a 0600 file elsewhere. FASTCU_SECRETS=memory: memory only."""
    global _STORE
    if _STORE is None:
        if os.environ.get("FASTCU_SECRETS") == "memory":
            _STORE = MemoryStore()
        elif sys.platform == "darwin" and os.path.exists(SECURITY):
            _STORE = KeychainStore()
        else:
            _STORE = FileStore()
    return _STORE


def set_store(s) -> None:
    """Tests (and the settings window's preview) use another store."""
    global _STORE
    _STORE = s


def key(name: str, env=None, st=None) -> tuple[str | None, str]:
    """An API key: (value, where it came from: "env" | "keychain" | "file" | "memory" | ""). The environment wins."""
    env = os.environ if env is None else env
    var = ENV.get(name)
    if var and env.get(var):
        return env[var], "env"
    st = st or store()
    try:
        v = st.get(name)
    except SecretError:
        return None, ""
    return (v, st.where) if v else (None, "")


def mask(value: str | None) -> str:
    """What the window shows for a saved key: its kind and last 4 characters, never more."""
    if not value:
        return ""
    v = str(value)
    if len(v) < 12:
        return "••••"
    head = next((p for p in ("sk-proj-", "sk-") if v.startswith(p)), "")
    return f"{head}…{v[-4:]}"


def looks_like(name: str, value: str) -> str:
    """'' when `value` plausibly is that kind of key, else a short reason (no network; the Test button checks)."""
    v = (value or "").strip()
    if not v:
        return "Paste a key first."
    if any(c.isspace() for c in v):
        return "A key has no spaces in it."
    if v.startswith("sk-ant-"):
        return "That is an Anthropic key, which DeepDive doesn't use."
    if len(v) < 20:
        return "That key looks too short."
    return ""
