"""fastcu.live.hands on a made-up Mac: what each action does to it, and what is asked first."""
import pytest

from fake_macos import World, element
from fastcu.live import hands as H
from fastcu.live import macos
from fastcu.mac import ax

WINDOW = {"role": "AXWindow", "title": "Doc", "frame": [100, 100, 600, 400]}


def field(role="AXTextField", **kw):
    return {"role": role, "frame": [120, 120, 200, 24], **kw}


@pytest.fixture
def mac(monkeypatch):
    w = World()
    w.install(monkeypatch)
    clock = [0.0]

    def tick():
        clock[0] += 0.05
        return clock[0]
    monkeypatch.setattr(H.time, "monotonic", tick)

    def at(name="Pages", bundle="x.pages", window=None, focused=None):
        w.add_app(name, bundle, 500, window=window or WINDOW, focused=focused, front=True)
        ops = macos.MacOps(ax.MacReader())
        return H.Hands(ops), ops.front()
    w.at = at
    return w


def do(hands, plan, **kw):
    return hands.execute(plan, dry_run=False, **kw)


def pressed(mac):
    return [(e["key"], e["flags"] & ~(macos.FN | macos.PAD)) for e in mac.events if e.get("down") and "text" not in e]


def test_nothing_happens_until_it_is_executed_and_never_in_a_dry_run(mac):
    h, front = mac.at()
    plan = h.click(front, (10, 10, 20, 20), "the icon")
    assert (plan.label, plan.rect, mac.events) == ("Click: the icon", (10, 10, 20, 20), [])
    assert h.execute(plan).status == H.DRY_RUN and mac.events == []
    assert do(h, plan).status == H.DONE and [e["pos"] for e in mac.events] == [(20.0, 20.0)] * 2


def test_clicks_of_every_kind(mac):
    h, front = mac.at()
    f = (10, 10, 20, 20)
    do(h, h.click(front, f, "it", button="right"))
    assert [e["mouse"] for e in mac.events] == [3, 4]
    mac.events.clear()
    do(h, h.click(front, f, "it", count=2, held=1 << 17))
    assert len(mac.events) == 4 and all(e["flags"] == 1 << 17 for e in mac.events)
    mac.events.clear()
    do(h, h.drag(front, (0, 0), (100, 50), "the file"))
    kinds = [e["mouse"] for e in mac.events]
    assert kinds[:2] == [5, 1] and kinds[-1] == 2 and set(kinds[2:-1]) == {6} and mac.events[-1]["pos"] == (100.0, 50.0)


def test_only_the_allowed_apps(mac):
    _, front = mac.at()
    h = H.Hands(macos.MacOps(ax.MacReader()), allow_apps={"pages", "web"})
    assert do(h, h.key(front, "cmd-s")).status == H.DONE and do(h, h.open_url("https://a.b", "Open a.b")).status == H.DONE
    assert do(h, h.open_app({"name": "Notes"})).status == H.BLOCKED
    assert mac.opened == []


def test_an_action_that_breaks_is_a_failure_not_a_crash(mac):
    h, front = mac.at()
    r = do(h, h.key(front, "cmd-nokey"))
    assert r.status == H.FAILED and "cannot press" in r.reason


# -- typing

def test_text_goes_in_at_the_caret_with_a_space_before_it(mac):
    h, front = mac.at(focused=field(value="Dear Sam", selection=(8, 0)))
    assert do(h, h.type(front, "hello")).ok
    assert ("AXSelectedText", " hello") in [(n, v) for _, n, v in mac.set_calls]
    mac.set_calls.clear()
    h, front = mac.at(focused=field("AXTextArea", value="Dear Sam", selection=(8, 0)))        # a document: a new line
    do(h, h.type(front, "hello"))
    assert ("AXSelectedText", "\nhello") in [(n, v) for _, n, v in mac.set_calls]


    for text in ("\nhello", " hello"):                                                       # it brings its own: no empty line in between
        mac.set_calls.clear()
        h, front = mac.at(focused=field("AXTextArea", value="Dear Sam", selection=(8, 0)))
        do(h, h.type(front, text))
        assert ("AXSelectedText", text) in [(n, v) for _, n, v in mac.set_calls]


def test_the_ending_of_a_file_is_not_typed_twice(mac):
    """Return selects "notes" of "notes.txt", and "ideas.txt" was typed over that: ideas.txt.txt (25 December)."""
    for role, value, sel, text, want in (("AXTextField", "notes.txt", (0, 5), "ideas.txt", "ideas"), ("AXTextField", "notes.txt", (0, 9), "ideas.txt", "ideas.txt"),
                                         ("AXTextField", "notes.txt", (0, 5), "ideas.md", "ideas.md"), ("AXTextField", "notes.txt", (0, 5), "ideas", "ideas"),
                                         ("AXTextArea", "One. Two.", (0, 8), "Three.", "Three."), ("AXTextField", "\U0001f600a.TXT", (0, 3), "b.txt", "b")):
        mac.set_calls.clear()
        h, front = mac.at(focused=field(role, value=value, selection=sel))
        do(h, h.type(front, text))
        assert ("AXSelectedText", want) in [(n, v) for _, n, v in mac.set_calls], (value, text)


