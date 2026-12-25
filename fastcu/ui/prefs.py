"""Behind the Settings window: the state its page draws, and what each of its commands does.

    prefs.state()                                  # everything the page draws (never a key)
    prefs.command({"cmd": "set", "key": "handoff.ask_first", "value": True})

A change applies at once, is written to the settings file (fastcu.settings) and reaches the running app. Keys go to the
Keychain (fastcu.keychain), never to the file and never back to the page (only a masked form). Checking a key runs on a worker
thread and pushes a new state.
"""
from __future__ import annotations

import os
import threading

from .. import keychain as K
from .. import settings as ST
from ..agent import ModelError
from ..agent.handoff import CLIENTS
from ..agent.handoff import KEYS as REASONING_KEYS

PANES = ("models", "accounts", "shortcuts")
ELEVENLABS = "elevenlabs"
KEY_NAMES = {**REASONING_KEYS, ELEVENLABS: K.ELEVENLABS_KEY}
# the one model of each: what is said about it in Settings
MODELS = {
    ST.VERCEL: {"model": "DeepSeek V4.1 Flash Ultrafast", "note": "Its host, Fireworks, says it keeps nothing.", "to": "Vercel and Fireworks"},
}
OPEN_TARGETS = {
    "elevenlabs-keys": "https://elevenlabs.io/app/developers/api-keys",
    "vercel-keys": "https://vercel.com/d?to=%2F%5Bteam%5D%2F%7E%2Fai-gateway%2Fapi-keys",
}


