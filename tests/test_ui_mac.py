"""fastcu/ui/mac.py without a screen: the shortcuts (Carbon is a fake), Escape twice, own input, key focus, the page queue,
coordinates for several displays, the panel, hold to talk; and the stop that takes effect at once (fastcu/ui/engine.py)."""
import json
import os
import queue
import re
import sys
import time

import pytest

import fastcu.live.macos as MO
import fastcu.ui.mac as M
from fastcu.live import hands as H
from fastcu.live.macos import SYNTHETIC_MARK, MacOps, PostedEvents
from fastcu.ui import events as E
from fastcu.ui.engine import GatedHands, GatedOps, Stopped, StopGate
from fastcu.ui.labels import STOPPED


# ---------------------------------------------------------------- the shortcut

def test_shortcut_parsing_and_carbon_modifiers():
    code, flags = M.parse_shortcut("ctrl-opt-space")
    assert (code, flags) == (49, M.FLAG_CTRL | M.FLAG_OPT)
    assert M.carbon_modifiers(flags) == M.CARBON_CTRL | M.CARBON_OPT == 4096 | 2048
    assert M.carbon_modifiers(M.parse_shortcut("cmd+shift+k")[1]) == 256 | 512
    assert M.shortcut_label("cmd-shift-space") == "⌘⇧Space"
    for bad in ("space", "ctrl-hyper-space", "ctrl-opt-nokey"):
        with pytest.raises(ValueError):
            M.parse_shortcut(bad)
    assert M.shortcut_command("idle", False) == "listen"
    assert M.shortcut_command("stopped", False) == "listen"
    assert M.shortcut_command("idle", True) == "stop"
    assert M.shortcut_command("acting", False) == "stop"
    g = M.ShortcutGate(0.3)
    assert g.accept(10.0) and not g.accept(10.1) and g.accept(10.5)
    # the shortcut as the menu shows it next to its item (display only)
    assert M.menu_key("ctrl-opt-space") == (" ", M.FLAG_CTRL | M.FLAG_OPT)
    assert M.menu_key("cmd+shift+k") == ("k", M.FLAG_CMD | M.FLAG_SHIFT)
    assert M.menu_key("") is None and M.menu_key("cmd-f5") is None and M.menu_key("ctrl-nokey") is None


