"""The commands in an app's menu bar: their names as they are now, and pressing one without opening the menu.

An app brings its names up to date ("Show ..." <-> "Hide ...") when they are read, but no sooner than FRESH_S after the last
time: whoever reads again before that gets what was true then (measured on macOS 27, 25 December 2026).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

FRESH_S = 1.1
READ_S = 0.5              # an app that is slow to answer is not read any further
DEEP, LONG = 3, 40        # menus in menus; a menu inside another that is longer than this is a list (fonts, languages), no commands
MOST = 9000               # characters of all names together: more than that, and the deepest are left out
# menus that list what the person has or did, not what the app can do. They are never read,
# but for the Mac's own commands in the Window menu (WINDOW)
PERSONAL = re.compile(r"\b(recents?|recently|history|bookmarks?|favou?rites?|windows?|tab groups?|profiles?|people|accounts?|services|share|"
                      r"(move|copy|send|go) to|open with)\b", re.I)
# what the Mac itself puts into such a menu, by the mark it gives it in any language, and what it is called here
WINDOW = {"performZoom:": "Zoom", "_zoomFill:": "Maximize", "performMiniaturize:": "Minimize"}
NAMES = ("AXTitle", "AXEnabled", "AXMenuItemMarkChar", "AXMenuItemCmdChar", "AXMenuItemCmdModifiers", "AXChildren")
SHIFT, OPTION, CONTROL, NO_COMMAND = 1, 2, 4, 8


@dataclass
class Command:
    path: tuple                 # ("File", "New Note")
    el: object                  # what is pressed
    enabled: bool = True
    marked: bool = False        # it has a check mark: it is on
    keys: str = ""              # its shortcut, "cmd-n"; "" when it has none or a special key


def read(ax, app, clock=time.monotonic) -> list[Command]:
    """All commands of this app (an AXUIElement); [] when it tells none. ax: fastcu.mac.ax.AXBackend."""
    till, out = clock() + READ_S, []

    def walk(menu, path: tuple) -> None:
        items = ax.attr(menu, "AXChildren") or []
        if len(path) > 1 and len(items) > LONG:
            return
        for item in items:
            if clock() > till:
                return
            a = ax.attrs(item, NAMES)
            name = " ".join(str(a.get("AXTitle") or "").split())
            if not name:                          # a line between two groups
                continue
            inner = a.get("AXChildren") or []
            if not inner:
                out.append(Command((*path, name), item, a.get("AXEnabled") is not False, bool(a.get("AXMenuItemMarkChar")), shortcut(a)))
            elif len(path) < DEEP and not PERSONAL.search(name):
                for m in inner:
                    walk(m, (*path, name))
    for top in (ax.attr(ax.attr_raw(app, "AXMenuBar"), "AXChildren") or [])[1:]:        # the first is the Mac's own
        name = str(ax.attr(top, "AXTitle") or "").strip()
        for m in (ax.attr(top, "AXChildren") or []) if name else []:
            if not PERSONAL.search(name):
                walk(m, (name,))
                continue
            for item in ax.attr(m, "AXChildren") or []:        # the titles of the windows stand in there, too: they are not even kept
                a = ax.attrs(item, ("AXIdentifier", "AXEnabled")) if clock() <= till else {}
                if a.get("AXIdentifier") in WINDOW:
                    out.append(Command((name, WINDOW[a["AXIdentifier"]]), item, a.get("AXEnabled") is not False))
    return out


def shortcut(a: dict) -> str:
    key, mods = str(a.get("AXMenuItemCmdChar") or "").strip().lower(), a.get("AXMenuItemCmdModifiers") or 0
    if not re.fullmatch(r"[a-z0-9]", key) or not isinstance(mods, int):
        return ""
    return "".join(n for n, on in (("cmd-", not mods & NO_COMMAND), ("ctrl-", mods & CONTROL), ("opt-", mods & OPTION), ("shift-", mods & SHIFT)) if on) + key


def listed(commands: list[Command]) -> list[str]:
    """What can be chosen now, a line for each menu: "View: \u2713 as List | Hide Sidebar | Zoom > Zoom In"."""
    for deep in range(DEEP + 1, 1, -1):
        menus: dict[str, list] = {}
        for c in commands:
            if c.enabled and len(c.path) <= deep:
                menus.setdefault(c.path[0], []).append("\u2713 " * c.marked + " > ".join(c.path[1:]))
        lines = [f"{m}: {' | '.join(names)}" for m, names in menus.items()]
        if sum(map(len, lines)) <= MOST:
            return lines
    return []


def plain(name: str) -> tuple:
    """"\u2713 File > Save As…" -> ("file", "save as")"""
    return tuple(" ".join(re.sub(r"[\u2713…]|\.\.\.", " ", p).casefold().split()) for p in re.split(r"\s*>\s*|:\s", name) if p.strip())


def find(commands: list[Command], name: str) -> Command | None:
    """The command of this name: with its menus, or by its own name when only one has it (it may be looked for in the wrong menu)."""
    want = plain(name)
    if not want:
        return None
    have = [(plain(" > ".join(c.path)), c) for c in commands]
    exact = [c for p, c in have if p == want]
    ends = [c for p, c in have if p[-len(want):] == want] or [c for p, c in have if p[-1] == want[-1] and p[0] == want[0]] \
        or [c for p, c in have if p[-1] == want[-1]]
    return exact[0] if exact else ends[0] if len(ends) == 1 else None