def test_an_entry_of_a_list_is_known_but_not_one_in_a_web_page(mac):
    for role, holds, want in (("AXTextField", ("AXCell", "AXRow"), True), ("AXTextField", ("AXGroup", "AXWindow"), False),
                              ("AXTextArea", ("AXCell",), False), ("AXTextField", ("AXCell", "AXWebArea"), False)):
        h, front = mac.at(focused=field(role, value="Reports"))
        el = h.ops.focused_element(500)
        for r in holds:
            el.attrs["AXParent"] = el = element({"role": r}, 500)
        assert h.in_a_list(front) is want, (role, holds)


def test_a_field_that_took_the_text_and_did_nothing_gets_it_as_keys(mac):
    h, front = mac.at(focused=field(value="", selection=(0, 0)))
    assert do(h, h.type(front, "one\ntwo")).ok and mac.field() == "one\ntwo"                  # a line break is Return


def test_an_address_bar_is_replaced_and_a_web_page_gets_keys(mac):
    h, front = mac.at("Brave Browser", "com.brave.Browser", focused=field(value="https://old.example"))
    do(h, h.type(front, "news"))
    assert pressed(mac)[0] == macos.parse_combo("cmd-a") and mac.field() == "news"
    mac.events.clear(), mac.set_calls.clear()
    h, front = mac.at("Brave Browser", "com.brave.Browser", focused=field(value=""))
    h.ops.focused_element(500).attrs["AXParent"] = element({"role": "AXWebArea"}, 500)
    assert do(h, h.type(front, "hello")).ok and mac.field() == "hello" and pressed(mac) == []
    assert "AXSelectedText" not in [n for _, n, _ in mac.set_calls]


def test_a_slider_takes_the_number(mac):
    h, front = mac.at(focused={"role": "AXSlider", "value": 3})
    assert do(h, h.type(front, "40%")).ok and (500, "AXValue", 40.0) in mac.set_calls and mac.events == []


def test_no_field_is_ever_guessed(mac):
    two = {**WINDOW, "children": [field(title="a"), field(title="b")]}
    for window in (WINDOW, two, {**WINDOW, "children": [field(value="")]}):                 # not even the only one
        h, front = mac.at(window=window)
        r = do(h, h.type(front, "hello"))
        assert r.status == H.FAILED and "no text field has the keyboard" in r.reason and mac.field() == "" and mac.set_calls == []


# -- scrolling, windows, apps, the web

def test_scrolling(mac):
    area = {**WINDOW, "children": [{"role": "AXScrollArea", "frame": [100, 150, 600, 300]}]}
    h, front = mac.at(window=area)
    assert do(h, h.scroll(front, "down")).ok
    assert mac.events[0]["pos"] == (400.0, 300.0) and sum(e["scroll"][0] for e in mac.events[1:]) == pytest.approx(-225, abs=10)
    mac.events.clear()
    h, front = mac.at("Brave Browser", "com.brave.Browser", window=area)                      # a web page moves by its keys
    do(h, h.scroll(front, "bottom"))
    assert pressed(mac) == [macos.parse_combo("end")]


def test_opening_an_app(mac):
    h, _ = mac.at()
    mac.launchable["Notes"] = ("com.apple.Notes", 700)
    assert do(h, h.open_app({"name": "Notes", "bundle_id": "com.apple.Notes"})).ok and mac.opened == ["Notes"]
    assert do(h, h.open_app({"name": "Nowhere"})).status == H.FAILED


def test_arrows_and_function_keys_come_as_from_a_real_keyboard(mac):
    """Control-Up did not open Mission Control, 9 times of 9 (25 December): macOS wants the Fn flag that a keyboard adds by itself."""
    h, front = mac.at()
    for combo, own in (("ctrl-up", macos.FN | macos.PAD), ("page_down", macos.FN), ("f3", macos.FN), ("cmd-t", 0), ("return", 0)):
        mac.events.clear()
        macos.POSTED.items.clear()
        do(h, h.key(front, combo))
        code, flags = macos.parse_combo(combo)
        assert [(e["key"], e["flags"]) for e in mac.events] == [(code, flags | own)] * 2, combo
        assert macos.POSTED.claim("key", code, flags)                                        # known as its own, by the modifiers alone


def test_the_web(mac):
    h, _ = mac.at()
    do(h, h.open_url("https://a.b/c?d=e", "Open a.b"))
    assert mac.ran == [["/usr/bin/open", "https://a.b/c?d=e"]]
    mac.tool_result["open"] = (1, "", "no application")
    r = do(h, h.open_url("https://a.b", "Open a.b"))
    assert r.status == H.FAILED and r.reason == "no application"


def test_nothing_is_typed_or_clicked_while_the_screen_is_locked(mac, monkeypatch):
    h, front = mac.at(focused=field(value=""))
    monkeypatch.setattr(macos, "screen_off", lambda Q=None: "the screen is locked")
    for plan in (h.type(front, "secret"), h.click(front, (0, 0, 9, 9), "x"), h.key(front, "return"), h.open_app({"name": "Notes"})):
        r = do(h, plan)
        assert r.status == H.FAILED and "locked" in r.reason, plan.label
    assert mac.events == mac.ran == mac.opened == []


def test_a_process_that_ended_is_known():
    import os
    import subprocess
    import sys

    from fastcu.mac.ax import MacReader
    p = subprocess.Popen([sys.executable, "-c", ""])
    p.wait()
    assert MacReader.runs(os.getpid()) and MacReader.runs(1) and not MacReader.runs(p.pid)
