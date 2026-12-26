"""The orb, the text box, the bubble, the card and Settings, run in the web view the app uses (page_host.py). Time is the test's own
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
function lvl() { return parseFloat($(".fc-cap").style.getPropertyValue("--lvl") || 0); }
function layout() { return sent.filter(function (c) { return c.cmd === "layout"; }).pop(); }
"""
SET_START = """window.sent = [];
Object.defineProperty(window, "webkit", { value: { messageHandlers: { deepdive: { postMessage: function (c) { sent.push(c); } } } } });"""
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
    return "deepdive.update(" + json.dumps(s) + ");"


TEXT = HELLO + ev("typing", on=True)
WRITE = "var box = $('.fc-input'); function write(s) { box.value = s; box.dispatchEvent(new Event('input')); }"

CHECKS = {
    # -- text mode
    "a text box that stays, with stop beside it": (
        "hud", TEXT + "go(60000); var b = $('.fc-input'), s = getComputedStyle($('.fc-stop'));"
        "return [up(), b.placeholder, document.activeElement === b, s.display, getComputedStyle($('.fc-orb')).display, $('.fc-cap').offsetWidth, layout().touch];",
        [True, "Tell DeepDive what to do", True, "grid", "none", 320, True]),
    "return sends what is written": (
        "hud", TEXT + WRITE + "key('Enter'); write('o'); write('open notes'); key('Enter'); key('Enter'); return [cmds(), box.value];",
        [[{"v": 1, "cmd": "draft"}, {"v": 1, "cmd": "say", "text": "open notes"}], ""]),
    "shift-return is a new line, and the box grows with it": (
        "hud", TEXT + WRITE + "var h = $('.fc-cap').offsetHeight; write('a'); var one = $('.fc-cap').offsetHeight; write('a\\nb\\nc');"
        "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true })); var three = $('.fc-cap').offsetHeight;"
        "write(Array(40).join('x\\n')); var most = $('.fc-cap').offsetHeight; key('Enter'); return [h, one, three, most, $('.fc-cap').offsetHeight, cmds().length];",
        [38, 38, 78, 118, 38, 2]),
    "what it does is never told, only that it could not": (
        "hud", TEXT + ev("agent", phase="start", label="DeepSeek", text="", status=None) + ev("agent", phase="plan", label="DeepSeek", text="Opening the email", status=None)
        + ev("note", text="hello", sub="Taking that into account") + ev("result", action=2, status="failed", label="Couldn’t open Notes", why="it is not there")
        + ev("agent", phase="end", label="DeepSeek", text="", status="done") + "var a = [$('.fc-input').placeholder, bubble(), $('.fc-hud').textContent.trim()];"
        + ev("reply", kind="problem", text="I got stuck.", sub="") + "return a.concat(bubble());", ["Tell DeepDive what to do", None, "", "I got stuck."]),
    "escape leaves the box and keeps what is written; it never ends text mode": (
        "hud", TEXT + WRITE + "write('half'); sent.length = 0; key('Escape'); go(100); key('Escape'); return [cmds(), box.value];", [[{"v": 1, "cmd": "leave"}] * 2, "half"]),
    "a card in text mode: return, escape, or a written answer": (
        "hud", TEXT + WRITE + CARD + "key('Enter'); var a = cmds().length; go(400); write('wait'); key('Enter'); key('Enter'); return [a, cmds().slice(1)];",
        [0, [{"v": 1, "cmd": "say", "text": "wait"}, {"v": 1, "cmd": "confirm", "id": 4, "answer": "yes"}]]),
    "stop ends text mode": (
        "hud", TEXT + WRITE + "write('half'); sent.length = 0; $('.fc-stop').click();" + ev("typing", on=False) + "var a = box.value; go(400); return [cmds(), a, up()];",
        [[{"v": 1, "cmd": "stop"}], "", False]),
    # -- the orb and the bubble
    "nothing at rest": ("hud", HELLO + "return [up(), bubble(), sent[0].cmd];", [False, None, "ready"]),
    "an orb without a word, which clicks go through": (
        "hud", HELLO + LISTEN + START + words("open notes") + "var o = $('.fc-orb'); return [up(), o.offsetWidth, $('.fc-hud').textContent.trim(), layout().touch, layout().surfaces];",
        [True, 44, "", False, []]),
    "it glows with the sound, and is still without": (
        "hud", HELLO + LISTEN + "var a = lvl();" + ev("level", level=0.9) + "var b = lvl(); " + ev("level", level=0.1) + "var c = lvl(); go(800); return [a, b > 0.5, c < b, lvl()];",
        [0, True, True, 0]),
    "the orb is drawn, and moves only while it is on screen": (
        "hud", HELLO + "var o = fastcu.hud.orb, a = o.on;" + LISTEN + "var b = o.on, c = $('.fc-orb canvas'), w = [c.offsetWidth, c.offsetLeft, c.offsetTop];" + ev("typing", on=True) + "var d = o.on;"
        + ev("typing", on=False) + "var e = o.on;" + IDLE + "go(400); return [has('.fc-orb', 'live'), a, b, d, e, o.on, w];", [True, False, True, False, True, False, [100, -28, -28]]),
    "a room's hum leaves the orb calm; a burst of sound swells it and sends one ripple": (
        "hud", HELLO + LISTEN + "var o = fastcu.hud.orb; function run(x, n) { o.level(x); for (var i = 0; i < n; i++) o.step(16); }"
        "function waves() { return o.ripples.filter(function (r) { return r < 1; }).length; }"
        "run(0.1, 60); var a = [o.now, waves()], f = o.flow; run(0.7, 20); var b = [o.now > 0.9, waves(), o.flow - f > 0.8]; run(0, 200); return [a, b, o.now, waves()];",
        [[0, 0], [True, 1, True], 0, 0]),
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
    "stop clears everything and it goes": (
        "hud", HELLO + LISTEN + START + words("open notes") + QUESTION + CARD + STOPPED + "go(400); return [up(), bubble(), has('.fc-card-wrap', 'open')];", [False, None, False]),
    "the stop button and escape twice": (
        "hud", TEXT + "$('.fc-stop').click();" + ev("typing", on=False) + "key('Escape'); go(100); key('Escape'); return cmds();", [{"v": 1, "cmd": "stop"}] * 2),
    # -- the shell is told what is drawn
    "the shell hears the size": (
        "hud", TEXT + "var a = layout(); sent.length = 0;" + ev("typing", on=False) + IDLE + "go(1000);"
        "var b = sent[sent.length - 1]; return [a.cmd, a.visible, a.surfaces.length, a.height > 20, b.visible];", ["layout", True, 1, True, False]),
    "a click draws nothing on the screen": (
        "hud", HELLO + ev("action", id=1, kind="click", label="Click: Back", rect=[10, 10, 50, 20], mode="act")
        + ev("result", action=1, status="done", label="Clicked Back", why="") + "return [up(), bubble()];", [False, None]),
    "show me says what it would do, also for a click": (
        "hud", HELLO + ev("action", id=1, kind="click", label="Click: Back", rect=[10, 10, 50, 20], mode="show")
        + ev("result", action=1, status="dry_run", label="Would click Back", why="") + "return bubble();", "Would click Back"),
    # -- Settings
    "two tabs and what is missing": (
        "settings", state() + "return [[].map.call(document.querySelectorAll('[data-pane]'), function (n) { return n.textContent; }),"
        " $('.sidebar-foot').textContent];", [["Models", "Accounts"], "No key yet: Scribe, Vercel"]),
    "all keys there": ("settings", state(("elevenlabs", "vercel")) + "return $('.sidebar-foot').textContent;",
                       "Online: Scribe, Vercel"),
    "switching it off, and how much it thinks": (
        "settings", state(("vercel",)) + "click('[data-sheet=reasoning]'); var s = $('[data-pick=provider]'), t = $('[data-pick=\"handoff.thinking\"]');"
        "var a = [[].map.call(s.options, function (o) { return o.value; }).join(), s.value, t.value];"
        "s.value = 'off'; s.dispatchEvent(new Event('change', { bubbles: true }));"
        "t.value = 'high'; t.dispatchEvent(new Event('change', { bubbles: true })); return a.concat(cmds());",
        ["off,vercel,fireworks", "vercel", "low", {"cmd": "provider", "provider": "off"}, {"cmd": "set", "key": "handoff.thinking", "value": "high"}]),
    "Fireworks chosen, without its key and with it": (
        "settings", state(("elevenlabs", "vercel"), **{"handoff.provider": "fireworks"}) + "var a = [$('.sidebar-foot').textContent, /Needs a Fireworks key/.test(app())];"
        + state(("elevenlabs", "fireworks"), **{"handoff.provider": "fireworks"}) + "click('[data-sheet=reasoning]'); var n = $('.sheet-note').textContent;"
        "return a.concat($('.sidebar-foot').textContent, /this goes to Fireworks:/.test(n), /Vercel/.test(n));",
        ["No key yet: Fireworks", True, "Online: Scribe, Fireworks", True, False]),
    "one model does it all": (
        "settings", state() + "return [document.querySelectorAll('.job').length, document.querySelectorAll('[data-sheet]').length, /jev|typesafe|venice/i.test(app())];", [2, 2, False]),
    "a row for each key": ("settings", state(pane="accounts") + "return [].map.call(document.querySelectorAll('[data-add]'), function (n) { return n.dataset.add; });",
                           ["vercel", "fireworks", "elevenlabs"]),
    "saving a key": (
        "settings", state(pane="accounts") + "click('[data-add=vercel]'); var f = $('#key-vercel'); f.value = ' sk-typed ';"
        "f.dispatchEvent(new Event('input', { bubbles: true })); click('[data-save=vercel]'); return [f.type, cmds()];",
        ["password", [{"cmd": "save_key", "account": "vercel", "value": "sk-typed"}]]),
    "each sheet says what is sent": (
        "settings", state() + "return ['speech', 'reasoning'].map(function (s) { click('[data-sheet=' + s + ']');"
        "var t = $('.sheet-note').textContent; click('[data-sheet-done]'); return / (go|goes) to /.test(t); });", [True] * 2),
}
FILES = {"hud": ("hud/index.html", HUD_START, HUD_HELP), "settings": ("settings/index.html", SET_START, SET_HELP)}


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