class FakeCarbon:
    """The six HIToolbox calls, recording what they get; `fail` = {function name: OSStatus}."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail or {}
        self.handler = None
        self.event_id = (M.HOTKEY_SIGNATURE, 1)

    def GetApplicationEventTarget(self):
        self.calls.append("target")
        return 1234

    def InstallEventHandler(self, target, handler, n, spec, user, out):
        self.calls.append(("install", target, n, spec.contents.eventClass, spec.contents.eventKind))
        self.handler = handler
        out.contents.value = 77
        return self.fail.get("InstallEventHandler", 0)

    def RemoveEventHandler(self, ref):
        self.calls.append(("remove", ref.value))
        return 0

    def RegisterEventHotKey(self, code, mods, hkid, target, options, out):
        self.calls.append(("register", code, mods, hkid.signature, hkid.id, target, options))
        out.contents.value = 88
        return self.fail.get("RegisterEventHotKey", 0)

    def UnregisterEventHotKey(self, ref):
        self.calls.append(("unregister", ref.value))
        return 0

    def GetEventParameter(self, event, name, typ, actual, size, actual_size, out):
        assert (name, typ, size) == (M.K_EVENT_PARAM_DIRECT_OBJECT, M.TYPE_EVENT_HOTKEY_ID, 8)
        out.contents.signature, out.contents.id = self.event_id
        return 0


def test_carbon_hot_key_registers_dispatches_and_unregisters():
    lib, fired = FakeCarbon(), []
    code, flags = M.parse_shortcut("ctrl-opt-space")
    hk = M.CarbonHotKey(code, flags, lambda: fired.append(1), lib=lib)
    assert hk.register() == 0 and hk.registered
    assert lib.calls[:3] == ["target", ("install", 1234, 1, M.K_EVENT_CLASS_KEYBOARD, M.K_EVENT_HOTKEY_PRESSED),
                             ("register", 49, 4096 | 2048, 0x66637531, 1, 1234, 0)]
    # the system calls the C function pointer: through ctypes, as Carbon would
    assert lib.handler(None, None, None) == 0 and fired == [1]
    lib.event_id = (M.HOTKEY_SIGNATURE, 2)                 # another hot key of this process (the type shortcut):
    assert lib.handler(None, None, None) == M.EVENT_NOT_HANDLED   # not ours, and left for its own handler
    lib.event_id = (0x41424344, 1)
    assert lib.handler(None, None, None) == M.EVENT_NOT_HANDLED
    assert fired == [1]
    typed = []                                             # the second hot key: its own id
    hk2 = M.CarbonHotKey(*M.parse_shortcut("ctrl-opt-t"), lambda: typed.append(1), lib=lib, hotkey_id=2)
    assert hk2.register() == 0 and lib.calls[-1][:5] == ("register", 17, 4096 | 2048, 0x66637531, 2)
    lib.event_id = (M.HOTKEY_SIGNATURE, 2)
    assert lib.handler(None, None, None) == 0 and typed == [1] and fired == [1]
    hk2.close()
    hk.close()
    hk.close()                                             # idempotent
    assert lib.calls[-2:] == [("unregister", 88), ("remove", 77)]


def test_carbon_hot_key_failure_is_reported_and_cleans_up():
    lib = FakeCarbon(fail={"RegisterEventHotKey": -9878})   # eventHotKeyExistsErr
    hk = M.CarbonHotKey(49, M.FLAG_OPT, lambda: None, lib=lib)
    assert hk.register() == -9878 and not hk.registered
    assert lib.calls[-1] == ("remove", 77)                  # the handler does not stay installed
    hk.close()
    assert lib.calls[-1] == ("remove", 77)
    # no Carbon at all (Linux): an error string, never an exception. Not on a Mac: there the real
    # Carbon would register a system-wide hot key for the length of the test
    if sys.platform != "darwin":
        st = M.CarbonHotKey(49, M.FLAG_CTRL, lambda: None).register()
        assert isinstance(st, str) and "OSError" in st


def test_a_callback_exception_never_reaches_carbon(capsys):
    lib = FakeCarbon()
    hk = M.CarbonHotKey(49, M.FLAG_CTRL, lambda: 1 / 0, lib=lib)
    hk.register()
    assert lib.handler(None, None, None) == 0
    assert "ZeroDivisionError" in capsys.readouterr().err


# ---------------------------------------------------------------- Escape twice, own input

def test_double_escape():
    d = M.DoubleEsc(0.5)
    assert not d.press(1.0) and d.press(1.4)
    assert not d.press(1.5)                                 # a third press starts again
    assert not d.press(2.2) and not d.press(2.3, repeat=True) and d.press(2.6)
    assert not d.press(5.0) and not d.press(5.6)            # too slow


def _key(code, chars=None, flags=0, marker=0):
    return {"kind": "key", "code": code, "flags": flags, "chars": chars, "marker": marker, "loc": (0.0, 0.0)}


def test_own_input_by_marker_and_by_record():
    clock = [100.0]
    posted = PostedEvents(window_s=0.35, clock=lambda: clock[0])
    own = M.OwnInput(posted)
    # the marker alone is enough (and claims the record)
    posted.record("key", 0, 0, "hello")
    assert own.is_ours(_key(0, "hello", marker=SYNTHETIC_MARK)) and not posted.items
    # the marker is lost: the record recognises fastcu's typed chunk, once
    posted.record("key", 0, 0, "hello")
    assert own.is_ours(_key(0, "hello"))
    assert not own.is_ours(_key(0, "hello"))                # one record explains one event
    # the person types while fastcu types: other characters are theirs
    posted.record("key", 0, 0, "world")
    assert not own.is_ours(_key(0, "x"))
    assert own.is_ours(_key(0, "world"))
    # Delete presses: by key code; the person's Return is not one of them
    posted.record("key", 51, 0)
    posted.record("key", 51, 0)
    assert own.is_ours(_key(51, "\x7f")) and own.is_ours(_key(51, "\x7f"))
    assert not own.is_ours(_key(51, "\x7f"))                # a third Delete: the person's
    posted.record("key", 36, M.FLAG_CMD)
    assert not own.is_ours(_key(36, "\r"))                  # flags differ
    # the window: a record older than 0.35 s explains nothing
    posted.record("key", 0, 0, "late")
    clock[0] += 0.5
    assert not own.is_ours(_key(0, "late"))
    # clicks: by location (top-left global points)
    posted.record("mouse", loc=(300.0, 200.0))
    assert not own.is_ours({"kind": "mouse", "marker": 0, "loc": (600.0, 200.0)})
    assert own.is_ours({"kind": "mouse", "marker": 0, "loc": (301.0, 199.0)})
    assert own.by_marker == 1 and own.by_record == 5


def test_mac_ops_record_what_they_post(monkeypatch):
    """fastcu/live/macos.py records every key-down / mouse-down it posts, before posting it."""
    posted = PostedEvents(window_s=10)
    monkeypatch.setattr(MO, "POSTED", posted)
    sent = []

    class Q:
        kCGHIDEventTap, kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGMouseButtonLeft = 0, 1, 2, 0
        kCGEventSourceUserData = 42
        CGEventCreateKeyboardEvent = staticmethod(lambda src, code, down: {"code": code, "down": down})
        CGEventCreateMouseEvent = staticmethod(lambda src, kind, loc, b: {"mouse": kind, "loc": loc})
        CGEventSetFlags = staticmethod(lambda ev, f: ev.update(flags=f))
        CGEventKeyboardSetUnicodeString = staticmethod(lambda ev, n, s: ev.update(chars=s))
        CGEventSetIntegerValueField = staticmethod(lambda ev, f, v: ev.update(mark=v))

        @staticmethod
        def CGEventPost(tap, ev):
            sent.append((len(posted.items), ev))

    ops = MacOps.__new__(MacOps)
    ops._quartz = lambda: Q
    monkeypatch.setattr(MO.time, "sleep", lambda s: None)
    ops.type_text("a" * 25)
    ops.key("cmd-v")
    ops.click(10, 20)
    kinds = [(r["kind"], r["code"], r["flags"], r["chars"], r["loc"]) for r in posted.items]
    assert kinds == [("key", 0, 0, "a" * 20, None), ("key", 0, 0, "aaaaa", None),
                     ("key", 9, M.FLAG_CMD, None, None), ("mouse", None, 0, None, (10.0, 20.0))]
    assert all(ev["mark"] == SYNTHETIC_MARK for _, ev in sent)
    # each down was recorded before it was posted
    downs = [(n, ev) for n, ev in sent if ev.get("down") or ev.get("mouse") == 1]
    assert [n for n, _ in downs] == [1, 2, 3, 4]


def test_takes_control():
    assert M.takes_control("acting", ours=False, panel_is_key=False)
    assert not M.takes_control("acting", ours=True, panel_is_key=False)
    assert not M.takes_control("acting", ours=False, panel_is_key=True)
    assert not any(M.takes_control(st, ours=False, panel_is_key=False) for st in E.STATES if st != "acting")


class FakeNSEvent:
    def __init__(self, t, code=0, flags=0, chars="", cg=True):
        self.t, self.code, self.f, self.c, self.cg = t, code, flags, chars, cg

    def type(self):
        return self.t

    def keyCode(self):
        return self.code

    def modifierFlags(self):
        return self.f | (1 << 8) | (1 << 16)            # device-dependent bits and Caps Lock are ignored

    def characters(self):
        return self.c

    def CGEvent(self):
        return {"mark": SYNTHETIC_MARK} if self.cg else None


class FakeQuartz:
    class P:
        x, y = 5.0, 6.0

    @staticmethod
    def CGEventGetIntegerValueField(cg, f):
        assert f == 42
        return cg["mark"]

    @staticmethod
    def CGEventGetLocation(cg):
        return FakeQuartz.P()


def test_observe_an_nsevent():
    o = M.observe(FakeNSEvent(M.EV_KEYDOWN, 49, M.FLAG_CTRL | M.FLAG_OPT, " "), FakeQuartz)
    assert o == {"kind": "key", "marker": SYNTHETIC_MARK, "code": 49, "flags": M.FLAG_CTRL | M.FLAG_OPT,
                 "chars": " ", "loc": (5.0, 6.0)}
    o = M.observe(FakeNSEvent(M.EV_LEFT_DOWN, cg=False), FakeQuartz)
    assert o["kind"] == "mouse" and o["marker"] is None and o["loc"] is None


# ---------------------------------------------------------------- key focus of the panel

def test_the_panel_has_the_keyboard_only_while_a_card_is_up():
    f = M.KeyFocus()
    ask = {"type": "confirm"}
    assert not f.wants_key() and f.on_event({"type": "state", "state": "listening"}) is None
    assert f.on_event({"type": "reply", "kind": "question", "text": "To whom?"}) is None and not f.wants_key()   # a bubble: never
    for over in ({"type": "confirm_result", "answer": "no"}, {"type": "state", "state": "stopped"}, {"type": "hello"},
                 {"type": "command", "phase": "end"}):
        assert f.on_event(ask) == "make_key" and f.wants_key()
        assert f.on_event(over) == "relinquish" and not f.wants_key()
    f.mouse_down()                                          # a click into it: during the click only
    assert f.wants_key()
    f.mouse_up()
    assert f.check() == "relinquish"
    f.on_event(ask)
    f.mouse_down(), f.mouse_up()
    assert f.check() is None                                # the card is still there
    assert f.leave() == "relinquish" and not f.wants_key()  # before OpenDive presses keys: always given back
    f.mouse_down(), f.mouse_up()
    assert f.check() == "relinquish"


# ---------------------------------------------------------------- the pages

def test_page_queue_holds_events_until_the_page_has_loaded():
    q = M.PageQueue(cap=3)
    ev = lambda t, **f: {"v": 1, "type": t, "t": 0, **f}   # noqa: E731
    assert q.push(ev("error", where="x", message="m")) == []
    assert q.push(ev("hello", mode="show")) == []           # hello resets the page: what came before goes
    assert q.push(ev("state", state="idle")) == []
    assert [e["type"] for e in q.page_loaded()] == ["hello", "state"]
    assert q.push(ev("word", i=0)) == [ev("word", i=0)]
    q.page_gone()                                           # the web content process ended: reloading
    for i in range(5):
        q.push(ev("word", i=i))
    assert [e["i"] for e in q.page_loaded()] == [2, 3, 4]   # bounded


def test_js_for_events():
    evs = [{"v": 1, "type": "word", "t": 0, "i": 0, "text": "café   </script>", "revised": False}]
    js = M.js_for_events(evs)
    assert js.startswith("(function (E) {") and js.endswith(");")
    inner = js[js.index("})(") + 3:-2]
    assert json.loads(inner) == evs and " " not in js  # ASCII only: safe in any JS string


def test_boot_script_and_commands_from_the_page():
    s = M.boot_script(opaque=True)
    assert json.loads(s[s.index("{}, ") + 4:-2]) == {"opaque": True}
    # WebKit hands JS numbers over as doubles and booleans possibly as 0 / 1
    c = M.normalize_command({"v": 1.0, "cmd": "confirm", "id": 3.0, "answer": "yes"})
    assert c == {"v": 1, "cmd": "confirm", "id": 3, "answer": "yes"} and type(c["id"]) is int
    E.validate_command(c)
    for raw in ({"v": 1, "cmd": "listen", "on": 1}, {"v": 1, "cmd": "listen", "on": 0.0}):
        c = M.normalize_command(raw)
        assert isinstance(c["on"], bool)
        E.validate_command(c)
    c = M.normalize_command({"v": 1, "cmd": "layout", "width": 560.0, "height": 101.5, "surfaces": []})
    assert c["width"] == 560.0 and c["height"] == 101.5
    c = M.normalize_command({"v": 1, "cmd": "confirm", "id": 2.5, "answer": "yes"})
    with pytest.raises(ValueError):
        E.validate_command(c)                               # not made valid by force

    class NSNull:
        pass
    assert M.to_python({"a": [1, NSNull(), "x"]}) == {"a": [1, None, "x"]}


class FakeWebView:
    def __init__(self, accept=True, reads_back=False, under=True):
        self.accept, self.reads_back, self.under = accept, reads_back, under
        self.kv, self.under_color = {}, None

    def setValue_forKey_(self, v, k):
        if not self.accept:
            raise KeyError("NSUnknownKeyException: drawsBackground")
        self.kv[k] = v

    def valueForKey_(self, k):
        return True if self.reads_back else self.kv[k]

    def setUnderPageBackgroundColor_(self, c):
        if not self.under:
            raise AttributeError("macOS 11")
        self.under_color = c


def test_transparency_switch_is_guarded():
    wv = FakeWebView()
    assert M.make_transparent(wv, "clear") and wv.kv == {"drawsBackground": False} and wv.under_color == "clear"
    assert not M.make_transparent(FakeWebView(accept=False), "clear")       # the private key is gone
    assert not M.make_transparent(FakeWebView(reads_back=True), "clear")    # accepted but ignored
    assert M.make_transparent(FakeWebView(under=False), "clear")            # macOS 11: no underPage color


# ---------------------------------------------------------------- coordinates

# AppKit frames: the primary 1440 x 900 at the origin; a 1920 x 1080 display above it; one to its left
PRIMARY = (0, 0, 1440, 900)
ABOVE = (0, 900, 1920, 1080)
LEFT = (-1280, 100, 1280, 800)
SCREENS = [PRIMARY, ABOVE, LEFT]


def test_appkit_and_accessibility_coordinates():
    assert M.appkit_to_ax(PRIMARY, 900) == (0, 0, 1440, 900)
    assert M.appkit_to_ax(ABOVE, 900) == (0, -1080, 1920, 1080)
    assert M.appkit_to_ax(LEFT, 900) == (-1280, 0, 1280, 800)
    r = (100.0, 50.0, 30.0, 20.0)
    assert M.appkit_to_ax(r, 900) == (100.0, 830.0, 30.0, 20.0)
    assert M.appkit_to_ax(M.appkit_to_ax(r, 900), 900) == r


def test_the_ring_goes_to_the_display_of_the_target():
    assert M.place_ring([10, 40, 30, 30], SCREENS, 900) == (0, [10.0, 40.0, 30.0, 30.0])
    assert M.place_ring([100, -1000, 50, 20], SCREENS, 900) == (1, [100.0, 80.0, 50.0, 20.0])
    assert M.place_ring([-1200, 700, 40, 40], SCREENS, 900) == (2, [80.0, 700.0, 40.0, 40.0])
    # centre off every display: the one it overlaps most
    assert M.screen_for([1430, 880, 100, 10], [PRIMARY], 900) == 0
    assert M.screen_for([5000, 5000, 10, 10], SCREENS, 900) == 0


def test_panel_placement_and_material_mask():
    room = (0, 25, 1440, 850)                                                    # the menu bar begins at 875
    x, y, w, h = M.panel_frame(room, 26, 26)
    assert (w, h) == (M.PANEL_W, M.PANEL_H) == (62, 62) and x + w / 2 == 720 and 875 - (y + h - M.PAD) == 8          # the orb: 8 below it
    X, Y, W, H = M.panel_frame(room, 340, 200)
    assert X + W / 2 == 720 and Y + H == y + h and (W, H) == (376, 236)          # a bubble: the same middle and top, larger downwards
    # the text box, and a card below it: measured from the top by the page, from the bottom in the mask
    assert M.mask_rects(320, [[0, 0, 320, 38, 19]], 356, 74) == [(18.0, 18.0, 320.0, 38.0, 19.0)]
    assert M.mask_rects(340, [[10, 0, 320, 38, 19], [0, 48, 340, 110, 20]], 376, 194) == [(28.0, 138.0, 320.0, 38.0, 19.0), (18.0, 18.0, 340.0, 110.0, 20.0)]
    assert M.mask_rects(340, [], 376, 80) == []


def test_each_shape_draws_its_own_shadow_and_the_window_none():
    """A window's shadow is kept as it was when macOS last made it: behind the bubble, which moves, it stayed as a second outline."""
    src = open(M.__file__, encoding="utf-8").read()
    build = src[src.index("panel = C[\"Panel\"]"):src.index("panel.setContentView_(content)")]
    assert "panel.setHasShadow_(False)" in build
    css = open(os.path.join(M.HUD_DIR, "hud.css"), encoding="utf-8").read()
    lifts = re.findall(r"--lift: 0 (\d+)px (\d+)px rgba", css)
    assert len(lifts) == 2 and css.count("var(--lift)") == 2                       # light and dark; all shapes, and the text box with its glow
    assert all(int(y) + int(blur) <= M.PAD for y, blur in lifts)                    # never cut off by the window
    assert f"#fastcu-hud {{ padding: {M.PAD:.0f}px 0 0; }}" in css


