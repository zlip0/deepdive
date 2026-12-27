"""The only part of DeepDive that acts on the Mac: clicks, keys, `open`.

What to do is decided elsewhere (fastcu.live.sight, fastcu.live.hands). Every pyobjc import is lazy; tests run this against
the simulated Mac of tests/fake_macos.py.
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from collections import deque

from ..mac import menus
from ..mac.ax import plain

# US ANSI virtual key codes (Carbon kVK_*)
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40,
    "n": 45, "m": 46, "return": 36, "tab": 48, "space": 49, "delete": 51, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126, "f11": 103,
    "forward_delete": 117, "home": 115, "end": 119, "page_up": 116, "page_down": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f12": 111, "minus": 27, "equal": 24, "left_bracket": 33, "right_bracket": 30, "quote": 39, "semicolon": 41,
    "backslash": 42, "comma": 43, "slash": 44, "period": 47, "grave": 50,
}
FLAGS = {"shift": 1 << 17, "ctrl": 1 << 18, "opt": 1 << 19, "cmd": 1 << 20}
FN, PAD = 1 << 23, 1 << 21           # kCGEventFlagMaskSecondaryFn, kCGEventFlagMaskNumericPad
ARROWS = tuple(KEYCODES[k] for k in ("left", "right", "down", "up"))
FN_KEYS = tuple(KEYCODES[k] for k in ("forward_delete", "home", "end", "page_up", "page_down", *(f"f{i}" for i in range(1, 13))))
# Every event this module posts carries this value in its kCGEventSourceUserData field (field 42), so that
# a listener (the interface's "your input takes control back" monitor, fastcu/ui/mac.py) can tell fastcu's
# own synthetic key and mouse events from the person's. ASCII "fcu1".
SYNTHETIC_MARK = 0x66637531


def mark(Q, ev):
    """Tag a CGEvent as fastcu's own (no-op where Quartz lacks the call, e.g. the test fakes)."""
    setf = getattr(Q, "CGEventSetIntegerValueField", None)
    if setf is not None and ev is not None:
        setf(ev, getattr(Q, "kCGEventSourceUserData", 42), SYNTHETIC_MARK)
    return ev


class PostedEvents:
    """The second, independent way to tell fastcu's own input from the person's (the first is SYNTHETIC_MARK,
    which nobody has yet seen survive a post at the HID level into an NSEvent global monitor).

    Every key-down and mouse-down this module posts is recorded here, just BEFORE it is posted: kind ("key" |
    "mouse"), key code, modifier flags, the characters it carries (type_text) or None, the location (clicks,
    top-left global points), the time. A listener that sees a key-down or mouse-down calls `claim`: the event
    is fastcu's own when an unclaimed record of the last `window_s` seconds matches it (same kind; keys: same
    key code, same flags, the same characters when the record has them; clicks: within 3 points). A claimed
    record explains exactly one observed event, so fastcu's own typing cannot hide more key presses than it
    posted.

    Residual risk (stated, not hidden): a real key press within `window_s` of a posted one with the same key
    code, flags and characters (e.g. the person presses Delete while fastcu backspaces, or types the same
    single character fastcu just typed and fastcu's own event never reached the listener) is taken for
    fastcu's own and does not take control back. A press of any other key, or a click anywhere else, does.

    Thread-safe: records come from the engine thread, claims from the AppKit main thread. Nothing reads this
    unless the interface is running; recording costs a deque append per posted event."""

    def __init__(self, window_s: float = 0.35, clock=time.monotonic, maxlen: int = 512):
        self.window_s, self.clock = window_s, clock
        self.items: deque = deque(maxlen=maxlen)
        self.lock = threading.Lock()

    def record(self, kind: str, code: int | None = None, flags: int = 0, chars: str | None = None,
               loc: tuple[float, float] | None = None) -> None:
        with self.lock:
            self.items.append({"t": self.clock(), "kind": kind, "code": code, "flags": flags, "chars": chars,
                               "loc": loc})

    def claim(self, kind: str, code: int | None = None, flags: int = 0, chars: str | None = None,
              loc: tuple[float, float] | None = None, now: float | None = None) -> bool:
        """Is this observed event one fastcu just posted? Removes the matching record (oldest first)."""
        now = self.clock() if now is None else now
        with self.lock:
            while self.items and now - self.items[0]["t"] > self.window_s:
                self.items.popleft()
            for i, r in enumerate(self.items):
                if r["kind"] != kind or r["t"] > now + 0.05:
                    continue
                if kind == "key":
                    if r["code"] != code or (r["flags"] or 0) != (flags or 0):
                        continue
                    if r["chars"] is not None and chars is not None and r["chars"] != chars:
                        continue
                elif kind == "mouse":
                    if r["loc"] is None or loc is None or abs(r["loc"][0] - loc[0]) > 3 or abs(r["loc"][1] - loc[1]) > 3:
                        continue
                del self.items[i]
                return True
            return False


