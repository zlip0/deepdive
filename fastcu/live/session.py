"""One conversation with the Mac: words come in, and at each pause the whole command goes to the Pilot.

    source -> WordEvents -> Session -> Pilot.run(command) -> DONE | UNFINISHED | IGNORED | FAILED | STOPPED

At a shorter pause before that, the Pilot is told what was said so far, so that its answer may be there sooner (`guess`).

The session keeps what belongs to talking: half a sentence waits for the rest, "stop" stops, a question waits for a clear
yes, and what is said while a task runs is handed to that task (Heard). What to do about a command is the Pilot's
(fastcu.live.sight).

Everything that happens is written to the trace, and told to the interface (`observer`).
"""
from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass

from .speech import ANSWER, BROKEN, END, KEEP, PAUSE, REVISE, STOP, TYPED, WORD, WordEvent
from .texts import Texts
from .trace import Trace
from .words import LEAD, filler, noise, plain

DONE, UNFINISHED, IGNORED, FAILED, STOPPED = "done", "unfinished", "ignored", "failed", "stopped"    # how a command ended
TOLD, QUESTION, PROBLEM = "answer", "question", "problem"     # what a reply is
HOLDS, HOLD_S = 3, 2.5      # half a sentence waits this long for the rest, at most so many times in one command
STORY_MAX = 60000           # of what was heard and done since listening began, the newest this many characters are kept: about half an hour
YES_S, LIGHT_S = 30.0, 12.0 # how long a question to confirm, and a "did you mean ...?", wait for an answer
SOON_S = 0.6                # what is heard sooner than this was said before the question could be read
YES_SURE = frozenset(("yes", "yep", "yup", "confirm", "confirmed"))
YES_WITH = YES_SURE | frozenset(("yeah", "ok", "okay", "sure", "please", "do", "it", "go", "ahead", "that", "right"))
NO_FIRST = frozenset(("no", "nope", "nah", "not", "dont", "don't", "cancel", "stop", "wait", "never"))

_EOF = object()             # the source of words has ended


@dataclass
class _HoldOver:
    """The rest of a half sentence did not come in time."""
    token: int


def yes_or_no(words) -> bool | None:
    """The answer to "really?": True only when all of it is a yes ("yeah" alone is said all the time), None for other talk."""
    ws = plain(words)
    if any(w in NO_FIRST for w in ws[:1]) or (ws and ws[0] in LEAD and any(w in NO_FIRST for w in ws[1:2])):
        return False
    pairs = set(zip(ws, ws[1:]))
    if ws and all(w in YES_WITH for w in ws) and (YES_SURE & set(ws) or pairs & {("do", "it"), ("go", "ahead")}):
        return True
    return None


class Heard:
    """What is said during a task: taken out of the session's queue one whole utterance at a time, so that it can change
    what the task does. What belongs to the session (a stop, half a sentence) goes back to it at the end."""

    def __init__(self, session, clock=time.monotonic):
        self.session, self.clock = session, clock
        self.words, self.open, self.later, self.stopped = [], [], [], False
        self.unused: list[str] = []                    # told to the model, which ended the task without a step for it
        self.typed: set[str] = set()                   # of what was said: this was written
        self.first, self.also = "", {}                 # how the words were first read; what was said -> that, where it was different
        session.hearing = self

    def _next(self, wait: float):
        """The next event, or None when there is none within `wait` seconds."""
        s = self.session
        if s.deferred:
            return s.deferred.pop(0)
        if s.eof:
            return None
        try:
            ev = s.events.get(timeout=wait) if wait > 0 else s.events.get_nowait()
        except queue.Empty:
            return None
        if ev is _EOF:
            s.eof = True
            return None
        return ev

    def _take(self, ev, answer: bool) -> str:
        """The utterance this event ends, or ""."""
        if isinstance(ev, _HoldOver) or ev.kind in (ANSWER, PAUSE):     # of a pause or a question that is over
            return ""
        if ev.kind == STOP:
            self.stopped = True
            self.later.append(ev)
            return ""
        if ev.kind == TYPED:
            self.stopped = self.session.is_stop(ev.text)
            if self.stopped:
                self.session.log("stop", why="stop word")
                return ""
            self.typed.add(ev.text)
            return ev.text
        self.open.append(ev)
        if ev.kind == WORD:
            self.words.append(str(ev.text))
        elif ev.kind == REVISE:
            self.first, self.words = " ".join(self.words), ev.text.split()
        if ev.kind != END:
            return ""
        said, first, self.words, self.open, self.first = " ".join(self.words), self.first, [], [], ""
        if first and plain(first) != plain(said):
            self.also[said] = first
        if not said or ev.text == BROKEN:
            return ""
        if self.session.is_stop(said):
            self.stopped = True
            self.session.log("stop", why="stop word")
            return ""
        return "" if not answer and noise(said) else said

    def both(self, said: str) -> str:
        """What was said, with the other reading of it."""
        return f"{said} (also heard: {self.also[said]})" if said in self.also else said

    def take(self) -> list[str]:
        """What was said by now."""
        out = []
        while not self.stopped:
            ev = self._next(0)
            if ev is None:
                break
            said = self._take(ev, False)
            if said:
                out.append(said)
        return out

    def wait(self, seconds: float, stop=lambda: False) -> list[str]:
        """The answer to a question: the next thing said, [] when nothing is. Nobody is cut off in the middle of it."""
        end = self.clock() + seconds
        while not self.stopped and not stop() and self.clock() < (end + seconds if self.words else end):
            if self.session.eof and not self.session.deferred:
                break
            ev = self._next(0.1)
            said = self._take(ev, True) if ev is not None else ""
            if said:
                return [said]
        return []

    def close(self) -> None:
        """What was not used is the session's next."""
        again = [] if self.stopped else [WordEvent(k, w) for said in self.unused for k, w in
                                         ([(TYPED, said)] if said in self.typed else [*((WORD, w) for w in said.split()), (END, "")])]
        self.session.deferred[:0] = again + self.later + self.open
        self.later, self.open, self.words, self.unused = [], [], [], []