def test_which_events_put_the_panel_on_screen():
    assert not M.wants_panel({"type": "hello", "mode": "act"})
    assert not M.wants_panel({"type": "state", "state": "idle"})          # not listening: nothing on screen
    for st in ("listening", "thinking", "acting", "confirming", "stopped"):
        assert M.wants_panel({"type": "state", "state": st})
    assert M.wants_panel({"type": "confirm"}) and M.wants_panel({"type": "reply", "text": "It is due on 3 March."})
    assert not M.wants_panel({"type": "reply", "text": ""})
    assert not M.wants_panel({"type": "word", "text": "open"}) and not M.wants_panel({"type": "level", "level": 0.4})


# ---------------------------------------------------------------- stop is honest

class FakeOps:
    def __init__(self, gate=None, close_after=None):
        self.log, self.gate, self.close_after = [], gate, close_after

    def type_text(self, s):
        self.log.append(("type", s))
        if self.close_after and len(self.log) >= self.close_after:
            self.gate.close("esc esc")

    def key(self, combo):
        self.log.append(("key", combo))

    def click(self, x, y):
        self.log.append(("click", x, y))

    def front(self):
        return {"name": "Finder"}


def test_typing_stops_before_the_next_piece():
    gate = StopGate()
    inner = FakeOps(gate, close_after=2)
    ops = GatedOps(inner, gate)
    with pytest.raises(Stopped):
        ops.type_text("x" * 95)                             # five pieces of at most 20
    assert inner.log == [("type", "x" * 20), ("type", "x" * 20)]
    with pytest.raises(Stopped):
        ops.key("return")
    assert ops.front() == {"name": "Finder"}                # reading is never blocked
    gate.open()
    inner.close_after = None
    leave = []
    ops.before_keys = lambda: leave.append(1)               # the shell gives the keyboard back first
    ops.type_text("abc")
    ops.key("return")
    assert leave == [1, 1]


