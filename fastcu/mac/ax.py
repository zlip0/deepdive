"""Reads the Mac's accessibility (AX) tree through pyobjc, brings an app to the front, and presses a menu command.

    err, value  = AXUIElementCopyAttributeValue(element, "AXTitle", None)
    err, values = AXUIElementCopyMultipleAttributeValues(element, names, 0, None)

err is 0 on success. Common failures: -25204 cannot complete (app busy or not answering), -25205 attribute unsupported,
-25211 API disabled (no Accessibility permission), -25212 no value.
"""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
import time

# With these the element itself is unusable: asking attribute by attribute would only
# repeat the same failure (and, for a hung app, the same timeout) many times over.
_ELEMENT_DEAD = {-25202, -25204, -25211}
_FIELD = re.compile(r"(?<![A-Za-z0-9])([xywh]):\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)")


class MacUnavailable(RuntimeError):
    """Not on macOS, or pyobjc is not installed."""


class ActivationError(RuntimeError):
    """An app could not be brought to the front."""


def _frameworks():
    if sys.platform != "darwin":
        raise MacUnavailable(f"this needs macOS; this machine is {sys.platform}")
    try:
        import ApplicationServices as AS      # pyobjc-framework-ApplicationServices
        import AppKit                         # pyobjc-framework-Cocoa
        import Foundation
    except ImportError as e:
        raise MacUnavailable("pyobjc is not installed in this Python environment "
                             f"({e}); run: pip install -r requirements.txt") from e
    for name in ("AXIsProcessTrusted", "AXUIElementCreateApplication", "AXUIElementCreateSystemWide",
                 "AXUIElementCopyAttributeValue"):
        if not hasattr(AS, name):
            raise MacUnavailable(f"this pyobjc has no {name}; upgrade with: "
                                 "pip install -U -r requirements.txt")
    return AS, AppKit, Foundation


def _pair(res):
    """pyobjc gives (err, value) for a call with one out-parameter; be tolerant anyway."""
    if isinstance(res, tuple):
        if len(res) >= 2:
            return res[0], res[1]
        if len(res) == 1:
            return res[0], None
    return res, None


def _describe(v) -> str:
    try:
        s = str(v)
    except Exception:
        s = ""
    if "{" not in s:
        try:
            import CoreFoundation
            s = str(CoreFoundation.CFCopyDescription(v)) or s
        except Exception:
            pass
    return s


def parse_axvalue(text: str) -> list[float] | None:
    """Numbers out of an AXValue description.

    "<AXValue 0x6000> {value = x:10.000000 y:38.000000 w:1200.000000 h:800.000000
    type = kAXValueCGRectType}" -> [10.0, 38.0, 1200.0, 800.0]. A point gives
    [x, y], a size [w, h]; an error value or anything else gives None.
    """
    if not isinstance(text, str) or "kAXValueAXErrorType" in text:
        return None
    got = {k: float(v) for k, v in _FIELD.findall(text)}
    if all(k in got for k in "xywh"):
        return [got["x"], got["y"], got["w"], got["h"]]
    if "x" in got and "y" in got:
        return [got["x"], got["y"]]
    if "w" in got and "h" in got:
        return [got["w"], got["h"]]
    return None


def _axvalue_numbers(v):
    """Numbers of an AXValue: from its description, else through AXValueGetValue if wrapped."""
    got = parse_axvalue(_describe(v))
    if got is not None:
        return got
    try:
        import ApplicationServices as AS
        kind = int(AS.AXValueGetType(v))            # 1 point, 2 size, 3 rect, 4 range, 5 error
        if kind not in (1, 2, 3):
            return None
        ok, s = _pair(AS.AXValueGetValue(v, kind, None))
        if not ok or s is None:
            return None
        if kind == 1:
            return [float(s.x), float(s.y)]
        if kind == 2:
            return [float(s.width), float(s.height)]
        return [float(s.origin.x), float(s.origin.y), float(s.size.width), float(s.size.height)]
    except Exception:
        return None


