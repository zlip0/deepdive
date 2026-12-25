"""OpenDive Settings: its state and commands (fastcu/ui/prefs.py), the keys (fastcu/keychain.py), and the parts of the Mac
window that need no Mac (fastcu/ui/mac_settings.py). Nothing goes online and the real Keychain is never touched."""
import base64
import json
import os
import re

import pytest

from fastcu import keychain as K
from fastcu import settings as ST
from fastcu.agent import Handoff, ModelError
from fastcu.ui import mac_settings as MS
from fastcu.ui import prefs as P

DS_KEY = "sk-" + "a" * 28 + "WXYZ"
OAI = "sk-proj-" + "b" * 40 + "1234"


# ---------------------------------------------------------------- the keys

def test_keys_come_from_the_environment_first_and_are_only_ever_shown_masked(tmp_path):
    st = K.MemoryStore()
    assert K.key(K.VERCEL_KEY, {}, st) == (None, "")
    st.set(K.VERCEL_KEY, OAI)
    assert K.key(K.VERCEL_KEY, {}, st) == (OAI, "memory")
    assert K.key(K.VERCEL_KEY, {"AI_GATEWAY_API_KEY": "sk-env"}, st) == ("sk-env", "env")
    assert K.mask(OAI) == "sk-proj-…1234" and K.mask(DS_KEY) == "sk-…WXYZ" and K.mask("short") == "••••" and K.mask("") == ""
    fs = K.FileStore(str(tmp_path / "secrets.json"))
    fs.set(K.VERCEL_KEY, OAI)
    assert K.FileStore(str(tmp_path / "secrets.json")).get(K.VERCEL_KEY) == OAI
    assert oct(os.stat(tmp_path / "secrets.json").st_mode & 0o777) == "0o600"
    fs.delete(K.VERCEL_KEY)
    assert fs.get(K.VERCEL_KEY) is None


@pytest.mark.parametrize("name, value, why", [
    (K.VERCEL_KEY, OAI, ""), (K.VERCEL_KEY, DS_KEY, ""), (K.ELEVENLABS_KEY, "0123456789abcdef0123", ""),
    (K.VERCEL_KEY, "", "Paste a key first."), (K.VERCEL_KEY, "sk-has space" + "x" * 20, "A key has no spaces in it."),
    (K.VERCEL_KEY, "sk-ant-api03-" + "a" * 40, "That is an Anthropic key, which OpenDive doesn't use."),
    (K.ELEVENLABS_KEY, "abc", "That key looks too short.")])
def test_a_key_that_cant_be_one_is_said_before_it_is_saved(name, value, why):
    assert K.looks_like(name, value) == why


def test_the_keychain_value_goes_on_stdin_never_on_the_command_line():
    calls = []

    def run(args, stdin=None):
        calls.append((args, stdin))
        if args[0] == "find-generic-password":
            return (K.NOT_FOUND, "") if len(calls) == 1 else (0, stored[0] + "\n")
        return 0, ""
    stored = []
    kc = K.KeychainStore(run=run)
    assert kc.get(K.VERCEL_KEY) is None
    kc.set(K.VERCEL_KEY, DS_KEY)
    args, stdin = calls[-1]
    assert args == ["-i"] and DS_KEY not in " ".join(args)
    enc = stdin.split(" -w ")[1].strip()
    assert enc.startswith("b64:") and base64.b64decode(enc[4:]).decode() == DS_KEY
    assert kc.get(K.VERCEL_KEY) == DS_KEY                  # cached: no second read
    assert len(calls) == 2
    stored.append(enc)
    kc2 = K.KeychainStore(run=run)
    calls.clear()
    calls.append(None)                                      # not the first call: found
    assert kc2.get(K.VERCEL_KEY) == DS_KEY


# ---------------------------------------------------------------- the window's state and commands

class Shell:
    def __init__(self):
        self.opened, self.rebinds, self.paused, self.closed, self.why = [], [], [], 0, ""

    def open_url(self, url):
        self.opened.append(url)

    def rebind(self, key, value):
        self.rebinds.append((key, value))
        return self.why

    def pause_shortcuts(self, on):
        self.paused.append(on)

    def close_settings(self):
        self.closed += 1


@pytest.fixture
def prefs(tmp_path):
    st, path, pushed = K.MemoryStore(), str(tmp_path / "settings.toml"), []
    K.set_store(st)
    p = P.Prefs(push=pushed.append, path=path, env={}, handoff=Handoff(ST.load(path, env={}), env={}), shell=Shell(), store=st,
                run_async=lambda fn: fn(), version="test")
    p.pushed = pushed
    return p