def test_the_panel_makes_way_for_a_click_and_comes_back_whatever_happens():
    gate, inner, seen = StopGate(), FakeOps(), []
    ops = GatedOps(inner, gate)
    ops.before_mouse, ops.after_mouse = lambda at: seen.append(at) or at[-1][1] > 800, lambda: seen.append("back")
    ops.click(5, 5), ops.click(5, 900)
    assert seen == [[(5.0, 5.0)], [(5.0, 900.0)], "back"] and inner.log == [("click", 5, 5), ("click", 5, 900)]
    inner.drag = lambda a, b, held: inner.log.append("drag")
    ops.drag((1, 2), (3, 900), 0)
    assert seen[3:] == [[(1.0, 2.0), (3.0, 900.0)], "back"] and inner.log[-1] == "drag"
    ops.before_mouse = lambda at: gate.close("stop") or True               # a stop while it goes away: nothing is clicked
    with pytest.raises(Stopped):
        ops.click(5, 900)
    assert seen[-2:] == ["back", "back"] and len(inner.log) == 3


def test_clicks_go_through_the_panel_only_for_one_that_would_land_on_it():
    sh, eng, out = _shell()
    sh.show_panel(True)
    does = {"stepAside:": sh.step_aside, "comeBack:": sh.come_back}
    sh.handler = type("Handler", (), {"performSelectorOnMainThread_withObject_waitUntilDone_": lambda self, name, obj, wait: does[name]()})()
    f, screen = sh.panel.frame(), sh.AppKit.NSScreen.screens()[0].frame()
    x, y, w, h = M.appkit_to_ax((f.origin.x, f.origin.y, f.size.width, f.size.height), screen.size.height)
    sh.panel.calls.clear()
    assert not sh.make_way([(x + w / 2, y + h / 2)]) and sh.panel.calls == []        # only the orb is there: they always do
    sh.touch = True
    assert not sh.make_way([(x - 5, y + 5)]) and sh.panel.calls == []
    assert sh.make_way([(x - 5, y + 5), (x + w / 2, y + h / 2)]) and sh.panel.calls == ["through"] and sh.visible
    sh.way_done()
    assert sh.panel.calls == ["through", "solid"] and not sh.aside              # it never left the screen: the browser under it would pass over the click
    sh.show_panel(False)
    assert not sh.make_way([(x + 5, y + 5)])


def test_every_way_to_act_is_behind_the_gate():
    """What MacOps can do to the Mac is either gated or only reads."""
    does = {n for n in vars(MacOps) if not n.startswith("_")}
    reads = {"front", "attr", "attrs", "focused_element", "app_element", "thing_at", "things_around", "words_at", "window_frame", "controls", "is_browser", "commands", "selection", "wait"}
    assert does - reads == set(GatedOps.ACTING) | {"type_text"}


def test_nothing_is_done_after_a_stop():
    gate, ops = StopGate(), FakeOps()
    gh = GatedHands(H.Hands(ops), gate)
    assert isinstance(gh.ops, GatedOps)
    plan = gh.click({"name": "Finder"}, (0, 0, 10, 10), "the icon")
    gate.close("you took over")
    r = gh.execute(plan, dry_run=False)
    assert r.status == H.FAILED and r.reason == STOPPED + "you took over" and ops.log == []
    gate.open()
    assert gh.execute(plan, dry_run=False).ok and ops.log == [("click", 5, 5)]


# ---------------------------------------------------------------- the shell's glue, against fake AppKit objects

class _Rect:
    def __init__(self, x, y, w, h):
        self.origin = type("O", (), {"x": x, "y": y})()
        self.size = type("S", (), {"width": w, "height": h})()


class FakeScreen:
    def __init__(self, f):
        self.f = f

    def frame(self):
        return _Rect(*self.f)


class FakeAppKit:
    screens_ = [FakeScreen(PRIMARY), FakeScreen(ABOVE)]

    class NSScreen:
        @staticmethod
        def screens():
            return FakeAppKit.screens_


class FakeView:
    def __init__(self):
        self.js = []

    def evaluateJavaScript_completionHandler_(self, js, done):
        self.js.append(json.loads(js[js.index("})(") + 3:-2]))


class FakePanel:
    def __init__(self, shell):
        self.shell, self.key, self.calls, self.alpha = shell, False, [], 1.0

    def setAlphaValue_(self, a):
        self.alpha = a

    def animator(self):
        return self

    def frame(self):
        from types import SimpleNamespace as NS               # already the page's height: no resize
        return NS(origin=NS(x=0, y=28), size=NS(width=376, height=76))

    def setFrame_display_(self, f, d):
        pass

    def invalidateShadow(self):
        pass

    def setIgnoresMouseEvents_(self, on):
        self.calls.append("through" if on else "solid")

    def isKeyWindow(self):
        return self.key

    def makeKeyWindow(self):
        self.calls.append("makeKey")
        if self.shell.focus.wants_key():                  # AppKit asks canBecomeKeyWindow
            self.key = True

    def makeFirstResponder_(self, v):
        self.calls.append("firstResponder")

    def orderOut_(self, s):
        self.calls.append("orderOut")
        self.key = False

    def orderFrontRegardless(self):
        self.calls.append("orderFront")
        if self.shell.focus.wants_key():
            raise AssertionError("ordered in while it may still become key")


class FakeRing:
    def __init__(self):
        self.frames = []

    def setFrame_display_(self, f, d):
        self.frames.append((f.origin.x, f.origin.y))


class FakeTr:
    state, listening, texting, mode = "idle", False, False, "act"


class FakeEngine:
    def __init__(self):
        self.tr, self.cmds, self.stops, self.texts, self.gate = FakeTr(), [], [], 0, StopGate()

    def command(self, c):
        self.cmds.append(c)

    def stop(self, why, end=True):
        self.stops.append(why)
        self.tr.texting = self.tr.texting and not end

    def text(self):
        self.texts += 1
        self.tr.texting = True


