"""The engine side of the interface: session records -> interface events, interface commands -> session input.

    tr = Translator(emit)                           # emit(event dict), thread-safe
    sess = Session(..., observer=tr)                # everything that happens goes through tr
    eng = Engine(sess, tr, voice=...); eng.start()  # the session on a worker thread
    eng.command({"v": 1, "cmd": "stop"})

The translator is called from the session's thread and the voice thread; one lock orders its events. Engine.command is
called from the interface's thread (AppKit's main thread); it only puts things into queues.
"""
from __future__ import annotations

import queue
import threading
import time

from ..live import hands as H
from ..live.macos import utf16_chunks
from ..live.speech import ANSWER, END, FORGET, KEEP, STOP, TYPED, WORD, WordEvent
from . import events as E
from . import labels as L


class Translator:
    """What happens in the session (its log records and notes) -> events (fastcu.ui.events)."""

    def __init__(self, emit, clock=time.monotonic, mode: str = "act"):
        self.emit_fn, self.clock = emit, clock
        self.t0, self.mode, self.voice = clock(), mode, False
        self.lock = threading.RLock()
        self.state = "idle"
        self.texting = False                     # text mode: requests are typed, the microphone is off
        self.listening = self.in_command = self.thinking = self.acting = self.confirming = False
        self.agent = ""                          # the reasoning model at work, by its name
        self.words: list[str] = []
        self.shown = 0                           # how many word places the line has in this command
        self.n_action = self.n_confirm = 0
        self.action: dict | None = None          # the one that runs now
        self.pending_confirm: int | None = None
        self.stopping = False                    # Engine.stop: shown at once, until the session drops the command
        self.on_stop_record = None               # Engine: called when the session has dropped the command

    # -- output
    def emit(self, type_: str, **fields) -> dict:
        with self.lock:
            e = E.event(type_, self.clock() - self.t0, **fields)
            self.emit_fn(e)
            return e

    def hello(self) -> None:
        with self.lock:
            self.emit("hello", mode=self.mode, voice=self.voice)
            self.emit("state", state=self.state, prev=None)
            if self.texting:
                self.emit("typing", on=True)

    def set_listening(self, on: bool) -> None:
        with self.lock:
            self.listening = on
            self._state()

    def set_texting(self, on: bool) -> None:
        with self.lock:
            if on or self.texting:               # (on again: the box gets the keyboard back)
                self.texting = on
                self.emit("typing", on=on)

    def level(self, x: float) -> None:
        """The microphone's level (0..1). Nothing when not listening."""
        if self.listening:
            self.emit("level", level=round(min(1.0, max(0.0, float(x))), 3))

    def problem(self, text: str, sub: str = "") -> None:
        """Something can't be used (also from the voice thread)."""
        self.emit("reply", kind="problem", text=text, sub=sub)

    def stop_requested(self) -> None:
        """Engine.stop (the interface's thread): show "stopped" now, before the session gets to the stop."""
        with self.lock:
            self.stopping = True
            self._state()

    def _state(self) -> None:
        s = ("stopped" if self.stopping else "confirming" if self.confirming else "acting" if self.acting
             else "thinking" if self.thinking or self.agent else "listening" if self.in_command or self.listening else "idle")
        if s != self.state:
            prev, self.state = self.state, s
            self.emit("state", state=s, prev=prev)

    # -- the session's observer
    def __call__(self, rec: dict, session) -> None:
        with self.lock:
            try:
                getattr(self, "_on_" + rec["event"], lambda r: None)(rec)
            except Exception as e:               # noqa: BLE001 - the interface must never take the session down
                self.emit("error", where=f"ui:{rec['event']}", message=f"{type(e).__name__}: {e}")
            self._state()

    def _start_command(self) -> None:
        if not self.in_command:
            self.in_command, self.words, self.shown = True, [], 0
            self.emit("command", phase="start")

    def _on_typed(self, rec) -> None:
        self._start_command()

    def _on_heard(self, rec) -> None:
        self._start_command()
        self.words.append(rec["word"])
        i = len(self.words) - 1
        self.emit("word", i=i, text=rec["word"], revised=i < self.shown)
        self.shown = max(self.shown, i + 1)

    def _on_revise(self, rec) -> None:
        """The final reading replaces the words after the first `keep`: they are heard again right after this. (The session
        also logs a "revise" with what changed: that one has `final`.)"""
        if "keep" in rec:
            self._start_command()
            self.words = self.words[:rec["keep"]]

    def _on_revise_done(self, rec) -> None:
        for i in range(len(self.words), self.shown):         # the final reading is shorter: the rest goes blank
            self.emit("word", i=i, text="", revised=True)

    def _on_thinking(self, rec) -> None:
        self.thinking = rec["on"]

    def _on_plan(self, rec) -> None:
        self.n_action += 1
        rect = [float(x) for x in rec["rect"]] if rec.get("rect") else None
        self.action = {"id": self.n_action, "label": rec["label"]}
        self.emit("action", id=self.n_action, kind=rec["kind"], label=rec["label"], rect=rect, mode=self.mode)
        self.acting = True

    def _on_result(self, rec) -> None:
        a, self.action, self.acting = self.action, None, False
        if a is not None:
            self.emit("result", action=a["id"], status=rec["status"], label=L.result_label(rec["status"], a["label"], rec["reason"]),
                      why=L.short_reason(rec["status"], rec["reason"]))

    def _on_ask(self, rec) -> None:
        self.n_confirm += 1
        self.pending_confirm, self.confirming = self.n_confirm, True
        self.emit("confirm", id=self.n_confirm, what=rec["what"], reason=L.confirm_reason(rec["reason"]))

    def _on_confirm(self, rec) -> None:
        if self.pending_confirm is not None:
            self.emit("confirm_result", id=self.pending_confirm, answer="yes" if rec["answer"] else "no")
        self.pending_confirm, self.confirming = None, False

    def _on_agent(self, rec) -> None:
        phase = rec["phase"]
        name = self.agent = rec["label"] if phase == "start" else self.agent
        self.emit("agent", phase=phase, label=name, text=rec["text"] if phase == "plan" else "",
                  status=rec["status"] if phase == "end" else None)
        if phase == "end":
            self.agent = ""

    def _on_reply(self, rec) -> None:
        self.emit("reply", kind=rec["kind"], text=rec["text"], sub=rec["sub"])

    def _on_answered(self, rec) -> None:
        """The person said something to a question, or let it pass: its bubble goes."""
        self.emit("reply", kind="question", text="", sub="")

    def _on_aside(self, rec) -> None:
        """Said while a task runs: it goes to the model that works on it."""
        self.emit("note", text=f"“{rec['text']}”", sub="Taking that into account")

    def _on_stop(self, rec) -> None:
        self.confirming = self.acting = self.thinking = False
        self.pending_confirm, self.agent, self.action = None, "", None
        self.stopping = True
        self._state()
        self.stopping = False
        if self.on_stop_record is not None:
            self.on_stop_record()

    def _on_end(self, rec) -> None:
        stopped = bool(rec.get("stopped"))
        if self.in_command or stopped:           # (else only a filler was heard, "okay": the line keeps what it shows)
            self.emit("command", phase="end", utterance=rec.get("utterance") or "", stopped=stopped)
        self.in_command = self.acting = self.confirming = self.thinking = False
        self.agent, self.action = "", None