def values(p):
    return ST.load(p.path, env={}).values


def test_the_window_has_three_tabs_and_no_key_in_its_state(prefs, monkeypatch):
    monkeypatch.setattr(P, "test_connection", lambda account, key, v: (True, "Connected."))
    s = prefs.state()
    assert P.PANES == ("models", "accounts", "shortcuts") and s["pane"] == "models" and s["version"] == "test"
    assert [p["id"] for p in s["providers"]] == ["vercel"] and all(p["model"] and p["note"] for p in s["providers"])
    assert set(s["keys"]) == {"vercel", "elevenlabs"}
    prefs.command({"cmd": "save_key", "account": "vercel", "value": "  " + OAI + "  "})
    s = prefs.pushed[-1]
    assert OAI not in json.dumps(prefs.pushed)
    assert s["keys"]["vercel"] == {"saved": True, "masked": "sk-proj-…1234", "where": "memory"} and s["tests"]["vercel"]["ok"]
    assert not os.path.exists(prefs.path)                            # a key is never in the settings file
    prefs.command({"cmd": "remove_key", "account": "vercel"})
    s = prefs.pushed[-1]
    assert not s["keys"]["vercel"]["saved"] and "vercel" not in s["tests"]
    prefs.command({"cmd": "save_key", "account": "vercel", "value": "sk-ant-" + "a" * 30})
    assert prefs.pushed[-1]["flash"]["kind"] == "error" and not prefs.pushed[-1]["keys"]["vercel"]["saved"]
    for bad in ({"cmd": "save_key", "account": "anthropic", "value": OAI}, {"cmd": "test"}):
        prefs.command(bad)
        assert "unknown account" in prefs.pushed[-1]["flash"]["text"]


def test_what_is_chosen_reaches_the_running_app(prefs):
    assert "Add your Vercel key" in prefs.handoff.available()[1]
    prefs.store.set(K.VERCEL_KEY, OAI)
    assert prefs.handoff.available()[0]
    prefs.command({"cmd": "provider", "provider": "off"})
    assert not prefs.handoff.on and values(prefs)["handoff.provider"] == "vercel"
    prefs.command({"cmd": "provider", "provider": "vercel"})
    assert prefs.handoff.on and prefs.handoff.name() == "Vercel"
    for key, value in (("handoff.ask_first", True), ("handoff.thinking", "high")):
        prefs.command({"cmd": "set", "key": key, "value": value})
        assert prefs.handoff.values[key] == values(prefs)[key] == value
    for bad in ({"cmd": "provider", "provider": "openai"}, {"cmd": "provider", "provider": "venice"}, {"cmd": "set", "key": "actions.use_jev", "value": True}, {"cmd": "set", "key": "ui.mode", "value": "show"},
                {"cmd": "set", "key": "handoff.thinking", "value": "lots"}):
        before = values(prefs)
        prefs.command(bad)
        assert prefs.pushed[-1]["flash"]["kind"] == "error" and values(prefs) == before


@pytest.mark.parametrize("command,want", [({"cmd": "set", "key": "handoff.thinking", "value": "high"}, ("vercel", "high")),
                                          ({"cmd": "provider", "provider": "vercel"}, ("vercel", "low"))])
def test_a_choice_over_an_old_file_counts_from_then_on(prefs, command, want):
    with open(prefs.path, "w") as f:
        f.write('[handoff]\nprovider = "deepseek"\nmodel = "deepseek-flash"\nthinking = "off"\n')
    prefs.command(command)
    assert (values(prefs)["handoff.provider"], values(prefs)["handoff.thinking"]) == want