def _shell():
    eng, out = FakeEngine(), queue.Queue()
    sh = M.Shell(eng, out)
    sh.AppKit, sh.Quartz = FakeAppKit, FakeQuartz
    sh.views = {"hud": FakeView(), "ring": FakeView()}
    sh.queues = {"hud": M.PageQueue(), "ring": M.PageQueue()}
    sh.panel, sh.hud, sh.ring = FakePanel(sh), sh.views["hud"], FakeRing()
    sh.update_menu = lambda: None
    sh.own = M.OwnInput(PostedEvents(window_s=0.35))
    return sh, eng, out


def _ev(t, **f):
    return E.event(t, 0, **f)


ACTION = dict(id=1, kind="click", label="Click: Back", rect=[100.0, -1000.0, 50.0, 20.0], mode="show")
HELLO = dict(mode="act", voice=True)


def test_shell_drain_holds_events_until_each_page_loaded_and_places_the_ring():
    sh, eng, out = _shell()
    out.put(_ev("hello", **HELLO))
    out.put(_ev("action", **ACTION))
    sh.drain()
    assert sh.views["hud"].js == [] and sh.views["ring"].js == []      # not loaded yet: nothing evaluated
    assert sh.ring.frames == [(0, 900)]                                # the target is on the display above
    sh.page_loaded(sh.views["hud"])
    assert [e["type"] for e in sh.views["hud"].js[0]] == ["hello", "action"]
    assert sh.views["hud"].js[0][1]["rect"] == ACTION["rect"]          # the HUD gets the event as it is
    sh.page_loaded(sh.views["ring"])
    assert sh.views["ring"].js[0][1]["rect"] == [100.0, 80.0, 50.0, 20.0]   # the ring: its display's points
    out.put(_ev("word", i=0, text="back", revised=False))
    out.put(_ev("state", state="listening", prev="idle"))
    sh.drain()
    assert len(sh.views["hud"].js) == 2 and len(sh.views["hud"].js[1]) == 2   # one call per page per tick


def test_shell_notices_come_back_after_every_hello():
    sh, eng, out = _shell()
    sh.notice("ui:shortcut", "could not be registered")
    sh.drain()
    out.put(_ev("hello", **HELLO))
    sh.drain()
    sh.page_loaded(sh.views["hud"])
    assert [e["type"] for e in sh.views["hud"].js[0]] == ["hello", "error"]


def test_shell_key_focus_for_the_card():
    sh, eng, out = _shell()
    out.put(_ev("confirm", id=1, what="Empty the Trash?", reason="x"))
    sh.drain()
    assert sh.visible and sh.panel.key and sh.panel.calls == ["orderFront", "makeKey", "firstResponder"]
    out.put(_ev("confirm_result", id=1, answer="no"))
    sh.drain()
    assert not sh.panel.key and sh.panel.calls[-2:] == ["orderOut", "orderFront"]
    sh.on_command({"v": 1, "cmd": "confirm", "id": 2.0, "answer": "yes"})
    assert eng.cmds == [{"v": 1, "cmd": "confirm", "id": 2, "answer": "yes"}]
    sh.on_command({"v": 1, "cmd": "launch"})                          # dropped, not passed on
    assert len(eng.cmds) == 1
    out.put(_ev("confirm", id=2, what="Empty the Trash?", reason="x"))
    sh.drain()
    assert sh.panel.key
    sh.leave_panel()                                                  # before OpenDive presses a key
    assert not sh.panel.key and not sh.focus.wants_key() and sh._left.is_set()


def test_a_reply_shows_the_panel_without_taking_the_keyboard():
    sh, eng, out = _shell()
    out.put(_ev("reply", kind="answer", text="It is due on 3 March.", sub=""))
    sh.drain()
    assert sh.visible and not sh.panel.key and sh.panel.calls == ["orderFront"]


def test_shell_keys_shortcut_esc_esc_and_your_input():
    sh, eng, out = _shell()
    K = lambda code, chars="", flags=0, mark=0: FakeKey(code, chars, flags, mark)   # noqa: E731
    sh.on_key(K(49, " ", M.FLAG_CTRL | M.FLAG_OPT), local=False)    # no hot key: the monitor's shortcut
    assert eng.cmds == [E.command("listen", on=True)]
    sh.on_key(K(49, " ", M.FLAG_CTRL | M.FLAG_OPT), local=False)    # the same press seen twice: once
    assert len(eng.cmds) == 1
    eng.tr.state = "acting"
    sh.own.posted.record("key", 0, 0, "hello wor")
    sh.on_key(K(0, "hello wor"), local=False)                       # fastcu's own chunk, marker lost
    assert eng.stops == []
    sh.on_key(K(0, "q", mark=SYNTHETIC_MARK), local=False)          # marked: fastcu's own
    assert eng.stops == []
    sh.on_key(K(4, "h"), local=True)                                # typed into the pill: not a take-over
    assert eng.stops == []
    sh.on_key(K(4, "h"), local=False)                               # the person's key in the front app
    assert eng.stops == ["you took over"]
    eng.tr.state = "listening"
    sh.on_key(K(53, "\x1b"), local=False)
    sh.on_key(K(53, "\x1b"), local=False)
    assert eng.stops == ["you took over", "esc esc"]
    eng.tr.state = "acting"
    sh.own.posted.record("mouse", loc=(5.0, 6.0))                   # FakeQuartz puts every event at (5, 6)
    sh.on_click(FakeClick())
    assert eng.stops[-1] == "esc esc"
    sh.on_click(FakeClick())
    assert eng.stops[-1] == "you took over"


class FakeKey(FakeNSEvent):
    def __init__(self, code, chars, flags, mark):
        super().__init__(M.EV_KEYDOWN, code, flags, chars)
        self.mark = mark

    def CGEvent(self):
        return {"mark": self.mark}

    def isARepeat(self):
        return False


class FakeClick(FakeNSEvent):
    def __init__(self):
        super().__init__(M.EV_LEFT_DOWN)

    def CGEvent(self):
        return {"mark": 0}


def test_the_panel_is_on_screen_only_while_there_is_something_to_show():
    sh, eng, out = _shell()
    assert not sh.visible and sh.panel.calls == []                    # not listening: nothing on screen
    out.put(_ev("hello", **HELLO))
    out.put(_ev("state", state="idle", prev=None))
    sh.drain()
    assert not sh.visible and sh.panel.calls == []
    out.put(_ev("state", state="listening", prev="idle"))             # the shell shows it without the page
    out.put(_ev("level", level=0.4))
    sh.drain()
    assert sh.visible and sh.panel.calls == ["orderFront"]
    sh.on_command({"v": 1, "cmd": "layout", "width": 340.0, "height": 40.0, "surfaces": [], "visible": 0})
    assert not sh.visible and sh.panel.calls == ["orderFront", "orderOut"]   # the page: nothing to show any more
    sh.on_command({"v": 1, "cmd": "layout", "width": 340, "height": 40, "surfaces": [], "visible": False})
    assert sh.panel.calls == ["orderFront", "orderOut"]               # once
    # giving the keyboard back while hidden does not bring the panel back
    sh.panel.key = True
    sh.relinquish_key()
    assert not sh.panel.key and sh.panel.calls[-1] == "orderOut" and not sh.visible