def plain(v):
    """A pyobjc value as plain Python.

    str / bool / number stay; arrays become lists; NSURL becomes its string; an
    AXValue (point, size, rect) becomes a list of numbers, read from its description
    because AXValueGetValue is not reliably wrapped by pyobjc; an AXValue that holds
    an error (how a missing attribute comes back from the batch call) becomes None.
    AXUIElement handles are returned untouched.
    """
    if v is None:
        return None
    if isinstance(v, str):
        return str(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return float(v)
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    name = type(v).__name__
    try:
        if "AXUIElement" in name:
            return v
        if name == "NSNull":
            return None
        if "AXValue" in name:
            return _axvalue_numbers(v)
        if hasattr(v, "objectAtIndex_") and hasattr(v, "count"):
            return [plain(x) for x in v]
        if hasattr(v, "absoluteString"):
            return str(v.absoluteString() or "")
        if "AttributedString" in name and hasattr(v, "string"):
            return str(v.string())
        if hasattr(v, "boolValue") and hasattr(v, "doubleValue"):       # an unbridged NSNumber
            d = float(v.doubleValue())
            return int(d) if d.is_integer() else d
        if "AXValue" in _describe(v):
            return _axvalue_numbers(v)
    except Exception:
        return None
    return v


OWN_ATTRS = frozenset(("AXRole", "AXTitle"))


class OwnApp:
    """This process's own application element. Its windows are never read: they hold web views, and WebKit ends the whole
    app when one is read outside the main thread, where the session runs."""

    def __init__(self, el):
        self.el = el


class AXBackend:
    """Thin, failure-tolerant wrapper over the AX C functions."""

    def __init__(self, message_timeout: float = 1.0, batch: bool = True):
        self.AS, self.AppKit, self.Foundation = _frameworks()
        self.message_timeout = float(message_timeout)
        self.batch = batch and hasattr(self.AS, "AXUIElementCopyMultipleAttributeValues")
        self.batch_failures = 0
        self.systemwide = self.AS.AXUIElementCreateSystemWide()
        # On the system-wide element the timeout applies to every AX call of this process.
        self.set_timeout(self.systemwide, self.message_timeout)

    # -- permissions
    def trusted(self) -> bool:
        try:
            return bool(self.AS.AXIsProcessTrusted())
        except Exception:
            return False

    def prompt_trust(self) -> bool:
        """Ask macOS to show its Accessibility dialog (also adds the app to the list)."""
        try:
            return bool(self.AS.AXIsProcessTrustedWithOptions(
                {self.AS.kAXTrustedCheckOptionPrompt: True}))
        except Exception:
            return False

    # -- elements
    def app_element(self, pid: int):
        el = self.AS.AXUIElementCreateApplication(int(pid))
        self.set_timeout(el, self.message_timeout)
        return OwnApp(el) if int(pid) == os.getpid() else el

    def set_timeout(self, el, seconds: float) -> None:
        try:
            self.AS.AXUIElementSetMessagingTimeout(el, float(seconds))
        except Exception:
            pass

    def at(self, pid: int, x: float, y: float):
        """The app's element at this point of the screen, or None. Never of this process (OwnApp)."""
        app = self.app_element(pid)
        if isinstance(app, OwnApp):
            return None
        err, el = _pair(self.AS.AXUIElementCopyElementAtPosition(app, float(x), float(y), None))
        return el if err == 0 else None

    def attr_raw(self, el, name: str):
        """One attribute as pyobjc returns it, None on any failure."""
        if isinstance(el, OwnApp):
            if name not in OWN_ATTRS:
                return None
            el = el.el
        try:
            err, value = _pair(self.AS.AXUIElementCopyAttributeValue(el, name, None))
        except Exception:
            return None
        return value if err == 0 else None

    def attr(self, el, name: str):
        return plain(self.attr_raw(el, name))

    def attrs(self, el, names) -> dict:
        """Several attributes in one round trip, falling back to one call each."""
        names = list(names)
        if isinstance(el, OwnApp):
            return {n: self.attr(el, n) for n in names}
        if self.batch and self.batch_failures < 3:
            try:
                err, values = _pair(self.AS.AXUIElementCopyMultipleAttributeValues(
                    el, names, 0, None))
            except Exception:
                self.batch_failures += 1
            else:
                if err == 0 and values is not None and len(values) == len(names):
                    self.batch_failures = 0
                    return {n: plain(v) for n, v in zip(names, values)}
                if err != 0:
                    if int(err) in _ELEMENT_DEAD:
                        return {}
                else:
                    self.batch_failures += 1
        return {n: self.attr(el, n) for n in names}

    def set_attr(self, el, name: str, value) -> int | str:
        if isinstance(el, OwnApp):
            return -25205
        try:
            err = self.AS.AXUIElementSetAttributeValue(el, name, value)
            return int(_pair(err)[0])
        except Exception as e:
            return "exception:" + type(e).__name__

    def press(self, el) -> int | str:
        """Choose this menu command, or press this button: the error, 0 when it was taken."""
        try:
            return int(_pair(self.AS.AXUIElementPerformAction(el, "AXPress"))[0])
        except Exception as e:
            return "exception:" + type(e).__name__

    def closed(self, el) -> bool:
        """Was this window closed? Only when the app says that there is no such thing any more, not when it is slow or has quit."""
        if isinstance(el, OwnApp):
            return False
        try:
            return int(_pair(self.AS.AXUIElementCopyAttributeValue(el, "AXRole", None))[0]) == -25202
        except Exception:
            return False

    def pid_of(self, el) -> int | None:
        if isinstance(el, OwnApp):
            return os.getpid()
        try:
            err, pid = _pair(self.AS.AXUIElementGetPid(el, None))
            return int(pid) if err == 0 and pid else None
        except Exception:
            return None


def app_matches(info: dict | None, wanted: str) -> bool:
    """Does a running-app record match a name the user typed? (name, bundle id or path)"""
    if not info or not wanted:
        return False
    w = wanted.strip().rstrip("/").rsplit("/", 1)[-1].casefold()     # a path counts by its last part
    if w.endswith(".app"):
        w = w[:-4]
    base = (info.get("path") or "").rstrip("/").rsplit("/", 1)[-1]
    if base.casefold().endswith(".app"):
        base = base[:-4]
    return w in {(info.get("name") or "").casefold(), (info.get("bundle_id") or "").casefold(),
                 base.casefold()} - {""}


class MacReader:
    """The running apps and the one in front, as plain dicts."""

    def __init__(self, message_timeout: float = 1.0, batch: bool = True):
        self.ax = AXBackend(message_timeout=message_timeout, batch=batch)
        self.AppKit, self.Foundation = self.ax.AppKit, self.ax.Foundation

    def trusted(self) -> bool:
        return self.ax.trusted()

    def prompt_trust(self) -> bool:
        return self.ax.prompt_trust()

    def pump(self, seconds: float = 0.05) -> None:
        """Let AppKit deliver pending notifications (NSWorkspace is stale without this)."""
        end = time.monotonic() + seconds
        try:
            self.Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
                self.Foundation.NSDate.dateWithTimeIntervalSinceNow_(seconds))
        except Exception:
            pass
        rest = end - time.monotonic()       # the run loop returns at once when it has no sources
        if rest > 0:
            time.sleep(rest)

    # -- apps
    def _app_record(self, a) -> dict:
        rec = {"name": "", "bundle_id": "", "pid": 0, "regular": True, "path": ""}
        try:
            rec["name"] = str(a.localizedName() or "")
            rec["bundle_id"] = str(a.bundleIdentifier() or "")
            rec["pid"] = int(a.processIdentifier())
            rec["regular"] = int(a.activationPolicy()) == 0     # NSApplicationActivationPolicyRegular
            u = a.bundleURL()
            rec["path"] = str(u.path() or "") if u is not None else ""
        except Exception:
            pass
        return rec

    def running_apps(self) -> list[dict]:
        try:
            apps = self.AppKit.NSWorkspace.sharedWorkspace().runningApplications()
        except Exception:
            return []
        return [r for r in (self._app_record(a) for a in apps) if r["pid"]]

    def app_by_pid(self, pid: int) -> dict | None:
        try:
            a = self.AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        except Exception:
            a = None
        return self._app_record(a) if a is not None else None

    @staticmethod
    def runs(pid: int) -> bool:
        """Is this process still there? (Asked of the system itself: what AppKit knows of it can be old.)"""
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except OSError:                                    # there, but not ours
            pass
        return True

    def _own_window_shown(self) -> bool:
        try:
            for w in self.AppKit.NSApp.windows():
                if w.isVisible() and w.canBecomeMainWindow():
                    return True
        except Exception:
            return True                                    # unknown: keep DeepDive (the old behaviour)
        return False

    def _top_window_pid(self) -> int | None:
        """The pid of the frontmost normal window (layer 0, on screen) that is not this process's."""
        try:
            import Quartz
            infos = Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID) or []
        except Exception:
            return None
        me = os.getpid()
        for d in infos:                                    # front to back
            try:
                if int(d.get("kCGWindowLayer", 1)) != 0 or int(d.get("kCGWindowOwnerPID", 0)) == me:
                    continue
                b = d.get("kCGWindowBounds") or {}
                if float(b.get("Width", 0)) < 50 or float(b.get("Height", 0)) < 50:
                    continue
                return int(d["kCGWindowOwnerPID"])
            except Exception:
                continue
        return None

    def front(self) -> dict | None:
        """The app that has keyboard focus: {"name", "bundle_id", "pid", "path", "via"}."""
        pid, via = None, ""
        el = self.ax.attr_raw(self.ax.systemwide, "AXFocusedApplication")
        if el is not None:
            pid, via = self.ax.pid_of(el), "ax"
        if not pid:
            self.pump(0.05)
            try:
                a = self.AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                pid, via = (int(a.processIdentifier()), "nsworkspace") if a is not None else (None, "")
            except Exception:
                pid = None
        if pid and int(pid) == os.getpid():
            # fastcu's own HUD panel has the keyboard (a confirmation card: a
            # non-activating panel). The person's app is still the one in front: it keeps the menu bar.
            try:
                self.pump(0.05)
                a = self.AppKit.NSWorkspace.sharedWorkspace().menuBarOwningApplication()
                if a is not None and int(a.processIdentifier()) != os.getpid():
                    pid, via = int(a.processIdentifier()), "menubar"
            except Exception:
                pass
        if pid and int(pid) == os.getpid() and not self._own_window_shown():
            # the Dock app came forward with no window of its own (another app was hidden or quit): the app whose window
            # is frontmost on screen is the one the person sees. With Settings open, DeepDive itself is it.
            other = self._top_window_pid()
            if other:
                pid, via = other, "windows"
        if not pid:
            return None
        rec = self.app_by_pid(pid) or {"name": "", "bundle_id": "", "pid": pid, "regular": True,
                                       "path": ""}
        rec["via"] = via
        return rec

    def _never_in_front(self, app: str) -> bool:
        """The app says so itself (LSUIElement: no Dock icon, no menu bar of its own)."""
        try:
            path = app if app.endswith(".app") else self.AppKit.NSWorkspace.sharedWorkspace().fullPathForApplication_(app)
            with open(os.path.join(path, "Contents", "Info.plist"), "rb") as f:
                return str(plistlib.load(f).get("LSUIElement", "")).lower() in ("1", "true", "yes")
        except Exception:                          # noqa: BLE001 - not found or not readable: wait for it as for any app
            return False

    def activate(self, name: str, launch: bool = True, timeout: float = 15.0,
                 settle: float = 1.0) -> dict:
        """Bring an app to the front with `open -a`; returns its record once it is frontmost. One that never comes to the
        front (Mission Control, the screen saver) is only opened: {"name", "no_front": True}."""
        # Only regular (Dock) apps can come to the front. Helpers can share the app's name:
        # Messages runs "Messages Assistant Extension.appex" under the name "Messages", and
        # `open -a` on that path fails.
        running = [r for r in self.running_apps() if r.get("regular") and app_matches(r, name)]
        if not running and not launch:
            raise ActivationError(f"{name} is not running")
        target = (running[0].get("path") if running else "") or name
        try:
            r = subprocess.run(["/usr/bin/open", "-a", target], capture_output=True, text=True,
                               timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ActivationError(f"could not run `open -a {name}`: {e}") from e
        if r.returncode != 0:
            raise ActivationError((r.stderr or "").strip() or f"`open -a {name}` failed")
        if not running and self._never_in_front(target):
            if settle > 0:
                self.pump(settle)
            return {"name": name, "no_front": True}
        deadline = time.monotonic() + timeout
        nudged = False
        while time.monotonic() < deadline:
            f = self.front()
            if app_matches(f, name) or (f and running and f.get("pid") == running[0].get("pid")):
                if settle > 0:
                    self.pump(settle)
                return self.front() or f
            if not nudged and time.monotonic() > deadline - timeout / 2:
                nudged = True                     # second try, through AppKit
                for rec in self.running_apps():
                    if rec.get("regular") and app_matches(rec, name):
                        try:
                            a = self.AppKit.NSRunningApplication \
                                .runningApplicationWithProcessIdentifier_(rec["pid"])
                            a.activateWithOptions_(1 << 1)      # ignoring other apps
                        except Exception:
                            pass
            self.pump(0.15)
        raise ActivationError(f"{name} did not come to the front within {timeout:.0f} s")