SETTLE_S = 0.05                                  # after a request was typed: the app in front has the keyboard again


class Stopped(Exception):
    """Raised by GatedOps for an input event asked for after a stop (Hands turns it into a FAILED result)."""


class StopGate:
    """What makes a stop take effect at once, while something is in flight.

    `close(why)` comes from the interface's thread: from then on no action runs (GatedHands), typing stops before its next
    piece (GatedOps) and a question is a no. What was already typed is left where it is: deleting it could eat what the
    person is typing. `open()` runs when the session has dropped the command: the next one acts again."""

    def __init__(self):
        self._closed = threading.Event()
        self.why = ""

    def close(self, why: str) -> None:
        self.why = why
        self._closed.set()

    def open(self) -> None:
        self._closed.clear()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def check(self) -> None:
        if self._closed.is_set():
            raise Stopped(self.why or "stop")


def _points(args) -> list:
    """Where on the screen these arguments of a mouse action are: a drag has two places, a scroll may have none."""
    ends = args[:2] if args and isinstance(args[0], (tuple, list)) else [args[:2]]
    return [tuple(map(float, p)) for p in ends if len(p) == 2 and None not in p]


class GatedOps:
    """MacOps behind the gate: every call that does something checks it first; reading passes through. Typing is cut into
    pieces so that a stop lands between two of them."""

    ACTING = ("set_attr", "activate", "run", "click", "mouse_click", "mouse_move", "drag", "scroll_by", "key", "press_command")
    MOUSE = ("click", "mouse_click", "drag", "scroll_by")

    def __init__(self, ops, gate: StopGate, text_units: int = 20):
        self._ops, self._gate, self.text_units = ops, gate, text_units
        self.before_keys = None                  # the Mac shell: give the keyboard back to the front app first
        self.before_mouse = self.after_mouse = None      # and take its own window away from under the mouse, and back

    def __getattr__(self, name):
        fn = getattr(self._ops, name)
        if name not in GatedOps.ACTING:
            return fn

        def gated(*a, **k):
            self._gate.check()
            if name == "key":
                self._keys()
                self._gate.check()               # (that can take a moment)
            aside = name in GatedOps.MOUSE and self.before_mouse is not None and self.before_mouse(_points(a))
            try:
                if aside:
                    self._gate.check()
                return fn(*a, **k)
            finally:
                if aside:
                    self.after_mouse()
        return gated

    def _keys(self) -> None:
        if self.before_keys is not None:
            self.before_keys()

    def type_text(self, text: str) -> None:
        for chunk in utf16_chunks(text, self.text_units):
            self._gate.check()
            self._keys()
            self._gate.check()
            self._ops.type_text(chunk)