def test_the_panel_fades_with_the_capsule_and_leaves_no_shadow_behind():
    sh, eng, out = _shell()
    sh.opaque = True                                                  # the path without the material mask
    eng.tr.state, eng.tr.listening = "listening", True
    lay = {"v": 1, "cmd": "layout", "width": 340.0, "height": 40.0, "surfaces": []}
    sh.on_command(dict(lay, visible=True))
    assert sh.visible and sh.panel.alpha == 1.0                       # in with the capsule
    sh.on_command(dict(lay, visible=True, fading=True))
    assert sh.visible and sh.panel.alpha == 0.0                       # the material and shadow fade with the page
    sh.on_command(dict(lay, visible=True, fading=False))
    assert sh.panel.alpha == 1.0                                      # back before it was gone
    sh.on_command(dict(lay, visible=True, fading=True))
    eng.tr.state, eng.tr.listening = "idle", False
    sh.on_command(dict(lay, visible=False))
    assert not sh.visible and sh.panel.calls[-1] == "orderOut"
    sh.on_command(dict(lay, visible=True))
    assert sh.visible and sh.panel.alpha == 1.0 and sh.panel.calls[-1] == "orderFront"


def test_the_menu_says_what_a_click_does():
    class Item:
        def setTitle_(self, t):
            self.title = t
    sh = M.Shell(FakeEngine(), queue.Queue())
    sh.AppKit, sh.m_listen, sh.m_text = FakeAppKit, Item(), Item()
    for on, does in ((False, "Start"), (True, "Stop")):
        sh.engine.tr.listening = sh.engine.tr.texting = on
        M.Shell.update_menu(sh)
        assert (sh.m_listen.title, sh.m_text.title) == (does + " Listening", does + " Text Mode")


def _texting(monkeypatch=None):
    sh, eng, out = _shell()
    sh.on_text()
    out.put(_ev("typing", on=True))
    sh.drain()
    return sh, eng, out


K = lambda code, chars="", flags=0, mark=0: FakeKey(code, chars, flags, mark)   # noqa: E731


def test_the_text_box_has_the_keyboard_until_a_request_is_sent_and_again_when_it_is_over():
    sh, eng, out = _texting()
    assert eng.texts == 1 and sh.visible and sh.panel.key
    sh.on_command({"v": 1, "cmd": "say", "text": "open notes"})
    assert not sh.panel.key and eng.cmds == [E.command("say", text="open notes")]      # the app in front has it while OpenDive looks
    end = _ev("command", phase="end", utterance="open notes", stopped=False)
    sh.page_loaded(sh.views["hud"])
    out.put(end)
    sh.drain()
    assert sh.panel.key and [e["type"] for e in sh.views["hud"].js[-1]] == ["command", "typing"]
    for leaves in (lambda: sh.on_key(K(4, "h"), local=False), lambda: sh.on_click(FakeClick()),
                   lambda: sh.on_command({"v": 1, "cmd": "leave"})):                       # went on in another app: it keeps the keyboard
        sh.on_command({"v": 1, "cmd": "say", "text": "x"})
        leaves()
        out.put(end)
        sh.drain()
        assert not sh.panel.key
    sh.on_command({"v": 1, "cmd": "say", "text": "x"})
    out.put(_ev("reply", kind="question", text="To whom?", sub=""))
    sh.drain()
    assert sh.panel.key                                                                    # the answer is typed there
    out.put(_ev("typing", on=False))
    sh.drain()
    assert not sh.panel.key and not sh.focus.wants_key()


def test_a_click_into_the_box_keeps_the_keyboard_there_and_one_elsewhere_takes_it():
    sh, eng, out = _texting()
    sh.leave_panel()
    sh.focus.mouse_down(), sh.focus.mouse_up()
    assert sh.focus.check() is None
    sh.focus.resigned()
    assert not sh.focus.wants_key()


def test_in_text_mode_only_stop_ends_it():
    sh, eng, out = _texting()
    sh.leave_panel()
    eng.tr.state = "acting"
    sh.on_key(K(4, "h"), local=False)
    sh.on_key(K(53, "\x1b"), local=False), sh.on_key(K(53, "\x1b"), local=False)
    assert eng.stops == ["you took over", "you took over", "esc esc"] and eng.tr.texting
    sh.toggle_text()
    assert eng.stops[-1] == "stop" and not eng.tr.texting


def test_opendives_keys_wait_for_someone_who_is_writing(monkeypatch):
    sh, eng, out = _texting()
    sh.panel_key.set()
    t, slept = [M.time.monotonic()], []
    monkeypatch.setattr(M.time, "monotonic", lambda: t[0])

    def sleep(s):
        t[0] += s
        slept.append(s)
    monkeypatch.setattr(M.time, "sleep", sleep)
    sh.handler = type("Handler", (), {"performSelectorOnMainThread_withObject_waitUntilDone_": lambda *a: sh.leave_panel()})()
    sh.on_key(K(4, "h"), local=True)
    sh.keys_leave_panel()
    assert M.WRITING_S <= sum(slept) < M.WRITING_S + 0.3 and not sh.panel.key
    slept.clear()
    sh.on_key(K(4, "h"), local=True)
    eng.gate.close("stop")                                                                  # a stop is not held up
    sh.keys_leave_panel()
    assert sum(slept) < 0.1


def test_the_text_shortcut_can_be_changed_but_not_to_the_other_one(monkeypatch):
    class Key:
        def __init__(self, code, flags, does, hotkey_id=1):
            self.id, self.closed = hotkey_id, False

        def register(self):
            return 0

        def close(self):
            self.closed = True
    monkeypatch.setattr(M, "CarbonHotKey", Key)
    sh, eng, out = _shell()
    sh._shortcut()
    first = sh.text_hotkey
    assert (sh.hotkey.id, first.id) == (1, 2)
    assert "other shortcut" in sh.rebind("ui.text", "ctrl-opt-space") and sh.text_shortcut == "ctrl-opt-t"
    assert sh.rebind("ui.text", "cmd-shift-k") == "" and sh.text_shortcut == "cmd-shift-k" and first.closed and not sh.hotkey.closed
    sh.on_key(K(40, "k", M.FLAG_CMD | M.FLAG_SHIFT), local=False)
    assert eng.texts == 1


def test_the_drain_timer_slows_down_at_rest_and_speeds_up_for_events():
    sh, eng, out = _shell()
    ticks = []

    def set_tick(fast):
        ticks.append(fast)
        sh.tick_fast = fast
    sh.set_tick, sh.tick_fast, sh.panel_shown = set_tick, True, lambda: False
    sh.drain()
    assert ticks == []                                   # events a moment ago: still fast
    sh.last_event_t -= 3
    sh.drain()
    assert ticks == [False]                              # 2 s quiet, nothing on screen: the slow tick
    out.put(_ev("hello", **HELLO))
    sh.drain()
    assert ticks == [False, True]
    sh.last_event_t -= 3
    sh.panel_shown = lambda: True
    sh.drain()
    assert ticks == [False, True]                        # something on screen: stays fast