POSTED = PostedEvents()


class ScreenLocked(RuntimeError):
    """The screen is locked or the display is asleep: nothing is posted or done (a key would go to the
    password field, or happen where nobody sees it)."""

    def __init__(self, what: str = "act", why: str = "the screen is locked"):
        self.why = why
        super().__init__(f"{why}: did not {what}")


def screen_off(Q=None) -> str:
    """Why nothing may be done now: "the screen is locked" (lock screen, or a screen saver with a password),
    "the display is asleep", or "" (go ahead). ~0.1 ms. "" when it cannot be read (a fake Quartz in tests,
    no window server)."""
    try:
        if Q is None:
            import Quartz as Q                 # noqa: N811
        fn = getattr(Q, "CGSessionCopyCurrentDictionary", None)
        d = fn() if fn is not None else None
        if d and d.get("CGSSessionScreenIsLocked"):
            return "the screen is locked"
        asleep, main = getattr(Q, "CGDisplayIsAsleep", None), getattr(Q, "CGMainDisplayID", None)
        if asleep is not None and main is not None and asleep(main()):
            return "the display is asleep"
    except Exception:
        pass
    return ""


def post(Q, ev, kind: str | None = None, code: int | None = None, flags: int = 0, chars: str | None = None,
         loc: tuple[float, float] | None = None, tap=None) -> None:
    """Mark, record (key-downs and mouse-downs: `kind` given) and post one CGEvent at the HID level.
    Refused while the screen is locked (ScreenLocked): typed text would land in the password field."""
    why = screen_off(Q)
    if why:
        raise ScreenLocked("post input", why)
    if kind is not None:
        POSTED.record(kind, code, flags, chars, loc)
    Q.CGEventPost(Q.kCGHIDEventTap if tap is None else tap, mark(Q, ev))


def parse_combo(combo: str) -> tuple[int, int]:
    """"ctrl-cmd-space" -> (virtual key code, CGEvent flags)."""
    parts = combo.lower().split("-")
    key, mods = parts[-1], parts[:-1]
    if key not in KEYCODES or any(m not in FLAGS for m in mods):
        raise ValueError(f"cannot press {combo!r}")
    flags = 0
    for m in mods:
        flags |= FLAGS[m]
    return KEYCODES[key], flags


def own_flags(code: int) -> int:
    """What a real keyboard sends along with this key by itself. Without it macOS takes no arrow for one of its own shortcuts, such as
    the one for Mission Control."""
    return FN | PAD if code in ARROWS else FN if code in FN_KEYS else 0


def utf16_chunks(text: str, units: int = 20) -> list[str]:
    """`text` cut into pieces of at most `units` UTF-16 code units, never inside a character."""
    out, cur, n = [], "", 0
    for ch in text:
        w = 2 if ord(ch) > 0xFFFF else 1
        if n + w > units and cur:
            out.append(cur)
            cur, n = "", 0
        cur, n = cur + ch, n + w
    if cur:
        out.append(cur)
    return out


MOUSE_BUTTONS = ("left", "right")


# what takes a click as a whole, whatever it is made of
PARTS = frozenset(("AXButton", "AXCell", "AXCheckBox", "AXComboBox", "AXDisclosureTriangle", "AXDockItem", "AXIncrementor", "AXLink", "AXMenuBarItem",
                   "AXMenuButton", "AXMenuItem", "AXPopUpButton", "AXRadioButton", "AXRow", "AXSearchField", "AXSlider", "AXStepper",
                   "AXTextArea", "AXTextField"))