class GatedHands:
    """Hands behind the gate: after a stop, nothing is done any more."""

    def __init__(self, hands, gate: StopGate):
        self._hands, self._gate = hands, gate
        hands.ops = GatedOps(hands.ops, gate)

    def __getattr__(self, name):
        return getattr(self._hands, name)

    def execute(self, plan, dry_run: bool = True):
        if self._gate.closed:
            return plan.failed(L.STOPPED + (self._gate.why or "stop"))
        r = self._hands.execute(plan, dry_run=dry_run)
        if self._gate.closed and r.status == H.FAILED:       # it was cut short
            r.reason = L.STOPPED + (self._gate.why or "stop")
        return r


class Engine:
    """One Session on a worker thread, fed from an input queue: the voice source while listening, a stop, answers."""

    def __init__(self, session, translator: Translator, voice=None, screen_off=None):
        """voice: fastcu.live.voice.VoiceSource. screen_off() -> "the screen is locked" | "the display is asleep" | ""."""
        self.session, self.tr, self.voice, self.screen_off = session, translator, voice, screen_off
        self.inbox: queue.Queue = queue.Queue()
        self.thread: threading.Thread | None = None
        self._voice_thread: threading.Thread | None = None
        self._utterance_open = False
        self._drain = None                       # set while a listen(False, flush=True) lets the last words through
        self._vlock = threading.Lock()           # listening on / off against the voice thread's own end
        self._voice_running = False              # the voice thread is there (it reopens the microphone itself)
        self._primed = False                     # prime(): the microphone is open ahead of listening
        self._held = False                       # the listening that is on came from the hold keys
        self.closed = False
        self.listen_at_start = False
        self.tr.voice = voice is not None
        if voice is not None:
            voice.listening = lambda: self.tr.listening      # nothing is sent to the speech model while this says False
            voice.on_level = self.tr.level
        self.gate = StopGate()
        session.stop_gate = self.gate
        session.hands = GatedHands(session.hands, self.gate)
        self.ops = session.hands.ops             # (the shell hooks before_keys into it)
        self.tr.on_stop_record = self.gate.open

    def events(self):
        """The session's word source."""
        while (ev := self.inbox.get()) is not None:
            if ev.kind == TYPED:
                time.sleep(SETTLE_S)
            yield ev

    # -- commands from the interface
    def command(self, c: dict) -> None:
        E.validate_command(c)
        name = c["cmd"]
        if name == "ready":
            self.tr.hello()
        elif name == "stop":
            self.stop("stop")
        elif name == "listen":
            self.listen(c["on"])
        elif name == "say":
            if self.tr.texting and c["text"].strip():
                self.inbox.put(WordEvent(TYPED, c["text"].strip()))
        elif name == "draft":                    # the connection is open by the time the request is sent
            threading.Thread(target=self.session.pilot.warm, name="fastcu-warm", daemon=True).start()
        elif name == "confirm" and c["id"] == self.tr.pending_confirm:       # (else it is no longer asked)
            self.inbox.put(WordEvent(ANSWER, c["answer"]))
        # "layout" and "leave" are for the shell

    def stop(self, why: str = "stop", end: bool = True) -> None:
        """Nothing more is done from now on (StopGate), a pending question is a no, the capsule shows "stopped" at once; then
        the session drops what is pending. end: text mode is over too, and what was asked and done is forgotten."""
        stays = self.tr.texting and not end
        self.gate.close(why)
        self.tr.stop_requested()
        if self.tr.listening:
            self.listen(False)
        if not stays:
            self.tr.set_texting(False)
        self.inbox.put(WordEvent(STOP, KEEP if stays else ""))

    def text(self) -> None:
        """Text mode: the microphone goes off, and requests are typed into the capsule. What was asked and done stays known, also
        when listening is switched on instead. Only stop() ends it."""
        if self.tr.listening:
            self.listen(False, forget=False)
        self.tr.set_texting(True)

    def listen(self, on: bool, flush: bool = False, tail_s: float = 0.0, held: bool = False, forget: bool = True) -> None:
        """Listening on / off. `flush` (with `on` False; the hold key was let go): the command ends here, so the
        microphone closes after `tail_s`, the words the recogniser still holds are let through, the command
        ends and only then listening goes off. A plain listen(False) drops what was still held. `held` (with
        `on`; the hold keys): the speaker is talking NOW, so the recogniser starts on the first block of audio
        instead of waiting for the level detector to find speech."""
        why = self.screen_off() if on and self.screen_off is not None else ""
        if why:                                  # nothing could be done anyway (fastcu.live.macos.ScreenLocked)
            self.tr.problem("I can't listen now.", why[:1].upper() + why[1:] + ".")
            return
        if self.voice is None:
            if on:
                self.tr.problem("There is no microphone in this run.")
            return
        audio = self.voice.audio
        with self._vlock:
            if (not on and flush and self.tr.listening
                    and self._voice_running):
                self._drain = token = object()

                def end():
                    with self._vlock:
                        if self._drain is token:     # not listening again meanwhile, not stopped another way
                            audio.close()            # the voice loop ends: held words, `end`, then listening off
                if tail_s > 0:
                    t = threading.Timer(tail_s, end)
                    t.daemon = True
                    t.start()
                else:
                    audio.close()
                return
            self._drain = None
            self._primed = False
            if not on and self._utterance_open:
                self.inbox.put(WordEvent(END))
                self._utterance_open = False
            self.tr.set_listening(on)
            if on:
                self.tr.set_texting(False)
            if not on and not flush and forget:      # (the hold keys go up after each command: that is no end)
                self.inbox.put(WordEvent(FORGET))
            if not on:
                # the microphone is closed while not listening (macOS's orange indicator goes away); the voice
                # thread ends within a block or two, and the next listen opens it again
                audio.close()
                return
            self._held = bool(held)
            self.session.held_listen = self._held   # the release ends the command: no pause is held open
            listener = self.voice.listener       # held: starts at once, ends at the release; else: at a pause
            (listener.begin if held else listener.unhold)()
            if not self._voice_running:
                # (a voice thread that is still closing the microphone sees `listening` at its end and opens
                # it again itself: a hold that follows a release at once is never lost, and nothing waits here)
                audio.closed = False
                self._voice_running = True
                self._voice_thread = threading.Thread(target=self._voice_main, name="fastcu-voice", daemon=True)
                self._voice_thread.start()

    def prime(self) -> None:
        """Open the microphone ahead of listening (the hold keys just went down; whether it is a hold or a
        shortcut is known a moment later). Nothing heard is passed on until listen(True), and unprime() closes
        the microphone again if it was a shortcut. The time the microphone takes to open (about 0.2 s) then
        runs during the hold's short wait instead of after it, and the listener's lead-in keeps what was said
        meanwhile."""
        if self.voice is None or self.closed or (self.screen_off is not None and self.screen_off()):
            return
        audio = self.voice.audio
        with self._vlock:
            if self.tr.listening or self._voice_running:
                return
            audio.closed = False
            self._primed = self._voice_running = True
            self._voice_thread = threading.Thread(target=self._voice_main, name="fastcu-voice", daemon=True)
            self._voice_thread.start()

    def unprime(self) -> None:
        """It was not a hold: the microphone opened by prime() closes, and what it heard is dropped."""
        with self._vlock:
            if self._primed and not self.tr.listening:
                self.voice.audio.close()
            self._primed = False

    def _voice_main(self) -> None:
        """The voice thread: one pass per opening of the microphone, again while listening is (back) on."""
        audio = self.voice.audio
        try:
            while True:
                self._voice_loop()
                with self._vlock:
                    if self._drain is not None and not self.closed:  # listen(False, flush=True): the command is over
                        self._drain = None
                        if self._utterance_open:
                            self.inbox.put(WordEvent(END))
                            self._utterance_open = False
                        self.tr.set_listening(False)
                    again = self.tr.listening and not self.closed and audio.closed
                    if not again:
                        self._voice_running = False
                        return
                    audio.closed = False                             # listening came back while it was closing
                    if self._held:
                        # ... as a hold: the close of the last opening (Listener.close) has just cleared the
                        # hold this listen(True, held=True) had set, so a pause would end the new command
                        self.voice.listener.begin()
        finally:
            self._voice_running = False

    def _voice_loop(self) -> None:
        for ev in self.voice.events():
            if self.closed:
                return
            if not self.tr.listening:
                continue                         # words heard while not listening are dropped
            self._utterance_open = ev.kind == WORD or (self._utterance_open and ev.kind != END)
            self.inbox.put(ev)

    # -- running
    def start(self) -> threading.Thread:
        def run():
            try:
                self.session.run(self)
            except Exception as e:               # noqa: BLE001 - said, not lost with the thread
                self.tr.emit("error", where="engine", message=f"{type(e).__name__}: {e}")
        self.thread = threading.Thread(target=run, name="fastcu-engine", daemon=True)
        self.thread.start()
        if self.listen_at_start:
            self.listen(True)
        return self.thread

    def close(self) -> None:
        self.closed = True
        self.stop("quit")
        self.inbox.put(None)