def test_a_stale_nothing_to_show_from_the_page_does_not_hide_the_capsule_while_listening():
    assert M.page_hide_is_stale("listening", True) and M.page_hide_is_stale("acting", False)
    assert M.page_hide_is_stale("idle", True)                       # listening, the state not yet sent
    assert not M.page_hide_is_stale("idle", False) and not M.page_hide_is_stale("stopped", False)


def test_the_menu_shortcut_pops_the_menu_up_where_the_menu_bar_item_cannot_be_reached():
    # a full menu bar hides the item behind the notch: Control-Option-comma is the menu at the pointer (its own id)
    assert M.parse_shortcut(M.MENU_SHORTCUT) == (43, M.FLAG_CTRL | M.FLAG_OPT)
    lib, shown = FakeCarbon(), []
    hk = M.CarbonHotKey(*M.parse_shortcut(M.MENU_SHORTCUT), lambda: shown.append(1), lib=lib, hotkey_id=3)
    assert hk.register() == 0 and lib.calls[-1][:5] == ("register", 43, 4096 | 2048, 0x66637531, 3)
    lib.event_id = (M.HOTKEY_SIGNATURE, 3)
    assert lib.handler(None, None, None) == 0 and shown == [1]
    lib.event_id = (M.HOTKEY_SIGNATURE, 2)                 # another one's press is not the menu's
    assert lib.handler(None, None, None) == M.EVENT_NOT_HANDLED and shown == [1]
    hk.close()


# ---------------------------------------------------------------- the hold keys (push to talk)

def test_hold_keys_parse_and_the_hold_itself():
    """"a hotkey that only listens while i hold the button ... like if just do control option"."""
    CO = M.FLAG_CTRL | M.FLAG_OPT
    assert M.parse_hold("ctrl-opt") == CO == M.parse_hold("Control+Option") and M.hold_label("ctrl-opt") == "⌃⌥"
    for bad in ("ctrl", "ctrl-space", "ctrl-ctrl", ""):
        with pytest.raises(ValueError):
            M.parse_hold(bad)
    h = M.HoldToTalk(CO, delay_s=0.15)
    assert h.flags(M.FLAG_CTRL, 0.0) is None and not h.waiting          # one of the two: nothing yet
    assert h.flags(CO, 0.1) is None and h.waiting
    assert not h.due(0.2, True) and h.due(0.25, True) and not h.due(0.3, True)   # once, after the delay
    assert h.flags(CO, 0.5) is None                                     # (the other modifier's event: still held)
    assert h.flags(M.FLAG_OPT, 1.0) == "stop" and h.flags(0, 1.1) is None        # one let go: the command ends
    # a shortcut is not a hold: the key comes before the delay is over
    h.flags(CO, 2.0)
    assert h.key() is None and not h.due(2.5, True)
    assert h.flags(0, 2.6) is None
    # ... or after it: the listening this hold started is given back
    h.flags(CO, 3.0)
    assert h.due(3.2, True) and h.key() == "cancel" and h.flags(0, 3.5) is None
    # nothing to listen with (no microphone in this run): the hold does nothing, its release stops nothing
    h.flags(CO, 4.0)
    assert not h.due(4.2, False) and not h.due(4.4, True) and h.flags(0, 4.5) is None
    # listening is already on (the shortcut left it on): the hold takes it over, the release ends the command
    h.flags(CO, 4.6)
    assert h.due(4.8, False, takeover=True) and h.took and h.flags(0, 4.9) == "stop" and not h.took
    # ... and a key while it has taken over gives the listening back as it was
    h.flags(CO, 4.91)
    assert h.due(4.95 + 0.15, False, takeover=True) and h.key() == "restore" and h.flags(0, 4.99 + 0.2) is None
    # a third modifier is not the hold
    assert h.flags(CO | M.FLAG_SHIFT, 5.0) is None and not h.waiting
    assert h.key() is None                                              # keys while nothing is held: nothing


class FakeFlags(FakeNSEvent):
    def __init__(self, flags, mark=0):
        super().__init__(M.EV_FLAGS_CHANGED, 0, flags)
        self.mark = mark

    def CGEvent(self):
        return {"mark": self.mark}


def _hold_shell(monkeypatch):
    eng, out = FakeEngine(), queue.Queue()
    eng.voice, eng.listens = object(), []

    def listen(on, flush=False, tail_s=0.0, held=False):
        if on and held:                                    # a hold starts on the first block of audio
            eng.cmds.append(E.command("listen", on=True))
        elif on:
            eng.unheld = getattr(eng, "unheld", 0) + 1     # the shortcut took the hold's listening over
        else:
            eng.listens.append((on, flush, tail_s))
        eng.tr.listening = on
    eng.listen = listen
    eng.primes = []
    eng.prime = lambda: eng.primes.append("open")
    eng.unprime = lambda: eng.primes.append("close")
    command = eng.command

    def cmd(c):
        command(c)
        if c.get("cmd") == "listen":
            eng.tr.listening = c["on"]
    eng.command = cmd
    sh = M.Shell(eng, out, hold="ctrl-opt")
    sh.AppKit, sh.Quartz = FakeAppKit, FakeQuartz
    sh.views = {"hud": FakeView(), "ring": FakeView()}
    sh.queues = {"hud": M.PageQueue(), "ring": M.PageQueue()}
    sh.panel, sh.hud, sh.ring = FakePanel(sh), sh.views["hud"], FakeRing()
    sh.update_menu = lambda: None
    sh.set_tick = lambda fast: None
    now = [100.0]
    monkeypatch.setattr(M.time, "monotonic", lambda: now[0])
    return sh, eng, now


def test_shell_listens_while_control_option_is_held_and_ends_the_command_on_release(monkeypatch):
    sh, eng, now = _hold_shell(monkeypatch)
    CO = M.FLAG_CTRL | M.FLAG_OPT
    sh.on_flags(FakeFlags(M.FLAG_CTRL))
    sh.on_flags(FakeFlags(CO))
    assert eng.primes == ["open"]                          # the microphone opens at once (it takes a moment)
    sh.drain()
    assert eng.cmds == []                                  # not yet: it may be Control-Option-Space
    now[0] += 0.2
    sh.drain()
    assert eng.cmds == [E.command("listen", on=True)]      # held alone: listening
    sh.drain()
    assert len(eng.cmds) == 1
    now[0] += 2.0
    assert MO.MODS_HELD.is_set()                           # typing and clicks wait for the release
    sh.on_flags(FakeFlags(M.FLAG_CTRL))                    # Option let go
    assert eng.listens == [(False, True, M.HOLD_TAIL_S)]   # the command ends: last words through, then off
    assert not MO.MODS_HELD.is_set()
    sh.on_flags(FakeFlags(0))
    assert len(eng.listens) == 1 and eng.primes == ["open"]   # the hold took the open microphone over
    # a quick tap of the two keys: opened, and closed again
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.05
    sh.on_flags(FakeFlags(0))
    assert eng.primes == ["open", "open", "close"] and len(eng.cmds) == 1
    now[0] += 1.0
    # fastcu's own events never count
    sh.on_flags(FakeFlags(CO, mark=SYNTHETIC_MARK))
    now[0] += 1.0
    sh.drain()
    assert len(eng.cmds) == 1


