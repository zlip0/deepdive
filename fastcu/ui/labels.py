"""How the interface words an action: "Open Notes", "Opened Notes", "Would open Notes", "Couldn't open Notes"."""
from __future__ import annotations

import re

from ..live.hands import BLOCKED, DONE, DRY_RUN

STOPPED = "Stopped: "                      # a result's reason when a stop came first (fastcu.ui.engine.StopGate)
# the verbs that action labels start with -> the past
PAST = {"click": "Clicked", "right-click": "Right-clicked", "double-click": "Double-clicked", "drag": "Dragged",
        "point": "Pointed", "press": "Pressed", "type": "Typed", "scroll": "Scrolled", "open": "Opened", "search": "Searched",
        "make": "Made", "move": "Moved", "select": "Selected", "copy": "Copied", "cut": "Cut", "paste": "Pasted",
        "undo": "Undid", "redo": "Redid", "save": "Saved", "close": "Closed", "reopen": "Reopened", "go": "Went",
        "reload": "Reloaded", "zoom": "Zoomed", "quit": "Quit", "turn": "Turned", "take": "Took", "show": "Showed",
        "put": "Put", "start": "Started", "switch": "Switched", "lock": "Locked", "eject": "Ejected", "empty": "Emptied",
        "minimize": "Minimized", "hide": "Hid", "choose": "Chose"}


def _verb(label: str) -> tuple[str, str]:
    """("click", ": the Send button"); ("", label) when it does not start with a verb."""
    m = re.match(r"[A-Za-z-]+", label)
    verb = m.group(0).lower() if m else ""
    return (verb, label[len(verb):]) if verb in PAST else ("", label)


def _lower(s: str) -> str:
    return s[:1].lower() + s[1:]


def result_label(status: str, label: str, reason: str = "") -> str:
    verb, rest = _verb(label)
    if reason.startswith(STOPPED):
        return "Stopped, not done: " + label
    if status == DONE:
        return PAST[verb] + rest if verb else label
    if status == DRY_RUN:
        return "Would " + _lower(label) if verb else "Would do: " + label
    return "Couldn’t " + _lower(label) if verb else "Didn’t work: " + label


def short_reason(status: str, reason: str) -> str:
    """Why it did not work in a few words: the part before the first ";" or "(", at most about 60 characters."""
    if status in (DONE, DRY_RUN):
        return ""
    if reason.startswith(STOPPED):
        return "you stopped it"
    if status == BLOCKED:
        return "not in the allowed apps"
    r = re.split(r";|\(| -- ", (reason or "").strip(), maxsplit=1)[0].strip().rstrip(":,.")
    return r if len(r) <= 60 else r[:59].rsplit(" ", 1)[0] + "…"


def confirm_reason(reason: str) -> str:
    """Why it is asked first, as the card says it."""
    return reason[:1].upper() + reason[1:] + ("" if not reason or reason.endswith((".", "?", "!")) else ".")