class Session:
    def __init__(self, pilot, hands, *, events: "queue.Queue | None" = None, trace: Trace | None = None, out=print,
                 dry_run: bool = True, stop_words=("stop",), observer=None, handoff=None):
        """observer(record, session): gets every trace record, and what the interface alone needs (`note`).
        handoff: fastcu.agent.Handoff, the reasoning model's settings."""
        self.pilot, self.hands, self.handoff = pilot, hands, handoff
        self.events = events if events is not None else queue.Queue()
        self.deferred: list = []                 # events that come before the queue's
        self.eof = False
        self.trace, self.observer, self.out = trace or Trace(None), observer, out
        self.dry_run = dry_run
        self.stop_words = {w.lower() for w in stop_words}
        self.stop_gate = None                    # fastcu.ui.engine.StopGate: closed at once by a stop
        self.front: dict = {}                    # the app in front, as the Pilot last saw it (never sent anywhere)
        self.hearing: Heard | None = None
        self.did: list = []                      # what the pilot did for the command it is on, a line for each step
        self.story: list[dict] = []              # {"asked", "done"} or {"overheard"}: all since listening began, in memory only
        self.texts = Texts()                     # what fields held before DeepDive changed them; in memory only
        self.hold_token = 0
        self.guess = None                        # fastcu.live.sight.Guess: what the Pilot asked at a short pause
        self._reset()

    def _reset(self) -> None:
        if self.guess is not None:               # nobody wants to know any more
            self.guess.off, self.guess = True, None
        self.words: list[str] = []               # the command so far
        self.heard: list[str] = []               # the same, with a "stop" that is still being held
        self.also: list[str] = []                # how these words were first read, where that was different
        self.wrote = False                       # the command was typed: nothing in it is misheard, or meant for someone else
        self.stop_held = False                   # "stop" was said: a word after it makes it a part of the command
        self.holds = self.carried = 0            # pauses waited through; words heard before the last of them
        self.hold_token += 1                     # a timer that still runs finds nothing to end

    # -- the record of what happens
    def log(self, event: str, **data) -> None:
        rec = self.trace.log(event, **data)
        if self.observer is not None:
            self.observer(rec, self)

    def note(self, event: str, **data) -> None:
        """For the interface only."""
        if self.observer is not None:
            self.observer({"event": event, **data}, self)

    def reply(self, kind: str, text: str, sub: str = "") -> None:
        """Something DeepDive says to the person: a TOLD (an answer), a QUESTION or a PROBLEM."""
        self.out(f"  [{kind}] {text}" + (f" {sub}" if sub else ""))
        self.log("reply", kind=kind, text=text, sub=sub)

    @property
    def stopped(self) -> bool:
        return self.stop_gate is not None and self.stop_gate.closed

    def remember(self, said: str, meant: bool = True) -> None:
        """meant: it was said to DeepDive. Everything else that was heard is kept too: the next words may go on from it."""
        also = {"also_heard": self.also} if self.also else {"typed": True} if self.wrote else {}
        self.story.append({"asked": said, **also, "done": self.did or ["nothing was done"]} if meant else {"overheard": said, **also})
        size = [len(json.dumps(e, ensure_ascii=False)) for e in self.story]
        if sum(size) > STORY_MAX:                      # a good part at once: as long as its beginning stays, the model reads it faster
            while len(self.story) > 1 and sum(size) > STORY_MAX * 3 // 4:
                self.story.pop(0), size.pop(0)

    def forget(self) -> None:
        """Listening is over: the next one starts with nothing known."""
        self.story, self.did = [], []
        self.texts.clear()

    # -- events
    def run(self, source) -> None:
        """Words from the source (read on a thread of its own), until it ends."""
        self.eof = False

        def read():
            try:
                for ev in source.events():
                    self.events.put(ev)
            finally:
                self.events.put(_EOF)
        threading.Thread(target=read, name="fastcu-words", daemon=True).start()
        while self.deferred or not self.eof:
            ev = self.deferred.pop(0) if self.deferred else self.events.get()
            if ev is _EOF:
                self.eof = True
            else:
                self.on_event(ev)

    def on_event(self, ev) -> None:
        if self.stopped and getattr(ev, "kind", "") != STOP:
            return                                     # it was said, typed or waited for before the stop, which is on its way
        if isinstance(ev, _HoldOver):
            self._hold_over(ev)
        elif ev.kind == WORD:
            self.word(ev.text)
        elif ev.kind == PAUSE:
            self.pause(ev.text)
        elif ev.kind == REVISE:
            self.revise(ev.text)
        elif ev.kind == STOP:
            self.drop("stop")
            if ev.text != KEEP:
                self.forget()
        elif ev.kind == TYPED:
            self.typed(ev.text)
        elif ev.kind == END and ev.text == BROKEN:     # the speech model failed (that was said): half a command is none
            self.log("end", utterance=" ".join(self.words), ignored="the speech model failed")
            self._reset()
        elif ev.kind == END:
            self.end()

    def is_stop(self, said) -> bool:
        real = [w for w in plain(said) if w not in LEAD]
        return bool(real) and all(w in self.stop_words for w in real)

    def typed(self, text: str) -> None:
        """A whole request at once, word for word as it was written."""
        if self.words:                                 # half a sentence that was said before
            self.remember(" ".join(self.words), meant=False)
        self._reset()
        if self.is_stop(text):
            return self.drop("stop word")
        self.words, self.wrote, self.did = [text], True, []
        self.log("typed", text=text)
        self._over(text, self.pilot.run(text, self))

    def word(self, w: str) -> None:
        w = str(w)
        if not self.heard and filler(w):               # "ah great, open ...": no part of the command, and not shown
            return self.log("word", word=w, dropped="a filler before the command")
        self.note("heard", word=w)
        self.heard.append(w)
        if w.lower().strip(".,!?") in self.stop_words:
            if self.stop_held:
                return self.drop("stop word")
            self.stop_held = True
            return
        if self.stop_held:                             # "stop the music"
            self.stop_held = False
            self._add(self.heard[-2])
        self._add(w)

    def _add(self, w: str) -> None:
        if not self.words:
            self.pilot.warm()
        self.words.append(w)
        self.log("word", word=w)

    def pause(self, text: str) -> None:
        """The person may have finished. The Pilot can ask now what it would ask then (text: this breath as it is read now); it
        counts only when the command turns out to be just that. Empty `text`: Scribe's final words are on their way, so only look."""
        if not text:
            if not self.stop_held and hasattr(self.pilot, "peek"):
                self.pilot.peek(self)
            return
        keep, new = min(self.carried, len(self.words)), text.split()
        while not keep and new and filler(new[0]):
            new = new[1:]
        said = " ".join(self.words[:keep] + new)
        if self.stop_held or not new or noise(said) or plain(new)[-1:] and plain(new)[-1] in self.stop_words:
            return
        told = self.words[keep:]
        first = " ".join(told + new[len(told):])       # as `revise` will have it
        self.pilot.guess(said, self.also + ([first] if plain(first) != plain(" ".join(new)) else []), self)

    def revise(self, text: str) -> None:
        """The words of this breath as they were finally read."""
        keep, new = min(self.carried, len(self.words)), text.split()
        while not keep and new and filler(new[0]):
            new = new[1:]
        if self.words[keep:] == new:
            return
        self.log("revise", heard=" ".join(self.words), final=text, kept=keep)
        first = " ".join(self.words[keep:])
        also = first if plain(first) != plain(" ".join(new)) else ""
        self.note("revise", keep=keep)
        self.words = self.words[:keep]
        self.heard, self.stop_held = list(self.words), False
        for w in new:
            self.word(w)
        if also:
            self.also.append(also)
        self.note("revise_done")

    def drop(self, why: str) -> None:
        self.out(f"  [stopped: {why}]")
        self.log("stop", why=why)
        self.log("end", utterance=" ".join(self.words), stopped=True)
        if self.words:
            self.did = ["the person said stop before anything was done"]
            self.remember(" ".join(self.words))
        self._reset()

    def end(self) -> None:
        """A pause: the command is over, unless it is only half of one."""
        if self.stop_held:
            return self.drop("stop word")
        said = " ".join(self.words)
        if noise(said):
            self.log("end", utterance=said, ignored="noise")
            return self._reset()
        self.hold_token += 1
        self.did = []
        how = self.pilot.run(said, self)
        if how == UNFINISHED and self.holds < HOLDS:
            return self._hold(said)
        self._over(said, how, "Say it again in one go.")

    def _over(self, said: str, how: str, sub: str = "") -> None:
        if how == UNFINISHED:
            self._half(said, sub)
        self.remember(said, meant=how not in (UNFINISHED, IGNORED))
        self.log("end", utterance=said)
        self._reset()

    def _hold(self, said: str) -> None:
        self.holds += 1
        self.carried, token = len(self.words), self.hold_token
        t = threading.Timer(HOLD_S, lambda: self.events.put(_HoldOver(token)))
        t.daemon = True
        t.start()
        self.log("hold", pending=said, seconds=HOLD_S)

    def _hold_over(self, ev: _HoldOver) -> None:
        if ev.token != self.hold_token or len(self.words) > self.carried:
            return                                     # words came: the command goes on
        said, self.did = " ".join(self.words), []
        self._over(said, self.pilot.run(said, self, whole=True))       # it can ask for what is missing

    def _half(self, said: str, sub: str = "") -> None:
        self.reply(PROBLEM, f"“{said}” didn't sound finished.", sub)

    # -- questions to the person
    def ask(self, what: str, reason: str, same=None) -> bool:
        """Asked on a card, and answered by voice or by a click. same: see `ask_light`."""
        self.note("ask", what=what, reason=reason)
        q = f"{what} {reason}"
        yes = self.ask_light(q, same) if same else self.confirm(q)
        self.log("confirm", what=what, reason=reason, answer=yes)
        return yes

    def ask_light(self, q: str, same) -> bool:
        """A question where nothing can go wrong: "yeah" will do, or the thing's own name (same(words)), and whoever asks for
        something else has said no."""
        def answer(ws):
            said, all_words = yes_or_no(ws), plain(ws)
            if said is not None or not all_words:
                return said
            if all(w in YES_WITH for w in all_words) or same([w for w in all_words if w not in YES_WITH]):
                return True
            return None if noise(all_words) else False                                 # "hmm" is no answer
        return self.confirm(q, answer, LIGHT_S)

    def confirm(self, q: str, light=None, wait: float | None = None) -> bool:
        """Only a clear yes, said as a whole once the question was there to be read, or a click on its button. Other talk is
        no answer: it is handled after this. Silence is a no."""
        self.out(f"  {q}  [yes / confirm / do it / go ahead, or no]")
        wait = YES_S if wait is None else wait
        shown = time.monotonic()
        kept, self.deferred = self.deferred, []        # said before the question
        early = bool(self.hearing is not None and self.hearing.words)       # someone is in the middle of a sentence
        words, events, answer = [], [], None
        while answer is None:
            if self.stopped or self.eof or time.monotonic() > shown + wait + (10 if words else 0):
                answer = False
                break
            try:
                ev = self.events.get(timeout=0.1)
            except queue.Empty:
                continue
            kind = getattr(ev, "kind", None)
            if ev is _EOF:
                self.eof = True
            elif kind == PAUSE:
                continue
            elif kind == ANSWER:
                answer = ev.text == "yes"
            elif kind == STOP:
                kept, answer = [ev, *kept], False
            elif kind not in (WORD, REVISE, END, TYPED):
                kept.append(ev)
            else:
                events.append(ev)
                if kind == WORD:
                    early = early or (not words and ev.t < shown + SOON_S)
                    words.append(str(ev.text))
                elif kind == REVISE:
                    words = ev.text.split()
                else:
                    if kind == TYPED:
                        words, early = ev.text.split(), ev.t < shown + SOON_S
                    said = None if early or ev.text == BROKEN else (light or yes_or_no)(words)
                    if said is None or (said is False and (len(words) > 4 or light and yes_or_no(words) is None)):
                        kept += events                 # "no, change the subject first" is also a request
                    answer, words, events, early = said, [], [], False
        self.deferred = kept + events + self.deferred
        return bool(answer)