def test_a_shortcut_with_the_hold_keys_is_not_a_hold(monkeypatch):
    sh, eng, now = _hold_shell(monkeypatch)
    CO = M.FLAG_CTRL | M.FLAG_OPT
    # Control-Option-Space, pressed quickly: the toggle as before, and letting go stops nothing
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.05
    sh.on_shortcut("hot key")
    assert eng.cmds == [E.command("listen", on=True)]
    assert eng.primes == ["open", "close"]                 # opened for a hold that was a shortcut: closed
    now[0] += 1.0
    sh.drain()
    sh.on_flags(FakeFlags(0))
    assert eng.listens == [] and eng.tr.listening
    # ... pressed again, slowly, to stop: the hold takes the listening over for a moment, the shortcut gives it
    # back and stops it as always; letting the keys go then ends nothing
    now[0] += 1.0
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.3
    sh.drain()
    assert eng.cmds[-1] == E.command("listen", on=True) and len(eng.cmds) == 2 and sh.hold.took
    sh.on_shortcut("hot key")
    assert eng.stops == ["shortcut"] and eng.unheld == 1
    sh.on_flags(FakeFlags(0))
    assert eng.listens == []
    eng.tr.listening = False
    eng.cmds.pop()
    eng.unheld = 0
    # Control-Option-Space, pressed slowly: the hold had started listening; the shortcut keeps it on
    now[0] += 1.0
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.3
    sh.drain()
    assert eng.cmds[-1] == E.command("listen", on=True) and len(eng.cmds) == 2
    sh.on_shortcut("hot key")
    sh.on_flags(FakeFlags(0))
    assert len(eng.cmds) == 2 and eng.listens == [] and eng.stops == ["shortcut"] and eng.tr.listening
    assert eng.unheld == 1                                 # ... as its own: a pause ends a command again
    eng.tr.listening = False
    # another app's Control-Option key while the hold listens: given back
    now[0] += 1.0
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.3
    sh.drain()
    assert eng.tr.listening
    sh.on_key(FakeKey(123, "", CO, 0), local=False)
    assert eng.cmds[-1] == E.command("listen", on=False)
    sh.on_flags(FakeFlags(0))
    assert eng.listens == []
    # no hold keys asked for: no such thing
    assert M.Shell(FakeEngine(), queue.Queue()).hold is None


def test_the_hold_keys_never_open_the_microphone_in_text_mode(monkeypatch):
    sh, eng, now = _hold_shell(monkeypatch)
    CO = M.FLAG_CTRL | M.FLAG_OPT
    sh.on_flags(FakeFlags(CO))                             # Control-Option-T: opened ahead for a hold, closed again
    sh.on_text()
    assert eng.primes == ["open", "close"] and eng.texts == 1
    sh.on_flags(FakeFlags(0))
    sh.on_flags(FakeFlags(CO))
    now[0] += 1.0
    sh.drain()
    sh.on_flags(FakeFlags(0))
    assert eng.primes == ["open", "close"] and eng.cmds == [] and eng.listens == []


def test_a_hold_takes_over_listening_that_is_already_on(monkeypatch):
    """Lines said while holding Control-Option came out in pieces, cut at every
    pause, because listening had been left on (the shortcut) when the keys went down. The hold now takes the
    listening over: no pause ends the command, the release does, and listening goes off."""
    sh, eng, now = _hold_shell(monkeypatch)
    CO = M.FLAG_CTRL | M.FLAG_OPT
    eng.tr.listening = True                                # left on by Control-Option-Space
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.3
    sh.drain()
    assert eng.cmds == [E.command("listen", on=True)] and sh.hold.took       # (the fake's mark of listen(held=True))
    assert eng.primes == []                                # the microphone is open already: nothing to prime
    sh.on_flags(FakeFlags(0))
    assert eng.listens == [(False, True, M.HOLD_TAIL_S)] and not eng.tr.listening
    # another app's Control-Option key while it has taken over: listening is as it was (on, a pause ends a command)
    eng.tr.listening = True
    now[0] += 1.0
    sh.on_flags(FakeFlags(CO))
    now[0] += 0.3
    sh.drain()
    sh.on_key(FakeKey(123, "", CO, 0), local=False)
    assert eng.unheld == 1 and eng.tr.listening
    sh.on_flags(FakeFlags(0))
    assert len(eng.listens) == 1


def test_posting_waits_while_the_hold_keys_are_down():
    """What is typed or clicked while Control and Option are physically down could arrive with them."""
    assert MO.wait_mods_released() == 0.0                  # not held: no wait at all
    t, slept = [0.0], []

    def sleep(s):
        slept.append(s)
        t[0] += s
        if t[0] >= 0.5:
            MO.MODS_HELD.clear()                           # the shell saw the release
    MO.MODS_HELD.set()
    assert 0.5 <= MO.wait_mods_released(clock=lambda: t[0], sleep=sleep) < 0.6

    class Q:                                               # the system says: nothing is held (a release not seen)
        @staticmethod
        def CGEventSourceFlagsState(which):
            assert which == 1
            return 1 << 17                                 # Shift alone is not the hold
    MO.MODS_HELD.set()
    t[0] = 0.0
    assert MO.wait_mods_released(Q, clock=lambda: t[0], sleep=lambda s: None) == 0.0 and not MO.MODS_HELD.is_set()
    MO.MODS_HELD.set()                                     # never let go: posted anyway after the limit
    t[0] = 0.0

    def tick(s):
        t[0] += s
    assert MO.wait_mods_released(clock=lambda: t[0], sleep=tick) >= MO.MODS_WAIT_S
    MO.MODS_HELD.clear()


def test_the_menu_bar_status_dot_and_the_dock_icon():
    """No dot when not listening, a faint blue dot while listening, solid while acting; a Dock
    icon for the app (not the developer copy)."""
    assert M.status_dot("idle", False) is None and M.status_dot("stopped", False) is None
    assert M.status_dot("idle", True) == "faint" and M.status_dot("listening", True) == "faint"
    for st in ("thinking", "acting", "confirming"):
        assert M.status_dot(st, True) == "solid" and M.status_dot(st, False) == "solid"
    assert M.dock_icon({"OPENDIVE_APP": "1"}) and not M.dock_icon({})
    assert not M.dock_icon({"OPENDIVE_APP": "1", "FASTCU_DOCK": "0"}) and M.dock_icon({"FASTCU_DOCK": "1"})


def test_giving_the_keyboard_back_after_a_confirm_holds_screen_updates():
    """The panel must be ordered out and in
    (a non-activating panel stays key while another app is active); screen updates are held around it."""
    sh, eng, out = _shell()
    sh.visible, sh.panel.key = True, True
    seq = []
    sh.give_back_activation = lambda: seq.append("activate") or True
    sh.AppKit.NSDisableScreenUpdates = staticmethod(lambda: seq.append("hold"))
    sh.AppKit.NSEnableScreenUpdates = staticmethod(lambda: seq.append("release"))
    try:
        sh.relinquish_key()
    finally:
        del sh.AppKit.NSDisableScreenUpdates, sh.AppKit.NSEnableScreenUpdates
    assert seq == ["activate", "hold", "release"] and sh.panel.calls == ["orderOut", "orderFront"]
    sh.panel.calls.clear()
    sh.reorder_unkey()                               # no longer key: nothing to do
    assert sh.panel.calls == []