# the buttons and fields that DeepSeek is told of, and what each kind is called there
CONTROLS = {"AXButton": "button", "AXMenuButton": "dropdown", "AXPopUpButton": "dropdown", "AXCheckBox": "checkbox", "AXRadioButton": "choice",
            "AXMenuItem": "option", "AXTextField": "field", "AXTextArea": "field", "AXSearchField": "field", "AXComboBox": "field", "AXSlider": "slider",
            "AXIncrementor": "stepper", "AXStepper": "stepper", "AXDisclosureTriangle": "arrow"}
WINDOW_BUTTONS = {"AXCloseButton": "close this window", "AXMinimizeButton": "minimize this window", "AXZoomButton": "zoom this window",
                  "AXFullScreenButton": "full screen for this window"}           # these have no name of their own
FIELDS = ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox")
LISTS = ("AXRow", "AXCell", "AXOutline", "AXTable", "AXList", "AXBrowser")


DOCK = "com.apple.dock"
OVERVIEW = ("com.apple.WindowManager", DOCK)       # what shows Mission Control: in macOS 27 the first, before it the Dock


class MacOps:
    """Operations on the Mac, over a fastcu.mac.ax.MacReader (its AX backend and app helpers)."""

    def __init__(self, reader):
        self.reader = reader
        self.ax = reader.ax
        self.AS = reader.ax.AS
        self._browsers: set | None = None
        self._known: dict[str, int] = {}           # the pids of the Dock and of what shows Mission Control

    # -- reading (what the executors check before and after acting)
    def front(self) -> dict | None:
        return self.reader.front()

    def runs(self, pid: int) -> bool:
        return self.reader.runs(pid)

    def open_apps(self) -> list[str]:
        """The names of the apps that are open, those in the Dock."""
        return [a["name"] for a in self.reader.running_apps() if a.get("regular") and a["name"]]

    def front_window(self, pid: int):
        """The window in front of this app, to ask later whether it was closed."""
        return self.ax.attr_raw(self.ax.app_element(pid), "AXFocusedWindow") if pid else None

    def closed(self, window) -> bool:
        return window is not None and self.ax.closed(window)

    # -- the Dock and Mission Control lie over every app, and no app tells of them
    def _process(self, bundle_id: str) -> int | None:
        pid = self._known.get(bundle_id)
        if pid is None or not self.reader.runs(pid):
            self._known = {a["bundle_id"]: a["pid"] for a in self.reader.running_apps() if a["bundle_id"] in (DOCK, *OVERVIEW)}
        return self._known.get(bundle_id)

    def _overview(self) -> int | None:
        """The process that shows Mission Control now."""
        for pid in filter(None, map(self._process, OVERVIEW)):
            for one in self.ax.attr_raw(self.ax.app_element(pid), "AXChildren") or []:
                if str(self.attr(one, "AXIdentifier") or "").split(".")[0] == "mc":
                    return pid
        return None

    def overview(self) -> bool:
        """Does Mission Control cover the windows now?"""
        try:
            return self._overview() is not None
        except Exception:                          # noqa: BLE001 - it tells nothing
            return False

    def on_top(self, x: float, y: float) -> dict | None:
        """The icon of the Dock at this point, or the window that Mission Control shows there; as thing_at. None: neither."""
        try:
            for pid in filter(None, (self._process(DOCK), self._overview())):
                on = self.thing_at(pid, x, y)
                if on and on["part"] and on["frame"]:
                    return on
        except Exception:                          # noqa: BLE001 - it tells nothing
            pass
        return None

    def dock_icons(self) -> list[dict]:
        """The icons of the Dock, also while it is hidden (then they lie outside of the screen): [{"role", "label", "frame", "part"}]."""
        try:
            pid, out = self._process(DOCK), []
            for group in self.ax.attr_raw(self.ax.app_element(pid), "AXChildren") or [] if pid else []:
                for el in (self.ax.attr_raw(group, "AXChildren") or []) if self.attr(group, "AXRole") == "AXList" else []:
                    got = self.ax.attrs(el, ("AXRole", "AXTitle", "AXPosition", "AXSize"))
                    p, s = got.get("AXPosition"), got.get("AXSize")
                    if got.get("AXRole") == "AXDockItem" and got.get("AXTitle") and p and s:
                        frame = (*p, *s)
                        out.append({"role": "AXDockItem", "label": str(got["AXTitle"]).strip()[:60], "frame": frame, "part": ("AXDockItem", frame)})
            return out
        except Exception:                          # noqa: BLE001 - it tells nothing
            return []

    def attr(self, el, name: str):
        return self.ax.attr(el, name)

    def focused_element(self, pid: int):
        return self.ax.attr_raw(self.ax.app_element(pid), "AXFocusedUIElement")

    def thing_at(self, pid: int, x: float, y: float) -> dict | None:
        """What the app has at this point of the screen: {"role", "label", "frame", "part"}. part: the (role, frame) of the
        button, row, field ... this is a part of, or None."""
        try:
            el = self.ax.at(pid, x, y)
            if el is None:
                return None
            label = next((s for n in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXValue")
                          if isinstance(s := self.attr(el, n), str) and s.strip()), "")
            from .hands import frame_of
            thing = {"role": self.attr(el, "AXRole"), "label": label.strip()[:60], "frame": frame_of(self, el), "part": None}
            for _ in range(8):
                role = self.attr(el, "AXRole")
                if role in PARTS and (frame := frame_of(self, el)):
                    thing["part"] = (role, frame)
                    if self.attr(el, "AXSubrole") == "AXCloseButton":
                        thing["closes"] = True
                    if role in ("AXPopUpButton", "AXComboBox") and isinstance(v := self.attr(el, "AXValue"), str):
                        thing["value"] = v.strip()[:60]        # what is chosen there, which is what is written on it
                    break
                el = self.attr(el, "AXParent")
                if el is None or role in ("AXWindow", "AXWebArea"):
                    break
            return thing
        except Exception:                          # noqa: BLE001 - an app that tells nothing
            return None

    def window_frame(self, pid: int) -> tuple | None:
        """Where the window in front of this app is."""
        try:
            from .hands import frame_of
            el = self.ax.attr_raw(self.ax.app_element(pid), "AXFocusedWindow")
            return frame_of(self, el) if el is not None else None
        except Exception:                          # noqa: BLE001 - an app that tells nothing
            return None

    def words_at(self, pid: int, x: float, y: float, said: str) -> list[tuple]:
        """Where these words stand in the text at this point: their frames, for at most the first 20."""
        try:
            el, found = self.ax.at(pid, x, y), []
            text = self.ax.attr(el, "AXValue") if el is not None else None
            if not isinstance(text, str) or not said.strip():
                return []
            kind = getattr(self.AS, "kAXValueTypeCFRange", getattr(self.AS, "kAXValueCFRangeType", 4))
            for m in list(re.finditer(r"(?<!\w)" + re.escape(said.strip()) + r"(?!\w)", text))[:20]:
                start, n = (len(t.encode("utf-16-le")) // 2 for t in (text[:m.start()], m[0]))
                err, v = self.AS.AXUIElementCopyParameterizedAttributeValue(el, "AXBoundsForRange", self.AS.AXValueCreate(kind, (start, n)), None)
                frame = plain(v) if err == 0 else None
                if frame and len(frame) == 4 and min(frame[2:]) > 0:
                    found.append(tuple(frame))
            return found
        except Exception:                          # noqa: BLE001 - an app that tells nothing
            return []

    def things_around(self, pid: int, at, seen, seconds: float = 0.35) -> list[dict]:
        """What the app shows with a name, and its buttons without one: [{"role", "label", "value", "frame", "written"}], written: the
        name can be read on the screen, as far as the app tells. value: the text it holds. From what is at this point outwards to the whole window,
        for at most `seconds`. at: None starts with the window. seen: the part of the screen that counts (x, y, w, h)."""
        till, found = time.perf_counter() + seconds, []
        names = ("AXRole", "AXTitle", "AXDescription", "AXPlaceholderValue", "AXValue", "AXPosition", "AXSize")

        def look(el, but=None):
            """This element and all it holds, breadth first, but one that was looked at before."""
            todo = deque([el])
            while todo and time.perf_counter() < till:
                got = self.ax.attrs(one := todo.popleft(), (*names, "AXVisibleRows", "AXChildren"))
                role, p, s = got.get("AXRole"), got.get("AXPosition"), got.get("AXSize")
                if role == "AXMenuBar":
                    continue
                if p and s:
                    if s[0] >= 1 and s[1] >= 1 and not (p[0] < seen[0] + seen[2] and p[0] + s[0] > seen[0] and
                                                        p[1] < seen[1] + seen[3] and p[1] + s[1] > seen[1]):
                        continue                   # out of sight, and so is what it holds
                    label = next((v.strip() for n in names[1:5] if isinstance(v := got.get(n), str) and v.strip()), "")
                    if (label and len(label) <= 80 or not label and role in PARTS) and s[0] >= 4 and s[1] >= (6 if role == "AXMenuItem" else 4):       # (a closed list keeps flat copies of its items)
                        found.append({"role": role, "label": label, "value": v.strip()[:80] if isinstance(v := got.get("AXValue"), str) else "", "frame": (*p, *s),
                                      "written": any(isinstance(v := got.get(n), str) and v.strip() for n in ("AXTitle", "AXValue"))})
                todo += [c for c in got.get("AXVisibleRows") or got.get("AXChildren") or [] if c != but]
        try:
            held = self.focused_element(pid)       # an open menu can stand outside of the window
            if held is not None and self.attr(held, "AXRole") in ("AXMenuItem", "AXMenu"):
                look(held if self.attr(held, "AXRole") == "AXMenu" else self.ax.attr_raw(held, "AXParent") or held)
            el, came, whole = self.ax.at(pid, *at) if at else None, None, False
            while el is not None and time.perf_counter() < till:
                role = self.attr(el, "AXRole")
                if role in ("AXApplication", "AXMenuBar"):
                    break
                look(el, came)
                whole = role == "AXWindow"
                el, came = None if whole else self.ax.attr_raw(el, "AXParent"), el
            if not whole:
                app = self.ax.app_element(pid)
                win = self.ax.attr_raw(app, "AXFocusedWindow") or self.ax.attr_raw(app, "AXMainWindow")
                if win is not None:
                    look(win)
        except Exception:                          # noqa: BLE001 - an app that tells nothing
            pass
        return found

    def controls(self, pid: int, seen, most: int = 150, seconds: float = 0.35) -> list[dict]:
        """The buttons and fields in the window in front that can be seen, and the items of an open menu: [{"role", "kind", "name", "frame"}],
        frame: the part of it in sight. Names and places of these go to DeepSeek, so nothing else may be in here: never what a field holds,
        the tabs of a browser (they bear the titles of pages), links, or the entries of a list such as the names of files."""
        till, found, known = time.perf_counter() + seconds, [], set()
        names = ("AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXPlaceholderValue", "AXValue", "AXPosition", "AXSize", "AXVisibleRows", "AXChildren")

        def look(top, clip):
            todo = deque([(top, clip, False, False)])
            while todo and len(found) < most and time.perf_counter() < till:
                el, clip, page, listed = todo.popleft()
                got = self.ax.attrs(el, names)
                role, p, s = got.get("AXRole"), got.get("AXPosition"), got.get("AXSize")
                if role == "AXMenuBar" or got.get("AXSubrole") == "AXTabButton":
                    continue
                if p and s and min(s) >= 1:
                    x, y = max(p[0], clip[0]), max(p[1], clip[1])
                    part = (x, y, min(p[0] + s[0], clip[0] + clip[2]) - x, min(p[1] + s[1], clip[1] + clip[3]) - y)
                    if min(part[2:]) <= 0:
                        continue                   # out of sight, and so is what it holds
                    if role in ("AXWindow", "AXScrollArea", "AXWebArea"):
                        clip = part
                    if role in CONTROLS and min(part[2:]) >= 6 and part not in known and not (role in FIELDS and listed and not page):
                        said = [" ".join(v.split()) for n in names[2:5] if isinstance(v := got.get(n), str) and v.strip()]
                        holds = " ".join(v.split()) if role in FIELDS and isinstance(v := got.get("AXValue"), str) else ""
                        name = next((v for v in said if not holds or v != holds), "") or WINDOW_BUTTONS.get(got.get("AXSubrole"), "")
                        known.add(part)
                        found.append({"role": role, "kind": CONTROLS[role], "name": name if len(name) <= 60 else name[:59] + "\u2026", "frame": part})
                page, listed = page or role == "AXWebArea", listed or role in LISTS
                if role not in FIELDS:
                    todo += [(c, clip, page, listed) for c in got.get("AXVisibleRows") or got.get("AXChildren") or []]
        try:
            app = self.ax.app_element(pid)
            held = self.focused_element(pid)       # an open menu can stand outside of the window
            role = self.attr(held, "AXRole") if held is not None else None
            if role in ("AXMenuItem", "AXMenu"):
                look(held if role == "AXMenu" else self.ax.attr_raw(held, "AXParent") or held, tuple(seen))
            win = self.ax.attr_raw(app, "AXFocusedWindow") or self.ax.attr_raw(app, "AXMainWindow")
            if win is not None:
                look(win, tuple(seen))
        except Exception:                          # noqa: BLE001 - an app that tells nothing: the picture has to do
            pass
        return found

    def commands(self, pid: int) -> list:
        """The commands in the menus of this app (fastcu.mac.menus)."""
        return menus.read(self.ax, self.ax.app_element(pid))

    def press_command(self, el) -> int | str:
        return self.ax.press(el)

    def app_element(self, pid: int):
        return self.ax.app_element(pid)

    def attrs(self, el, names) -> dict:
        """Several attributes of one element in one round trip."""
        return self.ax.attrs(el, names)

    # -- what an app is, as macOS has it (no list of names)
    def is_browser(self, front: dict) -> bool:
        """Can it open web pages?"""
        if self._browsers is None:
            self._browsers = self._registered()
        return bool(front.get("bundle_id")) and front["bundle_id"] in self._browsers

    @staticmethod
    def _registered() -> set[str]:
        """The bundle ids of the apps registered to open a web address."""
        import AppKit
        urls = AppKit.NSWorkspace.sharedWorkspace().URLsForApplicationsToOpenURL_(AppKit.NSURL.URLWithString_("https://example.com"))
        bundles = [AppKit.NSBundle.bundleWithURL_(u) for u in urls or []]
        return {str(b.bundleIdentifier()) for b in bundles if b is not None and b.bundleIdentifier()}

    # -- acting
    def set_attr(self, el, name: str, value) -> int | str:
        why = screen_off()
        if why:
            raise ScreenLocked("set a value", why)
        return self.ax.set_attr(el, name, value)

    def activate(self, name: str, timeout: float = 10.0) -> dict:
        """Bring an app to the front (launch it if needed); waits until it is frontmost."""
        why = screen_off()
        if why:
            raise ScreenLocked("open an app", why)
        return self.reader.activate(name, launch=True, timeout=timeout, settle=0.3)

    def run(self, argv: list[str], timeout: float = 15.0) -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)

    def _quartz(self):
        import Quartz                       # pyobjc-framework-Quartz
        return Quartz

    def click(self, x: float, y: float) -> None:
        Q = self._quartz()
        for kind in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp):
            ev = Q.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), Q.kCGMouseButtonLeft)
            Q.CGEventSetFlags(ev, 0)                 # a held Control must not make it a context-menu click
            post(Q, ev, "mouse" if kind == Q.kCGEventLeftMouseDown else None, loc=(float(x), float(y)))
            time.sleep(0.02)

    def key(self, combo: str) -> None:
        code, flags = parse_combo(combo)
        Q = self._quartz()
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(None, code, down)
            Q.CGEventSetFlags(ev, flags | own_flags(code))
            post(Q, ev, "key" if down else None, code, flags)
            time.sleep(0.02)

    def type_text(self, text: str) -> None:
        """Type unicode text into whatever has the keyboard focus: key-down/up events of virtual key 0 that
        carry the text (CGEventKeyboardSetUnicodeString), at most 20 UTF-16 units per event, no modifier
        flags (a held key must not turn a letter into a shortcut)."""
        Q = self._quartz()
        for chunk in utf16_chunks(text, 20):
            n = len(chunk.encode("utf-16-le")) // 2
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(None, 0, down)
                Q.CGEventSetFlags(ev, 0)
                Q.CGEventKeyboardSetUnicodeString(ev, n, chunk)
                post(Q, ev, "key" if down else None, 0, 0, chunk)
                time.sleep(0.004)

    def selection(self, el) -> tuple[int, int] | None:
        """The field's AXSelectedTextRange as (location, length) in UTF-16 units; None when unreadable."""
        v = self.ax.attr_raw(el, "AXSelectedTextRange") if el is not None else None
        if v is None:
            return None
        try:
            kind = getattr(self.AS, "kAXValueTypeCFRange", getattr(self.AS, "kAXValueCFRangeType", 4))
            ok, r = self.AS.AXValueGetValue(v, kind, None)
            if not ok:
                return None
            loc, length = (r.location, r.length) if hasattr(r, "location") else r
            return int(loc), int(length)
        except Exception:
            return None

    def wait(self, s: float) -> None:
        time.sleep(s)

    def mouse_click(self, x: float, y: float, button: str = "left", count: int = 1, flags: int = 0) -> None:
        """`count` clicks of `button` ("left" | "right") at global point (x, y), with modifier `flags` held
        (FLAGS values). A double click sets kCGMouseEventClickState 1 then 2 so apps see one double click.
        Every mouse-down is marked and recorded (POSTED), like `click`."""
        if button not in MOUSE_BUTTONS:
            raise ValueError(f"no {button!r} mouse button")
        Q = self._quartz()
        down, up, btn = ((Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft) if button == "left"
                         else (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight))
        loc = (float(x), float(y))
        for i in range(1, max(1, int(count)) + 1):
            for kind in (down, up):
                ev = Q.CGEventCreateMouseEvent(None, kind, loc, btn)
                if count > 1:
                    Q.CGEventSetIntegerValueField(ev, getattr(Q, "kCGMouseEventClickState", 1), i)
                Q.CGEventSetFlags(ev, flags)
                post(Q, ev, "mouse" if kind == down else None, loc=loc)
                time.sleep(0.02)

    def drag(self, start, end, flags: int = 0) -> None:
        """Press at `start`, move to `end` in small steps (apps start a drag only after a few points), let go there."""
        Q = self._quartz()
        (x0, y0), (x1, y1) = start, end

        def send(kind, x, y, record=None):
            ev = Q.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), Q.kCGMouseButtonLeft)
            Q.CGEventSetFlags(ev, flags)
            post(Q, ev, record, loc=(float(x), float(y)))
        self.mouse_move(x0, y0)
        time.sleep(0.05)
        send(Q.kCGEventLeftMouseDown, x0, y0, "mouse")
        try:
            time.sleep(0.12)
            for i in range(1, 21):
                send(Q.kCGEventLeftMouseDragged, x0 + (x1 - x0) * i / 20, y0 + (y1 - y0) * i / 20)
                time.sleep(0.015)
            time.sleep(0.15)                       # what is under it opens up or lights up
        finally:
            send(Q.kCGEventLeftMouseUp, x1, y1)

    def mouse_move(self, x: float, y: float) -> None:
        Q = self._quartz()
        post(Q, Q.CGEventCreateMouseEvent(None, Q.kCGEventMouseMoved, (float(x), float(y)), Q.kCGMouseButtonLeft))

    def scroll_by(self, x: float | None, y: float | None, direction: str, points: float, steps: int = 10) -> None:
        """Scroll about `points` up / down / left / right as `steps` small pixel-unit wheel events (a trackpad
        swipe), after moving the pointer to (x, y) if given. Line units moved Safari, Chrome and Finder lists by
        a few lines only (scroll-v1 12-17: "scroll down" left the article title on screen)."""
        Q = self._quartz()
        if x is not None and y is not None:
            self.mouse_move(x, y)
            time.sleep(0.02)
        sign = {"up": 1, "down": -1, "left": 1, "right": -1}.get(direction)
        if sign is None:
            raise ValueError(f"no scroll direction {direction!r}")
        n = max(1, int(steps))
        each = max(1, int(round(abs(points) / n)))
        unit = getattr(Q, "kCGScrollEventUnitPixel", 0)
        for _i in range(n):
            if direction in ("up", "down"):
                ev = Q.CGEventCreateScrollWheelEvent(None, unit, 1, sign * each)
            else:
                ev = Q.CGEventCreateScrollWheelEvent(None, unit, 2, 0, sign * each)
            post(Q, ev)
            time.sleep(0.012)