class Prefs:
    def __init__(self, push=None, path: str | None = None, env=None, handoff=None, engine=None, speech=None,
                 shell=None, store=None, run_async=None, version: str = ""):
        """push(state): hand a new state to the page. handoff: fastcu.agent.Handoff. speech: the ScribeRecognizer (None: no
        voice in this run). shell: the Mac shell (rebind, open_url, pause_shortcuts, close_settings, drag_settings). run_async(fn): starts fn on a worker. All may be None."""
        self.push_fn = push or (lambda s: None)
        self.path, self.env = path, os.environ if env is None else env
        self.handoff, self.engine, self.speech, self.shell = handoff, engine, speech, shell
        self.store, self.version = store, version
        self.run_async = run_async or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.tests: dict[str, dict] = {}            # account -> {"ok", "message", "busy"}
        self.flash: dict | None = None              # a one-off message for the page ({"kind", "text"})
        self.lock = threading.RLock()
        self.pane = PANES[0]

    def _key(self, account: str) -> tuple:
        return K.key(KEY_NAMES[account], self.env, self.store or K.store())

    def settings(self) -> ST.Settings:
        return ST.load(self.path, env=self.env)

    def push(self) -> None:
        self.push_fn(self.state())

    # -- the state the page draws
    def state(self) -> dict:
        with self.lock:
            values = dict(self.settings().values)
            keys = {}
            for a in KEY_NAMES:
                v, where = self._key(a)
                keys[a] = {"saved": bool(v), "masked": K.mask(v), "where": where}
            return {
                "pane": self.pane, "version": self.version, "settings": values, "keys": keys, "tests": dict(self.tests),
                "speech": self.speech.status() if self.speech is not None else None,
                "providers": [{"id": p, "name": CLIENTS[p].NAME, **MODELS[p]} for p in ST.PROVIDERS],
                "flash": self.flash,
            }

    # -- commands from the page
    def command(self, c: dict) -> None:
        fn = getattr(self, "_cmd_" + str(c.get("cmd")), None) if isinstance(c, dict) else None
        if fn is None:
            return
        with self.lock:
            self.flash = None
            try:
                fn(c)
            except (ST.SettingsError, K.SecretError, ValueError) as e:
                self.flash = {"kind": "error", "text": str(e)}
        self.push()

    def _cmd_ready(self, c):
        pass

    def _cmd_pane(self, c):
        if c.get("pane") in PANES:
            self.pane = c["pane"]

    def _write(self, changes: dict) -> None:
        ST.set_values(changes, self.path, self.env)
        values = self.settings().values
        if self.handoff is not None and any(k.startswith("handoff.") for k in changes):
            self.handoff.reconfigure(values)
        for k in ("ui.shortcut", "ui.hold", "ui.text"):
            if k in changes and self.shell is not None:
                why = self.shell.rebind(k, values[k])
                if why:
                    self.flash = {"kind": "error", "text": why}

    def _cmd_set(self, c):
        key, value = c.get("key"), c.get("value")
        if key in ("ui.shortcut", "ui.hold", "ui.text"):
            value = str(value or "").strip().lower() or "none"
            if value != "none":
                from .mac import parse_hold, parse_shortcut
                (parse_hold if key == "ui.hold" else parse_shortcut)(value)     # ValueError says why
            elif key != "ui.hold":
                raise ValueError(f"{'Listening' if key == 'ui.shortcut' else 'Text mode'} needs a shortcut.")
        elif key not in ("handoff.ask_first", "handoff.thinking"):
            raise ValueError(f"unknown setting {key!r}")
        with_it = {"handoff.provider": self.settings()["handoff.provider"]} if key == "handoff.thinking" else {}
        self._write({key: value, **with_it})

    def _cmd_provider(self, c):
        """Where the reasoning model is asked: "off", or one of ST.PROVIDERS."""
        p = c.get("provider")
        if p == "off":
            return self._write({"handoff.mode": ST.LOCAL})
        self._write({"handoff.mode": ST.ONLINE, "handoff.provider": p, "handoff.thinking": self.settings()["handoff.thinking"]})

    def _account(self, c) -> str:
        a = c.get("account")
        if a not in KEY_NAMES:
            raise ValueError(f"unknown account {a!r}")
        return a

    def _cmd_save_key(self, c):
        a, value = self._account(c), str(c.get("value") or "").strip()
        why = K.looks_like(KEY_NAMES[a], value)
        if why:
            raise ValueError(why)
        (self.store or K.store()).set(KEY_NAMES[a], value)
        self._key_changed(a)
        self._cmd_test(c)

    def _cmd_remove_key(self, c):
        a = self._account(c)
        (self.store or K.store()).delete(KEY_NAMES[a])
        self._key_changed(a)

    def _key_changed(self, account: str) -> None:
        self.tests.pop(account, None)
        if account == ELEVENLABS and self.speech is not None:
            self.speech.reload_key()
        elif self.handoff is not None:
            self.handoff.reconfigure(self.settings().values)

    def _cmd_test(self, c):
        """Check a key with one small request that costs nothing, on a worker."""
        a = self._account(c)
        self.tests[a] = {"busy": True, "ok": False, "message": "Checking…"}

        def run():
            ok, msg = test_connection(a, self._key(a)[0], self.settings().values)
            with self.lock:
                self.tests[a] = {"busy": False, "ok": ok, "message": msg}
            self.push()
        self.run_async(run)

    def _cmd_open(self, c):
        """The page where a key is made, in the browser."""
        if c.get("target") in OPEN_TARGETS and self.shell is not None:
            self.shell.open_url(OPEN_TARGETS[c["target"]])

    def _cmd_recording(self, c):
        """A shortcut is being recorded: OpenDive's own must not fire meanwhile."""
        if self.shell is not None:
            self.shell.pause_shortcuts(bool(c.get("on")))

    def _cmd_close(self, c):
        if self.shell is not None:
            self.shell.close_settings()

    def _cmd_drag(self, c):
        if self.shell is not None:
            self.shell.drag_settings()


def test_connection(account: str, key: str | None, values: dict) -> tuple[bool, str]:
    """(ok, message for the person)."""
    if not key:
        return False, "Add a key first."
    try:
        if account == ELEVENLABS:
            from ..live.scribe import check
            return check(key, values["speech.scribe_model"])
        CLIENTS[account](lambda: key).check()
        return True, "Connected."
    except ModelError as e:
        return False, str(e)[:1].upper() + str(e)[1:] + "."
    except Exception as e:                          # noqa: BLE001 - whatever it is, the row says it
        return False, f"It could not be checked: {type(e).__name__}."
