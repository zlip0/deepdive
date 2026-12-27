"""What DeepDive can do on the Mac, one `Plan` per action. The Pilot (fastcu.live.sight) decides what to do.

    plan = hands.click(front, frame, "the Send button")      # nothing has happened yet
    result = hands.execute(plan, dry_run=False)

A Plan says what it would do, for the card and the log; `run` does it. Nothing here knows any app by name: what
an app is (a web browser, one that runs commands) is asked of macOS, and what an element is, of the element.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from .texts import alike, exact

DONE, FAILED, DRY_RUN, BLOCKED = "done", "failed", "dry_run", "blocked"
TEXT_FIELD_ROLES = ("AXTextField", "AXTextArea", "AXComboBox", "AXSearchField")
VALUE_ROLES = ("AXSlider", "AXIncrementor", "AXStepper", "AXValueIndicator")
UNDOS = 30                                # at most this many are pressed to get an earlier text back
SCAN_NODES = 5000                         # an app's elements are looked through breadth first, at most this many
BUSY = -25204                             # the app took it and is busy with it, as with a question of its own


@dataclass
class Result:
    status: str
    what: str
    reason: str = ""                      # why not
    note: str = ""                        # how it went, for the log
    ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status in (DONE, DRY_RUN)


@dataclass
class Plan:
    kind: str                             # click | drag | hover | scroll | type | key | command | app | web
    label: str                            # for the person: "Open Notes"
    what: str                             # for the log, in detail
    app: str = ""                         # the app it acts on, for the allow-list ("web" for a website)
    run: Callable[[], Result] | None = None
    rect: tuple | None = None             # where on the screen (x, y, w, h), for the log

    def done(self, note: str = "") -> Result:
        return Result(DONE, self.what, note=note)

    def failed(self, reason: str) -> Result:
        return Result(FAILED, self.what, reason)

    def does(self, fn, *args) -> "Plan":
        """One call that says nothing about how it went."""
        def run():
            fn(*args)
            return self.done()
        self.run = run
        return self


def web_address(said: str) -> str:
    """"example dot com slash help" -> "https://example.com/help"; "" when it does not read as an address."""
    s = said.strip()
    if re.match(r"https?://[a-z0-9]", s, re.I):
        return s
    s = f" {s.lower()} "
    for spoken, sign in ((" dot ", "."), (" slash ", "/"), (" colon ", ":"), (" dash ", "-")):
        s = s.replace(spoken, sign)
    s = s.replace(" ", "")
    return "https://" + s if re.fullmatch(r"[a-z0-9][a-z0-9-]*(\.[a-z0-9-]+)+(:\d+)?([/?#]\S*)?", s) else ""


def frame_of(ops, el) -> tuple | None:
    """(x, y, w, h) of an element on the screen."""
    if el is None:
        return None
    pos, size = ops.attr(el, "AXPosition"), ops.attr(el, "AXSize")
    try:
        x, y, w, h = float(pos[0]), float(pos[1]), float(size[0]), float(size[1])
    except (TypeError, IndexError, ValueError):
        return None
    return (x, y, w, h) if w >= 4 and h >= 4 else None


def middle(frame) -> tuple[float, float]:
    return frame[0] + frame[2] / 2, frame[1] + frame[3] / 2


def _number(text: str) -> float | None:
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*%?\s*", text)
    return float(m.group(1)) if m else None


class Hands:
    def __init__(self, ops, allow_apps: set[str] | None = None):
        """ops: fastcu.live.macos.MacOps. allow_apps: the only apps it may act on; None: all."""
        self.ops = ops
        self.allow = {a.casefold() for a in allow_apps} if allow_apps else None
        self._asked_for_web: set = set()

    def allowed(self, plan: Plan) -> bool:
        return self.allow is None or plan.app.casefold() in self.allow

    def execute(self, plan: Plan, dry_run: bool = True) -> Result:
        t = time.perf_counter()
        if not self.allowed(plan):
            r = Result(BLOCKED, plan.what, f"{plan.app!r} is not in the allowed apps")
        elif dry_run:
            r = Result(DRY_RUN, plan.what)
        else:
            try:
                r = plan.run()
            except Exception as e:                 # noqa: BLE001 - one action that fails never takes the session down
                r = plan.failed(f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)
        r.ms = round((time.perf_counter() - t) * 1000, 1)
        return r

    # -- the mouse
    def click(self, front: dict, frame, what: str, count: int = 1, button: str = "left", held: int = 0) -> Plan:
        x, y = middle(frame)
        verb = "Right-click" if button == "right" else "Double-click" if count == 2 else "Click"
        p = Plan("click", f"{verb}: {what}", f"{verb.lower()} at {x:.0f}, {y:.0f}", front.get("name", ""), rect=tuple(frame))
        if (count, button, held) == (1, "left", 0):
            return p.does(self.ops.click, x, y)
        return p.does(self.ops.mouse_click, x, y, button, count, held)

    def drag(self, front: dict, start, end, what: str, held: int = 0) -> Plan:
        p = Plan("drag", f"Drag: {what}", "drag from {:.0f}, {:.0f} to {:.0f}, {:.0f}".format(*start, *end), front.get("name", ""))
        return p.does(self.ops.drag, start, end, held)

    def hover(self, front: dict, at, what: str) -> Plan:
        p = Plan("hover", f"Point at: {what}", "point at {:.0f}, {:.0f}".format(*at), front.get("name", ""))
        return p.does(self.ops.mouse_move, *at)

    def scroll_at(self, front: dict, at, way: str, what: str) -> Plan:
        p = Plan("scroll", f"Scroll {way}: {what}", f"scroll {way} at {at[0]:.0f}, {at[1]:.0f}", front.get("name", ""))
        return p.does(self.ops.scroll_by, *at, way, 400)

    def scroll(self, front: dict, way: str) -> Plan:
        """The window in front: about a screenful "up" or "down", or to its "top" or "bottom"."""
        p = Plan("scroll", f"Scroll {'to the ' if way in ('top', 'bottom') else ''}{way}", f"scroll {way}", front.get("name", ""))

        def run():
            if self.ops.is_browser(front):         # a web page moves by its own keys: wheel events left some where they were
                key = {"down": "page_down", "up": "page_up", "top": "home", "bottom": "end"}[way]
                self.ops.key(key)
                return p.done(key)
            return p.done(self._wheel(front, way))
        p.run = run
        return p

    def _wheel(self, front: dict, way: str) -> str:
        area = self._scroll_area(front)
        at = middle(area) if area else (None, None)
        page = max(200.0, min(1200.0, 0.75 * area[3])) if area else 500.0
        if way in ("up", "down"):
            self.ops.scroll_by(*at, way, page)
        else:
            for i in range(8):
                self.ops.scroll_by(*(at if i == 0 else (None, None)), "up" if way == "top" else "down", 4 * page)
        return "at {:.0f}, {:.0f}".format(*at) if area else "at the pointer"

    def wheel(self, front: dict, way: str) -> Plan | None:
        """After `scroll` moved nothing: a page that scrolls a part of itself may not take the keys. None when it was the wheel already."""
        if not self.ops.is_browser(front):
            return None
        p = Plan("scroll", f"Scroll {'to the ' if way in ('top', 'bottom') else ''}{way}", f"scroll {way} with the wheel", front.get("name", ""))
        p.run = lambda: p.done(self._wheel(front, way))
        return p

    # -- keys, apps, websites
    def key(self, front: dict, combo: str, label: str = "") -> Plan:
        p = Plan("key", label or f"Press {combo}", f"press {combo}", front.get("name", ""))
        return p.does(self.ops.key, combo)

    def command(self, front: dict, command) -> Plan:
        """A command of the app's menus (fastcu.mac.menus.Command), chosen without opening the menu."""
        p = Plan("command", f"Choose {command.path[-1]}", "choose " + " > ".join(command.path), front.get("name", ""))

        def run():
            err = self.ops.press_command(command.el)
            return p.done() if err in (0, BUSY) else p.failed(f"the app did not take that command (error {err})")
        p.run = run
        return p

    def open_app(self, app: dict) -> Plan:
        name, target = app["name"], app.get("path") or app["name"]
        p = Plan("app", f"Open {name}", f"open {target}", name)

        def run():
            f = self.ops.activate(target) or {}
            if not f.get("no_front"):              # opened from Mission Control, it is in front, but stays covered
                for _ in range(4):                 # (it may be closing: a key too many would reach the app)
                    if not self.ops.overview():
                        break
                    self.ops.wait(0.2)
                else:
                    self.ops.key("esc")
            same = f.get("no_front") or (f.get("name") or "").casefold() == name.casefold() or \
                (app.get("bundle_id") and f.get("bundle_id") == app["bundle_id"])
            return p.done() if same else p.failed("the app did not come to the front")
        p.run = run
        return p

    def open_url(self, url: str, label: str) -> Plan:
        p = Plan("web", label, f"open {url} in the browser", "web")
        p.run = lambda: self._ran(p, self.ops.run(["/usr/bin/open", url]))
        return p

    @staticmethod
    def _ran(p: Plan, r) -> Result:
        return p.done() if r.returncode == 0 else p.failed((r.stderr or r.stdout or "").strip()[:200])

    # -- typing
    def type(self, front: dict, text: str) -> Plan:
        """Into the field that has the keyboard. No Return at the end."""
        short = text if len(text) <= 48 else text[:47].rstrip() + "…"
        p = Plan("type", f"Type “{short}”", f"type {text!r}", front.get("name", ""))
        p.run = lambda: self._type(p, front, text)
        return p

    def text_here(self, front: dict) -> tuple | None:
        """(the field that has the keyboard, its text or None when it can't be read). None when that is no text to keep: no
        field, a password, or a field that holds one value, such as a search or an address."""
        o = self.ops
        el = o.focused_element(front.get("pid"))
        role = o.attr(el, "AXRole") if el is not None else None
        if role not in ("AXTextField", "AXTextArea") or o.attr(el, "AXSubrole") in ("AXSecureTextField", "AXSearchField") or \
                (o.is_browser(front) and not self._in_page(el)):
            return None
        value = o.attr(el, "AXValue")
        return el, value if isinstance(value, str) else None

    def put_back(self, front: dict, el, text: str) -> Plan:
        """The earlier text of the field that has the keyboard: by the app's own undo, which keeps its look, else written anew."""
        p = Plan("type", "Put back the earlier text", "put back the earlier text", front.get("name", ""))

        def run():
            o, now, still = self.ops, self.ops.attr(el, "AXValue"), 0
            for _ in range(UNDOS):
                if exact(now, text):
                    return p.done("undone")
                o.key("cmd-z")
                o.wait(0.1)
                was, now = now, o.attr(el, "AXValue")
                still = still + 1 if now == was else 0
                if still == 2 or not isinstance(now, str):
                    break
            if exact(now, text):
                return p.done("undone")
            if (self.text_here(front) or (None,))[0] != el:
                return p.failed("the keyboard left the field")
            o.key("cmd-a")
            o.wait(0.1)
            if text.strip():
                self._type(p, front, text)
            else:
                o.key("delete")
                o.wait(0.1)
            return p.done("written") if alike(o.attr(el, "AXValue"), text) else p.failed("it could not be put back exactly")
        p.run = run
        return p

    def _type(self, p: Plan, front: dict, text: str) -> Result:
        o, pid = self.ops, front.get("pid")
        el = o.focused_element(pid)
        if el is not None and o.attr(el, "AXRole") in VALUE_ROLES and _number(text) is not None:
            err = o.set_attr(el, "AXValue", _number(text))         # a slider or a stepper takes the number
            return p.done("value set") if err == 0 else p.failed(f"could not set the value (error {err})")
        el, why = self._field(pid)
        if el is None:
            return p.failed(why)
        in_page = self._in_page(el)
        if o.attr(el, "AXRole") == "AXComboBox" or (not in_page and o.is_browser(front)):
            o.key("cmd-a")                         # it holds one value, such as a size or an address: replaced
            return self._keys(p, el, text)
        before = o.attr(el, "AXValue")
        if in_page or not isinstance(before, str):
            return self._keys(p, el, text)         # what a web page or a silent field is told otherwise may never show
        sel = o.selection(el)
        text = ("" if text[:1].isspace() else self._gap(el, before, sel)) + self._without_ending(el, before, sel, text)
        if o.set_attr(el, "AXSelectedText", text) != 0:
            return self._keys(p, el, text)
        for pause in (0, 0.15, 0.25):              # some fields show it late; keys now would type it twice
            if pause:
                o.wait(pause)
            if o.attr(el, "AXValue") != before:
                return p.done("inserted")
        return self._keys(p, el, text)             # the field took the call and did nothing

    def _keys(self, p: Plan, el, text: str) -> Result:
        """Typed as a person does. A line break is a press of Return: inside a key event some apps typed the text twice."""
        for i, line in enumerate(text.split("\n")):
            if i:
                self.ops.key("return")
            if line:
                self.ops.type_text(line)
        self.ops.wait(0.1)
        got = self.ops.attr(el, "AXValue")
        return p.done("typed" if isinstance(got, str) and text.strip() in got else "typed, could not be read back")

    def _without_ending(self, el, value: str, sel, text: str) -> str:
        """Only the name of a file is selected when it is edited, not its ending: that is not typed a second time."""
        if sel is None or sel[0] != 0 or sel[1] <= 0 or self.ops.attr(el, "AXRole") != "AXTextField":
            return text
        left = value.encode("utf-16-le")[2 * sel[1]:].decode("utf-16-le", errors="ignore")
        return text[:-len(left)] if left.startswith(".") and len(text) > len(left) and text.lower().endswith(left.lower()) else text

    def _gap(self, el, value: str, sel) -> str:
        """What separates new text from the text before the caret: a line break at the end of a document, else a space."""
        if sel is None or sel[0] <= 0:
            return ""
        units = value.encode("utf-16-le")
        if 2 * sel[0] > len(units):
            return ""
        before = units[2 * (sel[0] - 1): 2 * sel[0]].decode("utf-16-le", errors="ignore")
        if before.isspace():
            return ""
        at_end = sel[1] == 0 and 2 * sel[0] == len(units)
        return "\n" if at_end and self.ops.attr(el, "AXRole") == "AXTextArea" else " "

    def in_a_list(self, front: dict) -> bool:
        """Is the text that is being edited an entry of a list or table of the app, such as the name of a file? Not so in a web page."""
        o = self.ops
        el = o.focused_element(front.get("pid"))
        if el is None or o.attr(el, "AXRole") != "AXTextField" or self._in_page(el):
            return False
        for _ in range(4):
            el = o.attr(el, "AXParent")
            if el is None:
                return False
            if o.attr(el, "AXRole") in ("AXRow", "AXCell", "AXOutline", "AXTable", "AXList", "AXBrowser"):
                return True
        return False

    def _field(self, pid) -> tuple:
        """(the text field that has the keyboard, ""), or (None, why). No other one is ever picked."""
        el = self.ops.focused_element(pid)
        if el is not None and self.ops.attr(el, "AXRole") in TEXT_FIELD_ROLES:
            return el, ""
        return None, "no text field has the keyboard; click into one first"

    # -- looking at the app's elements (on this Mac only)
    def _window(self, front: dict):
        """The front window of the app. A web-based app is first asked, once, to describe what its pages hold."""
        o, pid = self.ops, front.get("pid")
        if pid is None:
            return None
        app = o.app_element(pid)
        if pid not in self._asked_for_web:
            self._asked_for_web.add(pid)
            for name in ("AXManualAccessibility", "AXEnhancedUserInterface"):
                if o.set_attr(app, name, True) == 0:
                    break
        got = o.attrs(app, ("AXFocusedWindow", "AXMainWindow"))
        return got.get("AXFocusedWindow") or got.get("AXMainWindow")

    def _scroll_area(self, front: dict) -> tuple | None:
        """The frame of the largest scrolling part of the window in front, else of the window."""
        win = self._window(front)
        if win is None:
            return None
        areas = [frame_of(self.ops, e) for e in self._all(win, lambda e: self.ops.attr(e, "AXRole") == "AXScrollArea", 400, 8)]
        return max((f for f in areas if f), key=lambda f: f[2] * f[3], default=None) or frame_of(self.ops, win)

    def _all(self, root, want, limit: int = SCAN_NODES, most: int = 12) -> list:
        """The elements under `root` that `want` accepts, breadth first."""
        todo, seen, hits = [root], 0, []
        while todo and seen < limit and len(hits) < most:
            el = todo.pop(0)
            seen += 1
            if el is None:
                continue
            if want(el):
                hits.append(el)
            todo.extend(self.ops.attr(el, "AXChildren") or [])
        return hits

    def _in_page(self, el, levels: int = 160) -> bool:
        """Is it inside a web page (also one an app is made of)?"""
        for _ in range(levels):
            if el is None:
                return False
            if self.ops.attr(el, "AXRole") == "AXWebArea":
                return True
            el = self.ops.attr(el, "AXParent")
        return False
