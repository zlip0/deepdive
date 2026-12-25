"""The capsule, the bubble, the card, the ring and Settings, run in the web view the app uses (page_host.py). Time is the test's own
(fastcu.tick), so nothing waits. Only on a Mac."""
import json
import os
import subprocess
import sys

import pytest

from fastcu import keychain as K
from fastcu import settings as ST
from fastcu.agent import Handoff
from fastcu.ui import events as E
from fastcu.ui import prefs as P

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs WebKit")
HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(os.path.dirname(HERE), "fastcu", "ui")

HUD_START = "window.sent = []; window.fastcu = { noAutoClock: true, bridge: function (c) { sent.push(c); } };"
HUD_HELP = """
var T = 0, $ = function (s) { return document.querySelector(s); };
function go(ms) { T += ms; fastcu.tick(T); }
function has(s, c) { return $(s).classList.contains(c); }
function key(k) { document.dispatchEvent(new KeyboardEvent("keydown", { key: k })); }
function cmds() { return sent.filter(function (c) { return c.cmd !== "layout" && c.cmd !== "ready"; }); }
function up() { return $(".fc-hud").getAttribute("data-visible") === "true"; }
function bubble() { return has(".fc-bubble-wrap", "open") ? $(".fc-bubble").textContent : null; }
function line() { return $(".fc-cap").getAttribute("data-line"); }
function msg() { return line() === "message" ? $(".fc-msg").textContent : null; }
"""
SET_START = """window.sent = [];
Object.defineProperty(window, "webkit", { value: { messageHandlers: { opendive: { postMessage: function (c) { sent.push(c); } } } } });"""
SET_HELP = """
var $ = function (s) { return document.querySelector(s); }, app = function () { return $("#app").textContent; };
function click(s) { var n = $(s); if (!n) throw new Error("no " + s); n.click(); }
function cmds() { return sent.filter(function (c) { return c.cmd !== "ready"; }); }
"""


def ev(type_, **kw):
    return "fastcu.onEvent(" + json.dumps(E.event(type_, 0, **kw)) + ");"


HELLO = ev("hello", mode="act", voice=True)
LISTEN = ev("state", state="listening", prev="idle")
IDLE = ev("state", state="idle", prev="listening")
STOPPED = ev("state", state="stopped", prev="thinking")
ANSWER = ev("reply", kind="answer", text="It is due on 3 March.", sub="")
QUESTION = ev("reply", kind="question", text="To whom?", sub="")
CARD = ev("confirm", id=4, what="Empty the Trash?", reason="This may be hard to undo.")
START, END = ev("command", phase="start", utterance="", stopped=False), ev("command", phase="end", utterance="x", stopped=False)


def words(s):
    return "".join(ev("word", i=i, text=w, revised=False) for i, w in enumerate(s.split()))


def state(saved=(), **changes):
    """What Prefs really sends, with these keys saved."""
    st = K.MemoryStore()
    for a in saved:
        st.set(P.KEY_NAMES[a], "sk-" + "a" * 30 + "WXYZ")
    values = {**ST.load(None, env={"FASTCU_SETTINGS": "/nonexistent/s.toml"}).values}
    p = P.Prefs(push=lambda s: None, path="/nonexistent/s.toml", env={}, handoff=Handoff(values, env={}), store=st, version="0.1.0")
    s = p.state()
    s["pane"] = changes.pop("pane", "models")
    s["settings"].update(changes)
    return "opendive.update(" + json.dumps(s) + ");"


TEXT = HELLO + ev("typing", on=True)
WRITE = "var box = $('.fc-input'); function write(s) { box.value = s; box.dispatchEvent(new Event('input')); }"