def test_shortcuts_are_checked_bound_at_once_and_paused_while_one_is_recorded(prefs):
    prefs.command({"cmd": "recording", "on": True})
    prefs.command({"cmd": "set", "key": "ui.shortcut", "value": "cmd-shift-l"})
    prefs.command({"cmd": "set", "key": "ui.hold", "value": "none"})
    assert prefs.shell.paused == [True] and prefs.shell.rebinds == [("ui.shortcut", "cmd-shift-l"), ("ui.hold", "none")]
    s = prefs.pushed[-1]["settings"]
    assert (s["ui.shortcut"], s["ui.hold"]) == ("cmd-shift-l", "none")
    for value, why in (("none", "Listening needs a shortcut."), ("ctrl-opt-qq", "cannot use"), ("space", "cannot use")):
        prefs.command({"cmd": "set", "key": "ui.shortcut", "value": value})
        assert why in prefs.pushed[-1]["flash"]["text"] and values(prefs)["ui.shortcut"] == "cmd-shift-l"
    prefs.shell.why = "macOS would not take it."
    prefs.command({"cmd": "set", "key": "ui.text", "value": "cmd-shift-k"})
    assert values(prefs)["ui.text"] == "cmd-shift-k" and prefs.shell.rebinds[-1] == ("ui.text", "cmd-shift-k")
    prefs.command({"cmd": "set", "key": "ui.text", "value": ""})
    assert "Text mode needs a shortcut" in prefs.pushed[-1]["flash"]["text"]
    prefs.command({"cmd": "set", "key": "ui.shortcut", "value": "cmd-shift-m"})
    assert prefs.pushed[-1]["flash"]["text"] == "macOS would not take it."


def test_only_known_links_open_and_other_messages_do_nothing(prefs):
    prefs.command({"cmd": "open", "target": "elevenlabs-keys"})
    prefs.command({"cmd": "open", "target": "https://evil.example"})
    prefs.command({"cmd": "pane", "pane": "privacy"})
    prefs.command({"cmd": "welcomed"}), prefs.command("x"), prefs.command({"cmd": "close"})
    assert prefs.shell.opened == ["https://elevenlabs.io/app/developers/api-keys"] and prefs.pane == "models" and prefs.shell.closed == 1


def test_checking_a_key(monkeypatch):
    v = {k: d for k, (d, *_) in ST.SCHEMA.items()}
    assert P.test_connection("vercel", None, v) == (False, "Add a key first.")
    for account in ST.PROVIDERS:
        for no, want in ((None, (True, "Connected.")), (ModelError("the key was refused"), (False, "The key was refused.")),
                         (RuntimeError(OAI), (False, "It could not be checked: RuntimeError."))):
            def check(self, no=no):
                if no:
                    raise no
            monkeypatch.setitem(P.CLIENTS, account, type("C", (), {"__init__": lambda self, key: None, "check": check}))
            assert P.test_connection(account, OAI, v) == want


# ---------------------------------------------------------------- the Mac window

def test_the_window_hands_the_page_plain_json_and_follows_the_double_click_setting():
    js = MS.update_js({"a": "line\u2028sep", "b": "</script>"})
    start = "window.opendive && window.opendive.update("
    assert js.startswith(start) and js.isascii() and json.loads(js[len(start):-2]) == {"a": "line\u2028sep", "b": "</script>"}
    assert [MS.double_click_action(p) for p in (None, "Maximize", "Fill", "Minimize", "None")] == ["zoom", "zoom", "zoom", "minimize", "none"]


def test_the_page_is_reloaded_when_its_files_changed(tmp_path):
    assert MS.page_mtime(str(tmp_path / "missing")) == 0.0
    f = tmp_path / "settings.css"
    f.write_text("a")
    for t in (100, 200):
        os.utime(f, (t, t))
        assert MS.page_mtime(str(tmp_path)) == t


def test_the_page_and_its_commands_fit_together():
    """Every command the page sends is one Prefs has, every link it opens is known, and nothing of the page is missing."""
    js = open(os.path.join(MS.SETTINGS_DIR, "settings.js"), encoding="utf-8").read()
    sent = set(re.findall(r'cmd: "(\w+)"', js))
    assert sent and all(hasattr(P.Prefs, "_cmd_" + c) for c in sent), sent
    assert {f"{a}-keys" for a in re.findall(r'\{ id: "(\w+)", name:', js)} == set(P.OPEN_TARGETS)
    html = open(os.path.join(MS.SETTINGS_DIR, "index.html"), encoding="utf-8").read()
    for f in re.findall(r'(?:src|href)="([^"#]+)"', html) + re.findall(r'src="([\w.-]+\.png)"', js):
        assert os.path.isfile(os.path.join(MS.SETTINGS_DIR, f)), f
    assert f"height: {MS.DRAG_H}px" in open(os.path.join(MS.SETTINGS_DIR, "settings.css"), encoding="utf-8").read()
    for gone in ("memory", "privacy", "anthropic", "openai", "compare", "parakeet", "type_shortcut", "jev", "typesafe", "venice"):
        assert gone not in js.lower(), gone
