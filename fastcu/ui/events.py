"""The interface's wire format: engine -> interface EVENTS and interface -> engine COMMANDS.

Every message is a plain dict that can be JSON. The page (fastcu/ui/hud/) is driven only by events
(`window.fastcu.onEvent(e)`) and answers only with commands; the Mac shell (fastcu/ui/mac.py) carries both.

    {"v": 1, "type": "word", "t": 1.2, "i": 1, "text": "notes", "revised": false}        an event
    {"v": 1, "cmd": "confirm", "id": 3, "answer": "no"}                                   a command

EVENTS (every event also has "v" and "t", seconds since the start):

  hello          mode ("act" | "show": only says what it would do), voice (is there a microphone). The page resets
  state          state (STATES), prev
  command        phase ("start" | "end"), utterance (end), stopped (end)
  word           i (place in the command), text, revised (it replaces what was in that place)
  action         id, kind, label ("Open Notes"), rect ([x, y, w, h] in screen points, top-left origin, or null), mode
  result         action (its id), status (RESULTS), label ("Opened Notes"), why (a few words, when it did not work)
  confirm        id, what, reason: a question on a card (Return and Escape answer it)
  confirm_result id, answer ("yes" | "no")
  agent          the reasoning model works on it: phase ("start" | "plan" | "end"), label (its name), text (plan: what it does
                 now), status (end: AGENT_STATUSES, else null)
  reply          kind (REPLIES), text, sub: what DeepDive says, in a bubble of its own. An empty text takes the bubble away
  typing         on: text mode. On: there is a text box, and it has the keyboard now (sent again to give it back)
  note           text, sub: heard while it works; not shown
  level          level (0..1): the microphone, about 12 times a second while listening
  error          where, message

COMMANDS:

  ready                             the page has loaded
  listen         on (off: the same as stop)
  stop                              stop everything now, and forget what was asked and done
  say            text               text mode: a request
  draft                             text mode: the person began to write one
  leave                             text mode: the app in front gets the keyboard back
  confirm        id, answer         "yes" | "no"
  layout         width, height, surfaces, visible, fading, touch: for the shell, which fits its panel to what is drawn. surfaces:
                 rounded shapes [x, y, w, h, radius] from the top left. touch: there is something to click
"""
from __future__ import annotations

VERSION = 1

STATES = ("idle", "listening", "thinking", "acting", "confirming", "stopped")
MODES = ("show", "act")
RESULTS = ("done", "failed", "blocked", "dry_run")
AGENT_PHASES = ("start", "plan", "end")
AGENT_STATUSES = (None, "done", "shown", "stopped", "failed")
REPLIES = ("answer", "question", "problem")

_NUM = (int, float)
_OPT_STR = (str, type(None))

# type -> {field: allowed python types}; "v", "type", "t" are checked for every event
EVENTS: dict[str, dict[str, tuple]] = {
    "hello": {"mode": (str,), "voice": (bool,)},
    "state": {"state": (str,), "prev": _OPT_STR},
    "command": {"phase": (str,)},
    "word": {"i": (int,), "text": (str,), "revised": (bool,)},
    "action": {"id": (int,), "kind": (str,), "label": (str,), "rect": (list, type(None)), "mode": (str,)},
    "result": {"action": (int,), "status": (str,), "label": (str,), "why": (str,)},
    "confirm": {"id": (int,), "what": (str,), "reason": (str,)},
    "confirm_result": {"id": (int,), "answer": (str,)},
    "agent": {"phase": (str,), "label": (str,), "text": (str,), "status": _OPT_STR},
    "reply": {"kind": (str,), "text": (str,), "sub": (str,)},
    "typing": {"on": (bool,)},
    "note": {"text": (str,), "sub": (str,)},
    "level": {"level": _NUM},
    "error": {"where": (str,), "message": (str,)},
}
OPTIONAL: dict[str, dict[str, tuple]] = {"command": {"utterance": (str,), "stopped": (bool,)}}

COMMANDS: dict[str, dict[str, tuple]] = {
    "ready": {},
    "listen": {"on": (bool,)},
    "stop": {},
    "say": {"text": (str,)},
    "draft": {},
    "leave": {},
    "confirm": {"id": (int,), "answer": (str,)},
    "layout": {"width": _NUM, "height": _NUM},
}
CMD_OPTIONAL: dict[str, dict[str, tuple]] = {"layout": {"surfaces": (list,), "visible": (bool,), "fading": (bool,), "touch": (bool,)}}

_ENUMS = {("state", "state"): STATES, ("hello", "mode"): MODES, ("action", "mode"): MODES, ("result", "status"): RESULTS,
          ("command", "phase"): ("start", "end"), ("confirm_result", "answer"): ("yes", "no"), ("reply", "kind"): REPLIES,
          ("agent", "phase"): AGENT_PHASES, ("agent", "status"): AGENT_STATUSES}
_CMD_ENUMS = {("confirm", "answer"): ("yes", "no")}


def event(type_: str, t: float, **fields) -> dict:
    """One engine event (validated)."""
    e = {"v": VERSION, "type": type_, "t": round(float(t), 3), **fields}
    validate_event(e)
    return e


def command(cmd: str, **fields) -> dict:
    c = {"v": VERSION, "cmd": cmd, **fields}
    validate_command(c)
    return c


def _check(kind: str, name: str, d: dict, spec: dict, optional: dict, enums: dict) -> None:
    for f, types in spec.items():
        if f not in d:
            raise ValueError(f"{kind} {name!r}: missing field {f!r}")
        if not isinstance(d[f], types) or (isinstance(d[f], bool) and bool not in types and int in types):
            raise ValueError(f"{kind} {name!r}: field {f!r} has type {type(d[f]).__name__}")
    for f, types in optional.items():
        if f in d and not isinstance(d[f], types):
            raise ValueError(f"{kind} {name!r}: field {f!r} has type {type(d[f]).__name__}")
    for (n, f), allowed in enums.items():
        if n == name and f in d and d[f] not in allowed:
            raise ValueError(f"{kind} {name!r}: {f}={d[f]!r} is not one of {allowed}")


def validate_event(e: dict) -> None:
    if not isinstance(e, dict) or e.get("v") != VERSION:
        raise ValueError(f"not a v{VERSION} event: {e!r}")
    name = e.get("type")
    if name not in EVENTS:
        raise ValueError(f"unknown event type {name!r}")
    if not isinstance(e.get("t"), _NUM) or isinstance(e.get("t"), bool):
        raise ValueError(f"event {name!r}: field 't' must be a number")
    _check("event", name, e, EVENTS[name], OPTIONAL.get(name, {}), _ENUMS)
    if name == "action" and e["rect"] is not None and (len(e["rect"]) != 4 or not all(isinstance(x, _NUM) for x in e["rect"])):
        raise ValueError(f"event 'action': rect must be [x, y, w, h], got {e['rect']!r}")
    if name == "level" and not 0.0 <= e["level"] <= 1.0:
        raise ValueError(f"event 'level': level must be a number in 0..1, got {e['level']!r}")


def validate_command(c: dict) -> None:
    if not isinstance(c, dict) or c.get("v") != VERSION:
        raise ValueError(f"not a v{VERSION} command: {c!r}")
    name = c.get("cmd")
    if name not in COMMANDS:
        raise ValueError(f"unknown command {name!r}")
    _check("command", name, c, COMMANDS[name], CMD_OPTIONAL.get(name, {}), _CMD_ENUMS)