CHECKS = {
    # -- text mode
    "a text box that stays, with stop beside it": (
        "hud", TEXT + "go(60000); var b = $('.fc-input'), s = getComputedStyle($('.fc-stop'));"
        "return [up(), b.placeholder, document.activeElement === b, s.position, getComputedStyle($('.fc-line')).display];",
        [True, "Tell OpenDive what to do", True, "static", "none"]),
    "return sends what is written": (
        "hud", TEXT + WRITE + "key('Enter'); write('o'); write('open notes'); key('Enter'); key('Enter'); return [cmds(), box.value];",
        [[{"v": 1, "cmd": "draft"}, {"v": 1, "cmd": "say", "text": "open notes"}], ""]),
    "shift-return is a new line, and the box grows with it": (
        "hud", TEXT + WRITE + "var h = $('.fc-cap').offsetHeight; write('a'); var one = $('.fc-cap').offsetHeight; write('a\\nb\\nc');"
        "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true })); var three = $('.fc-cap').offsetHeight;"
        "write(Array(40).join('x\\n')); var most = $('.fc-cap').offsetHeight; key('Enter'); return [h, one, three, most, $('.fc-cap').offsetHeight, cmds().length];",
        [52, 52, 100, 148, 52, 2]),
    "nothing written is cut off when the model's name comes beside it": (
        "hud", TEXT + WRITE + "write('Then archive it, and open the calendar on Thursday so I can check'); var a = box.offsetHeight;"
        + ev("agent", phase="start", label="DeepSeek", text="", status=None) + "return [a, box.offsetHeight > a, box.scrollHeight <= box.offsetHeight];", [76, True, True]),
    "what it does is told in the empty box": (
        "hud", TEXT + ev("agent", phase="plan", label="DeepSeek", text="Opening the email", status=None) + "var a = $('.fc-input').placeholder;"
        + ev("result", action=2, status="failed", label="Couldn’t open Notes", why="it is not there") + "return [a, $('.fc-input').placeholder];",
        ["Opening the email", "Couldn’t open Notes: it is not there"]),
    "escape leaves the box and keeps what is written; it never ends text mode": (
        "hud", TEXT + WRITE + "write('half'); sent.length = 0; key('Escape'); go(100); key('Escape'); return [cmds(), box.value];", [[{"v": 1, "cmd": "leave"}] * 2, "half"]),
    "a card in text mode: return, escape, or a written answer": (
        "hud", TEXT + WRITE + CARD + "key('Enter'); var a = cmds().length; go(400); write('wait'); key('Enter'); key('Enter'); return [a, cmds().slice(1)];",
        [0, [{"v": 1, "cmd": "say", "text": "wait"}, {"v": 1, "cmd": "confirm", "id": 4, "answer": "yes"}]]),
    "stop ends text mode": (
        "hud", TEXT + WRITE + "write('half'); sent.length = 0; $('.fc-stop').click();" + ev("typing", on=False) + "var a = box.value; go(400); return [cmds(), a, up()];",
        [[{"v": 1, "cmd": "stop"}], "", False]),
    # -- the capsule and the bubble
    "nothing at rest": ("hud", HELLO + "return [up(), bubble(), sent[0].cmd];", [False, None, "ready"]),
    "words as they are heard": ("hud", HELLO + LISTEN + "var a = [up(), line()];" + START + words("open notes")
                                + "return a.concat(line(), $('.fc-words').textContent);", [True, "placeholder", "caption", "opennotes"]),
    "it goes when it is over": ("hud", HELLO + LISTEN + START + words("open notes") + END + IDLE + "go(400); return [up(), bubble()];", [False, None]),
    "an answer stays to be read, then goes": (
        "hud", HELLO + ANSWER + "var a = bubble(); go(3000); var b = bubble(); go(1500); return [a, b, bubble(), up()];",
        ["It is due on 3 March."] * 2 + [None, False]),
    "a long answer stays longer": ("hud", HELLO + ev("reply", kind="answer", text="word " * 40, sub="") + "go(12000); return bubble() !== null;", True),
    "a question stays until it is answered": (
        "hud", HELLO + QUESTION + "go(60000); var a = bubble();" + START + words("sam") + "var b = bubble();"
        + ev("reply", kind="question", text="", sub="") + "return [a, b, bubble()];", ["To whom?", "To whom?", None]),
    "an answer goes when the next command starts": ("hud", HELLO + ANSWER + START + "return bubble();", None),
    "a click puts the bubble away": ("hud", HELLO + QUESTION + "$('.fc-bubble').click(); return bubble();", None),
    "what is said is text, never a page": (
        "hud", HELLO + ev("reply", kind="answer", text="<img src=x onerror=sent.push(1)><b>hi</b>", sub="")
        + "return [$('.fc-bubble').querySelectorAll('img, b').length, bubble()];", [0, "<img src=x onerror=sent.push(1)><b>hi</b>"]),
    "a problem has its reason": ("hud", HELLO + ev("reply", kind="problem", text="Vercel can't be used.", sub="Its key was refused.")
                                 + "return [$('.fc-bubble').dataset.kind, $('.fc-bubble .sub').textContent];", ["problem", "Its key was refused."]),
    "an error is shown once": ("hud", HELLO + ev("error", where="engine", message="boom") + "var a = bubble(); $('.fc-bubble').click();"
                               + ev("error", where="engine", message="boom") + "return [a, bubble()];", ["Something went wrong.boom", None]),
    # -- the card
    "a card is not answered by a key already on its way": (
        "hud", HELLO + CARD + "go(100); key('Enter'); var a = cmds().length; go(300); key('Enter'); key('Enter'); return [a, cmds()];",
        [0, [{"v": 1, "cmd": "confirm", "id": 4, "answer": "yes"}]]),
    "time never answers a card": ("hud", HELLO + CARD + "go(600000); return [cmds(), has('.fc-card-wrap', 'open')];", [[], True]),
    "escape says no at once": ("hud", HELLO + CARD + "key('Escape'); return cmds();", [{"v": 1, "cmd": "confirm", "id": 4, "answer": "no"}]),
    "a card says which keys answer it": ("hud", HELLO + CARD + "return document.querySelectorAll('.fc-card-wrap kbd').length;", 2),
    "an answered card goes": ("hud", HELLO + CARD + ev("confirm_result", id=4, answer="no") + "go(400); return has('.fc-card-wrap', 'open');", False),
    # -- stop
    "stop clears everything and says so": (
        "hud", HELLO + LISTEN + START + words("open notes") + QUESTION + CARD + STOPPED
        + "return [msg(), bubble(), has('.fc-card-wrap', 'open'), $('.fc-words').textContent];", ["Stopped", None, False, ""]),
    "the stop button and escape twice": (
        "hud", HELLO + LISTEN + "$('.fc-stop').click(); key('Escape'); go(100); key('Escape'); return cmds();", [{"v": 1, "cmd": "stop"}] * 2),
    # -- results and the reasoning model
    "a result that worked is not told, one that failed is": (
        "hud", HELLO + LISTEN + ev("action", id=1, kind="app", label="Open Notes", rect=None, mode="act")
        + ev("result", action=1, status="done", label="Opened Notes", why="", ms=5) + "var a = msg();"
        + ev("result", action=2, status="failed", label="Couldn’t open Notes", why="", ms=5) + "return [a, msg()];", [None, "Couldn’t open Notes"]),
    "the reasoning model's steps": (
        "hud", HELLO + LISTEN + ev("agent", phase="start", label="DeepSeek", text="", status=None) + "var a = [msg(), $('.fc-tag').textContent];"
        + ev("agent", phase="plan", label="DeepSeek", text="Opening the email", status=None) + "a.push(msg());"
        + ev("agent", phase="end", label="DeepSeek", text="", status="done") + "return a.concat(msg(), $('.fc-tag').hidden);",
        ["Looking at the screen", "DeepSeek", "Opening the email", "Done", True]),
    # -- the shell is told what is drawn
    "the shell hears the size": (
        "hud", HELLO + "sent.length = 0;" + LISTEN + "var a = sent[sent.length - 1]; sent.length = 0;" + IDLE + "go(1000);"
        "var b = sent[sent.length - 1]; return [a.cmd, a.visible, a.surfaces.length, a.height > 20, b.visible];", ["layout", True, 1, True, False]),
    "the ring's page starts": ("ring", HELLO + ev("action", id=1, kind="click", label="Click: Back", rect=[10, 10, 50, 20], mode="show")
                               + "return typeof fastcu.onEvent;", "function"),
    # -- Settings
    "three tabs and what is missing": (
        "settings", state() + "return [[].map.call(document.querySelectorAll('[data-pane]'), function (n) { return n.textContent; }),"
        " $('.sidebar-foot').textContent];", [["Models", "Accounts", "Shortcuts"], "No key yet: Scribe, Vercel"]),
    "all keys there": ("settings", state(("elevenlabs", "vercel")) + "return $('.sidebar-foot').textContent;",
                       "Online: Scribe, Vercel"),
    "switching it off, and how much it thinks": (
        "settings", state(("vercel",)) + "click('[data-sheet=reasoning]'); var s = $('[data-pick=provider]'), t = $('[data-pick=\"handoff.thinking\"]');"
        "var a = [[].map.call(s.options, function (o) { return o.value; }).join(), s.value, t.value];"
        "s.value = 'off'; s.dispatchEvent(new Event('change', { bubbles: true }));"
        "t.value = 'high'; t.dispatchEvent(new Event('change', { bubbles: true })); return a.concat(cmds());",
        ["off,vercel", "vercel", "low", {"cmd": "provider", "provider": "off"}, {"cmd": "set", "key": "handoff.thinking", "value": "high"}]),
    "one model does it all": (
        "settings", state() + "return [document.querySelectorAll('.job').length, document.querySelectorAll('[data-sheet]').length, /jev|typesafe|venice/i.test(app())];", [2, 2, False]),
    "saving a key": (
        "settings", state(pane="accounts") + "click('[data-add=vercel]'); var f = $('#key-vercel'); f.value = ' sk-typed ';"
        "f.dispatchEvent(new Event('input', { bubbles: true })); click('[data-save=vercel]'); return [f.type, cmds()];",
        ["password", [{"cmd": "save_key", "account": "vercel", "value": "sk-typed"}]]),
    "recording a shortcut": (
        "settings", state(pane="shortcuts") + "click('[data-record]'); function k(o) { document.dispatchEvent(new KeyboardEvent('keydown', o)); }"
        "k({ key: 'l', code: 'KeyL' }); k({ key: 'l', code: 'KeyL', metaKey: true, shiftKey: true }); click('[data-switch=\"ui.hold\"]'); return cmds();",
        [{"cmd": "recording", "on": True}, {"cmd": "recording", "on": False}, {"cmd": "set", "key": "ui.shortcut", "value": "cmd-shift-l"},
         {"cmd": "set", "key": "ui.hold", "value": "none"}]),
    "each sheet says what is sent": (
        "settings", state() + "return ['speech', 'reasoning'].map(function (s) { click('[data-sheet=' + s + ']');"
        "var t = $('.sheet-note').textContent; click('[data-sheet-done]'); return / (go|goes) to /.test(t); });", [True] * 2),
}
FILES = {"hud": ("hud/index.html", HUD_START, HUD_HELP), "ring": ("hud/ring.html", HUD_START, ""), "settings": ("settings/index.html", SET_START, SET_HELP)}


def host(checks):
    """[(page, script, picture path or None, dark)] -> what each script returned."""
    body = {"checks": [[os.path.join(UI, FILES[p][0]), FILES[p][1], FILES[p][2] + js, pic, dark] for p, js, pic, dark in checks]}
    r = subprocess.run([sys.executable, os.path.join(HERE, "page_host.py")], input=json.dumps(body), capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def results():
    pytest.importorskip("WebKit")
    return dict(zip(CHECKS, host([(page, "return JSON.stringify((function () {" + js + "})());", None, False) for page, js, _ in CHECKS.values()])))


@pytest.mark.parametrize("name", CHECKS)
def test_page(results, name):
    r = results[name]
    assert "error" not in r, r["error"]
    got = json.loads(r["ok"]) if r["ok"] is not None else None
    assert got == CHECKS[name][2]
