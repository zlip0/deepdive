"""What the app does about what is said (fastcu.live.sight): what the reasoning model is sent, what is done with its answers on a
made-up Mac, and what is said when it can't be used. Only the network and the screen are fakes."""
import io
import json
import queue
import threading
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from fake_macos import AXUIElementRef, NSArray, World, element
from fastcu import settings as ST
from fastcu.agent import Handoff, ModelError
from fastcu.live import hands as H
from fastcu.live import macos
from fastcu.live import picture as PIC
from fastcu.live import session as SE
from fastcu.live import sight as S
from fastcu.live import texts as T
from fastcu.live.speech import BROKEN, END, PAUSE, REVISE, STOP, TYPED, WORD, WordEvent
from fastcu.mac import ax
from fastcu.mac import menus as M
from fastcu.ui.engine import Engine, Translator

SCREEN = (0.0, 0.0, 1440.0, 900.0)
SHOT = PIC.Picture(b"\xff\xd8the screen", (1568, 980), SCREEN)
HERE = [360.0, 450.0, 144.0, 90.0]            # where a thing is when a test does not say it; its middle: (432, 495)


class Display:
    def __init__(self):
        self.on, self.moves, self.taken, self.now, self.gone, self.rolls = True, True, 0, None, [], True

    def allowed(self):
        return self.on

    def take(self, pid=None):
        self.taken += 1
        return SHOT

    def place(self, pid=None):
        return PIC.Picture(b"", (0, 0), SCREEN)

    def sample(self, pid=None):
        return self.now() if self.now else None

    differ, touched = staticmethod(PIC.Display.differ), staticmethod(PIC.Display.touched)

    def scrolled(self, a, b, at):
        return self.rolls

    def settle(self, *a, **k):
        return self.moves

    def share(self, a, b, frame):
        return 1.0 if self.gone and self.gone.pop(0) else 0.0


@pytest.fixture
def mac(monkeypatch):
    w = World()
    field = {"role": "AXTextField", "description": "Secret field", "value": "typed before"}
    w.add_app("Brave Browser", "com.brave.Browser", 500, front=True, focused=field, window={
        "role": "AXWindow", "title": "Private title", "children": [{"role": "AXButton", "title": "Hidden button"}]})
    w.launchable["Notes"] = ("com.apple.Notes", 700)
    w.where = lambda what: HERE
    w.install(monkeypatch)
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    monkeypatch.setattr(SE, "HOLD_S", 0.05)
    yield w


class Run:
    """A whole session: `say` gives it a command, `seen` is what the interface was told. thoughts: the model's answers in turn."""

    def __init__(self, mac, thoughts=(), dry=False, engine=False, key=True, **settings):
        self.mac, self.thoughts = mac, list(thoughts)
        self.thought, self.seen, self.out = [], [], []
        self.how = []                              # of each question: was it asked without thinking?
        self.quick, self.again = None, []          # that question; its answers with thinking, when they are other ones
        self.display = Display()
        values = {k: d for k, (d, *_) in ST.SCHEMA.items()} | {k.replace("__", "."): v for k, v in settings.items()}
        self.handoff = Handoff(values, env={"AI_GATEWAY_API_KEY": "sk-0123456789abcdef0123"} if key else {},
                               factory=lambda provider, env, thinking: NS(complete=self.model, warm=lambda: None))
        pilot = S.Pilot(self.display, S.reasoner_of(self.handoff),
                        lambda: [{"name": "Notes", "path": "", "bundle_id": "com.apple.Notes"}], handoff=self.handoff)
        self.events, self.answer = queue.Queue(), None
        self.ui = Translator(self.hud, mode="show" if dry else "act")
        self.s = SE.Session(pilot, H.Hands(macos.MacOps(ax.MacReader())), events=self.events, observer=self.ui,
                            out=self.out.append, dry_run=dry, handoff=self.handoff)
        self.engine = Engine(self.s, self.ui) if engine else None

    def hud(self, e):
        self.seen.append(e)
        if e["type"] == "confirm" and self.answer:       # a person answers once they are asked
            for text in [self.answer] if isinstance(self.answer, str) else self.answer:
                self.speak(text, after=2.0)

    def speak(self, text, final=None, after=0.0):
        """Said now (or `after` seconds later), while something else may be going on."""
        for w in text.split():
            self.events.put(WordEvent(WORD, w, time.monotonic() + after))
        if final:
            self.events.put(WordEvent(REVISE, final))
        self.events.put(WordEvent(END))

    def later(self):
        """What the task left for the session, handled as its loop does."""
        while self.s.deferred:
            self.s.on_event(self.s.deferred.pop(0))
        return self

    def model(self, system, user, image=None, quick=False):
        if not quick and self.quick == user:       # the same once more, with thinking: it stays with its answer
            self.quick = None
            if not self.again:
                return self.answered if isinstance(self.answered, str) else json.dumps(self.placed(self.answered))
            self.thoughts.insert(0, self.again.pop(0))
        self.quick = user if quick else None
        self.how.append(quick)
        self.thought.append(("", system, user, image))
        again = not self.thoughts and json.loads(user)["done"][-1] == S.DOUBT         # "are you sure?": it stays with its answer
        r = self.answered if again else self.thoughts.pop(0)
        if callable(r):
            r = r()
        if isinstance(r, Exception):
            raise r
        self.answered = r
        return r if isinstance(r, str) else json.dumps(self.placed(r))

    def placed(self, thought):
        """This answer with the places the test did not write down."""
        out = json.loads(json.dumps(thought))
        for step in out.get("steps", []):
            if step["do"] not in ("press", "scroll", "wait", "open_app", "open_website") or step.get("what"):
                step.setdefault("at", at(self.mac.where(step.get("into") or step.get("what") or "")))
                if step["do"] == "drag" and step.get("to"):
                    step.setdefault("to_at", [650, 150])
        return out

    def say(self, text, end=True):
        for w in text.split():
            self.s.on_event(WordEvent(WORD, w))
        if end:
            self.s.on_event(WordEvent(END))
        return self

    def said(self):
        """What DeepDive said, in its bubble: (kind, text, sub)."""
        return [(e["kind"], e["text"], e["sub"]) for e in self.seen if e["type"] == "reply" and e["text"]]

    def results(self):
        return [(e["status"], e["label"]) for e in self.seen if e["type"] == "result"]

    def ends(self):
        """How each task ended."""
        return [e["status"] for e in self.seen if e["type"] == "agent" and e["phase"] == "end"]

    @property
    def clicks(self):
        return [e["pos"] for e in self.mac.events if isinstance(e, dict) and e.get("mouse") == 1]

    @property
    def keys(self):
        """What was pressed, without what a real keyboard adds to an arrow by itself."""
        return [(e["key"], e.get("flags", 0) & ~(macos.FN | macos.PAD)) for e in self.mac.events if isinstance(e, dict) and e.get("down") and "text" not in e]


def told(r, i=-1):
    """What the reasoning model was told."""
    return json.loads(r.thought[i][2])


def asked(r):
    """The requests it was told, one after the other."""
    all_ = [told(r, i)["asked"] for i in range(len(r.thought))]
    return [a for i, a in enumerate(all_) if i == 0 or a != all_[i - 1]]


# ---------------------------------------------------------------- what leaves the Mac

def test_what_is_typed_is_meant_and_known_as_typed(mac):
    r = Run(mac, [{"finished": True, "say": "Hi."}, {"heard": "for_you", "finished": True, "say": "Yes."}])
    r.s.on_event(WordEvent(TYPED, "ok hi"))
    assert (told(r)["asked"], told(r)["typed"]) == ("ok hi", True) and S.HEAR not in r.thought[0][1] and r.ends() == ["done"]
    r.say("and are you there")
    assert "typed" not in told(r) and S.HEAR in r.thought[1][1] and told(r)["earlier"][0]["typed"] is True


def test_an_app_name_that_was_typed_wrong_is_asked_about(mac):
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "cloud"}], "finished": True}])
    r.s.pilot.apps, r.answer = lambda: CLAUDE, "yes"
    mac.launchable["Claude"] = ("x.claude", 800)
    r.s.on_event(WordEvent(TYPED, "open cloud"))
    assert [e["reason"] for e in r.seen if e["type"] == "confirm"] == ["You wrote “cloud”."] and mac.opened == ["Claude"]


def test_the_reasoning_model_is_sent_the_picture_and_its_own_steps(mac):
    r = Run(mac, [
        {"plan": ["Open the article"], "steps": [{"do": "click", "what": "the China link in the text"}]},
        {"plan": [], "steps": [], "finished": True}]).say("get to china by links")
    assert [t[3] for t in r.thought] == [SHOT.jpeg, (SHOT.jpeg, SHOT.jpeg)]                 # after its steps also the picture before them
    first, second = (json.loads(t[2]) for t in r.thought)
    assert first == {"asked": "get to china by links", "done": ["nothing yet"], "plan": []}
    assert second == {"asked": "get to china by links", "done": ["click the China link in the text" + S.CHANGED],
                      "plan": ["Open the article"]}
    for t in r.thought:
        assert not any(x in t[1] + t[2] for x in ("Brave", "Private title", "Hidden button", "typed before"))
    assert r.clicks == [(432.0, pytest.approx(495.0))] and r.ends() == ["done"]


# ---------------------------------------------------------------- one action

def test_an_app_that_is_not_here_is_said_and_nothing_else_opens(mac):
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "chrome"}]}, {"finished": True, "say": "It isn't here."}]).say("open chrome")
    assert mac.opened == [] and "no app called “chrome” is on this Mac" in told(r)["done"][0]
    apps = [{"name": n} for n in ("Home", "Visual Studio Code", "Brave Browser", "Notes", "Calendar")]
    named = lambda s: (S.app_named(s, apps) or {}).get("name")                     # noqa: E731
    assert [named(x) for x in ("chrome", "vs code", "my brave window", "the notes app", "calender", "")] == [
        None, "Visual Studio Code", "Brave Browser", "Notes", "Calendar", None]


YES = {"finished": True, "say": "Yes, I can. What do you need?"}


def test_talking_to_it_is_answered_by_the_reasoning_model(mac):
    r = Run(mac, [YES]).say("can you hear me")
    assert r.said() == [("answer", "Yes, I can. What do you need?", "")] and r.ends() == ["done"]
    assert mac.events == [] and r.results() == [] and r.thought[0][3] == SHOT.jpeg
    assert told(r) == {"asked": "can you hear me", "done": ["nothing yet"], "plan": []}
    kinds = [e["type"] for e in r.seen if e["type"] in ("reply", "agent")]
    assert kinds == ["agent", "reply", "agent"]                            # the reply is there before the end: no bare "Done"


def test_no_reply_is_written_in_the_code_for_what_was_said(mac):
    src = open(S.__file__, encoding="utf-8").read()
    assert "nothing I can do" not in src and "not sure what to do" not in src


def test_a_site_is_never_guessed_from_its_name(mac):
    assert [H.web_address(x) for x in ("my site dot com slash help", "https://a.b/c", "news.example.org", "some new place", "whatever")] == [
        "https://mysite.com/help", "https://a.b/c", "https://news.example.org", "", ""]


# -- a question is answered by a clear yes to it
def asks(mac, answer=(), before=""):
    r = Run(mac)
    r.answer = answer
    if before:
        r.speak(before)
    r.yes = r.s.ask("Send it?", "This may be hard to undo")
    return r


def test_only_a_clear_yes_to_the_question_counts(mac, monkeypatch):
    for yes in ("yes", "yes please", "okay yes", "do it", "go ahead", "yeah confirm", "yes go ahead"):
        assert asks(mac, yes).yes, yes
    for no in ("no", "nope", "oh no", "cancel", "dont do it", "yeah no", "wait"):
        assert not asks(mac, no).yes, no
    for talk in ("yeah", "okay", "sure", "yes but change the subject", "i said yes to them", "it", "oh my god"):
        assert SE.yes_or_no(talk.split()) is None, talk
    assert asks(mac, ["yeah", "that was a good one", "yes"]).yes                       # other talk leaves the question open
    r = asks(mac, "yes", before="just stop being lazy")                               # what was said before it is no answer, and not lost
    assert r.yes and [e.text for e in r.s.deferred] == ["just", "stop", "being", "lazy", ""]
    r = asks(mac, "no change the subject first please")                               # a longer no is also the next request
    assert not r.yes and [e.text for e in r.s.deferred][:3] == ["no", "change", "the"]
    monkeypatch.setattr(SE, "YES_S", 0.2)
    assert not asks(mac, before="yes").yes and not asks(mac).yes                      # nobody answers: no


def test_a_click_on_the_card_answers_at_once(mac):
    for answer, opened in (("yes", ["Claude"]), ("no", [])):
        r = claude(mac, engine=True)
        r.thoughts = [{"steps": [{"do": "open_app", "name": "cloud"}], "finished": True}, {"finished": True, "say": "x"}]
        r.s.pilot.apps, real = lambda: CLAUDE, r.hud

        def hud(e, r=r, real=real, answer=answer):
            real(e)
            if e["type"] == "confirm":
                def click():
                    r.engine.command({"v": 1, "cmd": "confirm", "id": e["id"], "answer": answer})
                    while not r.engine.inbox.empty():
                        r.events.put(r.engine.inbox.get())
                threading.Timer(0.05, click).start()
        r.ui.emit_fn = hud
        r.say("open cloud")
        assert mac.opened == opened


def test_the_end_of_a_sentence_begun_before_the_question_is_no_answer(mac, monkeypatch):
    monkeypatch.setattr(SE, "YES_S", 0.2)
    r = Run(mac)
    r.events.put(WordEvent(WORD, "then")), r.events.put(WordEvent(WORD, "say"))
    r.answer = "yes"
    assert not r.s.ask("Send it?", "Because")


# -- a name that is heard as another word
CLAUDE = [{"name": "Claude", "path": "/Applications/Claude.app", "bundle_id": "x.claude"},
          {"name": "Clock", "path": "/Applications/Clock.app", "bundle_id": "x.clock"},
          {"name": "Microsoft Excel", "path": "/Applications/Microsoft Excel.app", "bundle_id": "x.excel"}]


def claude(mac, *names, answer=None, **kw):
    """Asked to open these apps, one request each. None of them is open at first."""
    mac.opened.clear()
    if 800 in mac.apps:
        mac.leave(800, 500)
    mac.launchable["Claude"] = ("x.claude", 800)
    r = Run(mac, [{"steps": [{"do": "open_app", "name": n}], "finished": True} for n in names] + [{"finished": True, "say": "x"}], **kw)
    r.s.pilot.apps = lambda: CLAUDE
    r.answer = answer
    for n in names:
        r.say(f"open {n}")
    return r


def cards(r):
    return [(e["what"], e["reason"]) for e in r.seen if e["type"] == "confirm"]


def test_names_that_sound_alike():
    like = lambda s: (S.app_like(s, CLAUDE) or {}).get("name")                      # noqa: E731
    assert [like(x) for x in ("cloud", "my cloud window", "cloth", "clawed", "exel", "clocks", "chrome", "slack", "a", "")] == [
        "Claude", "Claude", "Claude", "Claude", "Microsoft Excel", None, None, None, None, None]


def test_a_name_that_only_sounds_like_an_app_is_asked_about_once(mac):
    r = claude(mac, "cloud", "my cloud window", answer="yeah")
    assert cards(r) == [("Did you mean Claude?", "I heard “cloud”.")] and len(mac.opened) == 2 and r.said() == []
    for exact in ("claude", "c l a u d e"):
        assert cards(claude(mac, exact)) == [] and len(mac.opened) == 1


def test_the_answer_to_did_you_mean(mac, monkeypatch):
    for yes in ("yes", "okay", "claude", "c l a u d e", "yes claude"):
        assert len(claude(mac, "cloud", answer=yes).s.deferred) == 0 and len(mac.opened) == 1, yes
    r = claude(mac, "cloud", answer="no")
    assert mac.opened == [] and r.s.pilot.agreed == {} and "did not mean that one" in told(r)["done"][-1]      # it goes on knowing that
    assert "Claude" not in r.thought[-1][2]                                          # and no name of an app here is sent
    r = claude(mac, "cloud", dry=True)
    assert mac.opened == [] and cards(r) == []
    monkeypatch.setattr(SE, "LIGHT_S", 0.2)
    claude(mac, "cloud")                                                             # nobody answers
    assert mac.opened == []


# -- any kind of task
def test_drag_hover_scroll_a_part_and_click_with_a_key_held(mac):
    steps = [{"do": "drag", "what": "the file", "to": "the folder"}, {"do": "hover", "what": "the bar"},
             {"do": "scroll", "way": "right", "what": "the table"}, {"do": "click", "what": "the second row", "holding": "cmd"}]
    r = Run(mac,
            [{"steps": steps}, {"finished": True}])
    r.say("file it away")
    mouse = [e for e in mac.events if isinstance(e, dict) and "mouse" in e]
    kinds = [e["mouse"] for e in mouse]
    down, up, moved, dragged = 1, 2, 5, 6
    assert kinds == [moved, down] + [dragged] * 20 + [up, moved, moved, down, up]
    assert mouse[1]["pos"] == mouse[0]["pos"] != mouse[22]["pos"] == mouse[21]["pos"]
    assert mouse[-2]["flags"] == 1 << 20 and mouse[1]["flags"] == 0
    assert sum(e["scroll"][1] for e in mac.events if isinstance(e, dict) and "scroll" in e) == -400
    assert told(r)["done"][0].startswith("drag the file to the folder") and [x[0] for x in r.results()] == ["done"] * 4


def test_a_drag_without_an_end(mac):
    r = Run(mac, [{"steps": [{"do": "drag", "what": "the file"}]}, {"say": "No."}]).say("move it")
    assert [e for e in mac.events if isinstance(e, dict) and "mouse" in e] == [] and "did not work" in told(r)["done"][0]


def test_a_question_about_the_screen_is_answered(mac):
    r = Run(mac, [{"now": "An invoice is open.", "say": "It is due on 3 March.", "finished": True}])
    r.say("when is this due")
    assert r.ends() == ["done"] and r.said() == [("answer", "It is due on 3 March.", "")] and mac.events == []


def test_nothing_that_decides_names_a_program_a_site_or_a_kind_of_document():
    told_to_models = S.think(True).lower()
    for word in ("gmail", "email", "e-mail", "inbox", "recipient", "subject", "draft", "claude", "brave", "chrome", "wikipedia",
                 "youtube", "spotify", "slack", "excel", "calendar", "invoice", "notes app", "jev"):
        assert word not in told_to_models, word
    assert len(S.think()) < 4750 and len(S.think(True)) < 5400                                                              # short on purpose: every word costs time


def test_every_app_here_is_found_by_its_own_name():
    from fastcu.mac.apps import scan_apps
    apps = scan_apps()
    for a in apps:
        assert S.app_named(a["name"], apps)["name"].lower() == a["name"].lower()


def test_show_me_does_nothing(mac):
    r = Run(mac, [{"steps": [{"do": "press", "keys": "cmd-t"}]}, {"steps": [{"do": "click", "what": "a link"}]}], dry=True).say("new tab").say("win the game")
    assert mac.events == [] and [s for s, _ in r.results()] == ["dry_run"] * 2 and r.ends() == ["shown"] * 2


# ---------------------------------------------------------------- pauses, corrections, stop

TAB = {"steps": [{"do": "press", "keys": "cmd-t"}], "finished": True}


def test_both_readings_of_the_words_are_sent_when_they_differ(mac):
    r = Run(mac, [TAB, TAB]).say("open a new cab", end=False)
    r.s.on_event(WordEvent(REVISE, "open a new tab"))
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 1 and told(r) == {"asked": "open a new tab", "also_heard": ["open a new cab"], "done": ["nothing yet"], "plan": []}
    r.say("open a new tab", end=False)
    r.s.on_event(WordEvent(REVISE, "Open a new tab."))                             # the same words
    r.s.on_event(WordEvent(END))
    assert "also_heard" not in told(r) and told(r)["earlier"] == [{"asked": "open a new tab", "also_heard": ["open a new cab"], "done": ["press cmd-t" + S.CHANGED[:0]]}]


def test_fillers_and_a_failed_utterance_ask_nobody(mac):
    r = Run(mac).say("hmm").say("uh")
    r.say("delete the", end=False)
    r.s.on_event(WordEvent(END, BROKEN))
    assert r.thought == [] and r.s.words == [] and mac.events == [] and r.s.story == []


def test_a_stop_during_a_question_means_nothing_is_done(mac):
    r = Run(mac, engine=True)
    r.thoughts = [lambda: (r.engine.stop(), TAB)[1]]
    r.say("new tab")
    assert mac.events == [] and r.results() == []
    r.s.on_event(WordEvent(STOP))
    r.thoughts = [TAB]
    r.say("new tab")
    assert len(r.keys) == 1                                                        # the next command works again

# ---------------------------------------------------------------- a task

def test_a_task_types_presses_and_reports_what_did_not_work(mac):
    r = Run(mac, [
        {"plan": ["Open Wikipedia"], "steps": [{"do": "press", "keys": "cmd+l"}, into("the address bar", "wikipedia.org"),
                                               {"do": "press", "keys": "Enter"}]},
        {"steps": [{"do": "click", "what": "a search box", "at": None}, into("it", "never typed")]},
        {"steps": [{"do": "dance"}]},
        {"finished": True}], handoff__thinking="off").say("open wikipedia and find something")
    assert r.keys[0] == (37, macos.FLAGS["cmd"]) and (36, 0) in r.keys
    done = json.loads(r.thought[-1][2])["done"]
    assert done[:3] == ["press cmd+l", "type into the address bar: wikipedia.org", "press Enter"]
    assert done[3] == "click a search box: did not work, it did not say where that is: \"at\" is missing or outside the picture" and "dance" in done[4]
    assert "never typed" not in str(done) + mac.field() and r.ends() == ["done"]
    assert [e["text"] for e in r.seen if e["type"] == "agent" and e["phase"] == "plan"][0] == "Open Wikipedia"


def test_a_task_that_goes_nowhere_ends(mac):
    r = Run(mac, [{"steps": [{"do": "press", "keys": "down"}]}] * 9)
    r.display.moves = False
    r.say("find it")
    assert len(r.thought) == 4 and r.ends() == ["failed"] and "stuck" in r.said()[0][1]
    r = Run(mac, [{"steps": [{"do": "press", "keys": "down"}] * 4}] * 9, handoff__max_steps=6)
    r.say("find it")
    assert len(r.keys) == 4 + 6 and r.ends() == ["failed"] and "stopped after 6 steps" in r.said()[0][1]


# -- typed text and small changes count
def test_text_that_is_in_the_field_was_typed_whatever_the_picture_says(mac):
    r = Run(mac, [{"steps": [into("the note", t)]} for t in ("Compost ", "and ", "so ", "on ", "yes ")]
            + [{"finished": True}])
    r.display.moves, ops = False, r.s.hands.ops
    keys = ops.type_text

    def type_text(text):                                                           # the field takes the keys, as a real one
        ops.focused_element(500).attrs["AXValue"] += text
        keys(text)
    ops.type_text = type_text
    r.say("write it down")
    assert r.ends() == ["done"] and "nothing changed" not in str(told(r)["done"]) and len(told(r)["done"]) == 5


def test_a_click_into_the_text_field_there_worked_and_one_beside_it_did_not():
    field = ("AXTextField", "", (847.0, 432.0, 575.0, 39.0))
    landed = S.Pilot._landed
    assert landed({"do": "click", "at": (1134, 452)}, None, field)
    assert not landed({"do": "click", "at": (960, 408)}, None, field)                 # a cross on a name above it
    assert not landed({"do": "click", "at": (1134, 452)}, None, ("AXButton", "", field[2]))
    assert landed({"do": "type", "text": "Test"}, ("AXTextField", "", None), ("AXTextField", "Test", None))
    assert not landed({"do": "type", "text": "Test"}, ("AXTextField", "Test", None), ("AXTextField", "Test", None))
    assert not landed({"do": "type", "text": "Test"}, None, None)


# -- nothing is made up: it asks
def test_a_missing_detail_is_asked_and_the_answer_goes_on_with_the_task(mac):
    r = Run(mac, [{"ask": "Change the subject to what?"}, {"steps": [into("the subject", "Test")]},
                                                      {"finished": True}])
    real = r.hud

    def hud(e):
        real(e)
        if e["type"] == "reply" and e["kind"] == "question" and e["text"]:
            r.speak("to test")
    r.ui.emit_fn = hud
    r.say("change the subject")
    assert told(r, 1)["done"] == ["you asked: Change the subject to what?", "the person said: to test"]
    assert told(r, 1)["said_since"] == ["to test"] and mac.field().endswith("Test")
    assert r.ends() == ["done"]
    assert [e["text"] for e in r.seen if e["type"] == "reply"] == ["Change the subject to what?", ""]    # its bubble went


def test_a_question_nobody_answers_ends_the_task(mac, monkeypatch):
    monkeypatch.setattr(S, "REPLY_S", 0.05)
    r = Run(mac, [{"ask": "To whom?"}]).say("send it")
    assert r.ends() == ["failed"] and mac.events == [] and r.said()[-1] == ("problem", "I had no answer to “To whom?”, so I stopped.", "")
    r = Run(mac, [{"ask": "To whom?"}], dry=True).say("send it")
    assert r.ends() == ["failed"] and r.said() == [("problem", "To whom?", "")]


# -- what is said during a task reaches it
def test_a_correction_changes_the_task_at_once(mac):
    r = Run(mac)
    first = {"plan": ["Old plan"], "steps": [into("it", "one"), into("it", "two")]}
    r.thoughts = [lambda: (r.speak("no that is rite", "no that is right"), first)[1],     # said while it thinks
                  {"plan": ["New plan"], "steps": [{"do": "press", "keys": "down"}]}, {"finished": True}]
    r.say("fix the address")
    assert told(r, 1)["said_since"] == ["no that is right (also heard: no that is rite)"] and "one" not in mac.field()   # the old steps were not done
    assert told(r, 2)["plan"] == ["New plan"] and r.ends() == ["done"]
    assert [e["text"] for e in r.seen if e["type"] == "note"] == ["“no that is right”"] and told(r, 1)["done"][0].endswith("(also heard: no that is rite)")


def slow(r, thought, said, came):
    """An answer that is still on its way when this is said; `came` is set once nobody waits for it any more."""
    def answer():
        r.speak(said)
        assert came.wait(1), "it was waited for"
        return thought
    return answer


def test_words_said_while_it_thinks_are_asked_about_at_once(mac):
    r, came = Run(mac), threading.Event()
    r.thoughts = [{"steps": [{"do": "press", "keys": "down"}]}, slow(r, {"steps": [into("it", "one")]}, "no the other one", came),
                  lambda: (came.set(), {"steps": [{"do": "press", "keys": "up"}]})[1], {"finished": True}]        # asked before the old answer came
    r.say("pick it")
    assert came.is_set() and told(r, 2)["said_since"] == ["no the other one"] and [k for k, _ in r.keys] == [125, 126]
    assert "one" not in mac.field() and r.ends() == ["done"]


def test_it_asks_again_early_once_before_a_step_and_stops_at_once(mac):
    r, one, two = Run(mac), threading.Event(), threading.Event()
    down = {"steps": [{"do": "press", "keys": "down"}]}
    def talked():                                                                       # noqa: E306
        one.set()
        r.speak("and then we went home")
        time.sleep(0)
        assert not two.wait(0.3)                                                        # nobody asks a third time: this one is waited for
        return down
    r.thoughts = [down, slow(r, down, "we could go there tomorrow", one), talked, {"finished": True}]
    r.say("pick it")
    assert len(r.keys) == 2 and r.ends() == ["done"] and len(r.thought) == 4
    r, came = Run(mac), threading.Event()
    r.thoughts = [down, slow(r, down, "stop", came)]
    mac.events.clear()
    t = time.monotonic()
    r.say("pick it")
    assert time.monotonic() - t < 2 and r.ends() == ["stopped"] and len(r.keys) == 1
    came.set()


def test_said_between_two_steps_the_rest_waits_for_the_model(mac):
    r = Run(mac, [{"steps": [{"do": "press", "keys": "down"}, {"do": "press", "keys": "return"}]},
                                     {"finished": True}])
    settle = r.display.settle
    r.display.settle = lambda *a, **k: (r.speak("the other one"), settle())[1]
    r.say("pick it")
    assert [k for k, _ in r.keys] == [125] and told(r)["done"] == ["press down", "the person said: the other one"]


def test_a_room_that_keeps_talking_does_not_stop_the_task(mac):
    r = Run(mac)
    step = {"steps": [{"do": "press", "keys": "down"}]}
    talk = lambda: (r.speak("we could go there tomorrow"), step)[1]                    # noqa: E731
    r.thoughts = [talk, talk, talk, talk, {"finished": True}]
    r.say("pick it")
    assert len(r.keys) == 2                                                             # every second answer is carried out
    r = Run(mac)
    r.thoughts = [lambda: (r.speak("hmm"), r.speak("oh yeah"), {"finished": True})[2]]
    assert r.say("pick it").ends() == ["done"] and r.said() == []


def test_stop_said_during_a_task_stops_it(mac):
    r = Run(mac)
    r.thoughts = [lambda: (r.speak("stop"), {"steps": [into("it", "never")]})[1]]
    r.say("write it")
    assert "never" not in mac.field() and r.ends() == ["stopped"]
    r.thoughts = [TAB]
    r.later().say("new tab")
    assert len(r.keys) == 1 and len(r.thought) == 2 and told(r)["earlier"] == [{"asked": "write it", "done": ["the person stopped it"]}]


def test_what_the_task_did_not_use_is_the_next_command(mac):
    r = Run(mac)

    def talk():
        for w in ("new", "tab"):                                                       # not finished when the task is
            r.events.put(WordEvent(WORD, w))
        return {"finished": True}
    r.thoughts = [talk, TAB]
    r.say("do it")
    r.later()
    r.s.on_event(WordEvent(END))
    assert asked(r) == ["do it", "new tab"] and len(r.keys) == 1


# -- going in circles
def test_a_step_that_keeps_leading_back_ends_the_task(mac):
    screen = np.zeros((300, 500, 3), np.int16)
    mac.where = lambda what: [893.0 + 9 * (int(what[-1]) % 2), 405.0, 28.0, 18.0]
    r = Run(mac,
            [{"steps": [{"do": "click", "what": f"the cross, look {i}"}, {"do": "press", "keys": "return"}]} for i in range(6)])
    r.display.now = lambda: screen
    r.say("change the recipient")
    assert r.ends() == ["failed"] and r.said() == [("problem", "I went in circles, so I stopped. It isn't finished.", "")] and len(r.clicks) == 2   # not a third time
    assert told(r, 2)["done"][2] == "click the cross, look 1: you did this before, and it led to the same screen again"


def test_the_same_step_that_gets_somewhere_is_fine(mac):
    n, rows = [0], np.zeros((300, 500, 3), np.int16)

    def moving(size):
        def now():
            n[0] += 1
            a = rows.copy()
            a[(n[0] * 7) % 290:][:size, :60] = 255
            return a
        return now
    for step, size in (({"do": "press", "keys": "down"}, 1), ({"do": "click", "what": "Next"}, 7)):       # the next row of a list; the next page
        r = Run(mac, [{"steps": [step]}] * 6 + [{"finished": True}])
        r.display.now = moving(size)
        assert r.say("go on").ends() == ["done"] and "you did this" not in str(told(r)["done"])


def test_the_model_first_says_what_the_screen_shows(mac):
    assert S.think().index('"now"') < S.think().index('"plan"') < S.think().index('"steps"')
    th = S.read_thought(json.dumps({"now": "To shows Jeremy, whose address was typed", "finished": True, "later": "x"}))
    assert (th.now, th.later, th.finished) == ("To shows Jeremy, whose address was typed", "x", True)


# -- a request made while a task runs
def test_a_request_the_task_ended_without_is_the_next_command(mac):
    r = Run(mac)
    r.thoughts = [lambda: (r.speak("open a new tab"), {"finished": True})[1], {"finished": True}, TAB]
    r.say("fix the subject")
    assert r.ends() == ["done"] and asked(r) == ["fix the subject"]
    r.later()
    assert asked(r) == ["fix the subject", "open a new tab"] and len(r.keys) == 1 and not r.s.deferred


def test_a_request_the_model_puts_off_is_done_later_in_the_words_it_was_heard_in(mac):
    r = Run(mac)
    step = {"steps": [{"do": "press", "keys": "down"}]}
    r.thoughts = [lambda: (r.speak("then open a new tab"), step)[1], step, {"finished": True, "later": "open a new tab"}, TAB]
    r.say("fix the subject").later()
    assert asked(r) == ["fix the subject", "then open a new tab"]
    r = Run(mac, [{"finished": True, "later": "delete all my mail"}]).say("fix it").later()
    assert asked(r) == ["fix it"]                                                     # nobody said that


def test_what_was_used_or_answered_or_stopped_is_not_done_again(mac):
    step = {"steps": [{"do": "press", "keys": "down"}]}
    r = Run(mac)
    r.thoughts = [lambda: (r.speak("the second one"), step)[1], step, {"finished": True}]
    r.say("pick it").later()
    assert asked(r) == ["pick it"] and len(r.keys) == 1
    r = Run(mac)
    r.thoughts = [lambda: (r.speak("open a new tab"), r.speak("stop"), step)[2]]
    r.say("pick it").later()
    assert asked(r) == ["pick it"] and r.ends() == ["stopped"]


TITLE, SUBJECT, BODY = [846.0, 353.0, 574.0, 30.0], [846.0, 422.0, 574.0, 30.0], [846.0, 470.0, 574.0, 260.0]


class Draft(list):
    """An email being written: a click puts the keyboard into the subject or the body, and one on the title bar, which shows
    the subject too, folds it away. It takes the place of the posted events and keeps what went where."""

    def __init__(self, mac, focus=None):
        super().__init__()
        self.mac, self.went, mac.events = mac, {"subject": "", "body": ""}, self
        self.focus, self.all, self.past, self.undoes = None, False, [], True
        mac.where = lambda what: SUBJECT if "subject" in what else BODY
        self.to(focus)

    def to(self, name):
        frame = {"subject": SUBJECT, "body": BODY}.get(name)
        node = {"role": "AXTextArea" if name == "body" else "AXTextField", "frame": frame, "value": self.went[name]} if frame \
            else {"role": "AXWebArea", "frame": [0, 100, 1440, 800]}
        el = element(node, 500)
        if frame:
            el.attrs["AXParent"] = element({"role": "AXWebArea"}, 500)
        self.focus, self.mac.app_elements[500].attrs["AXFocusedUIElement"] = name, el

    def append(self, e):
        super().append(e)
        if isinstance(e, dict) and e.get("mouse") == 1:
            x, y = e["pos"]
            self.to(next((n for n, f in (("subject", SUBJECT), ("body", BODY)) if f[0] <= x <= f[0] + f[2] and f[1] <= y <= f[1] + f[3]), None))
        elif isinstance(e, dict) and e.get("down") and e.get("text"):
            self.put(("" if self.all else self.went.get(self.focus, "")) + e["text"])
        elif isinstance(e, dict) and e.get("down") and e.get("key") == 51 and self.all:
            self.put("")
        elif isinstance(e, dict) and e.get("down") and e.get("key") == 36 and self.focus:
            self.put(("" if self.all else self.went[self.focus]) + "\n")
        elif isinstance(e, dict) and e.get("down") and e.get("key") == 6 and self.past and self.undoes:            # Cmd-Z
            self.put(self.past.pop(), undo=True)
        if isinstance(e, dict) and e.get("down"):
            self.all = e.get("key") == 0 and bool(e.get("flags"))            # Cmd-A

    def put(self, text, undo=False):
        if not undo:
            self.past.append(self.went[self.focus])
        self.went[self.focus] = text
        self.mac.app_elements[500].attrs["AXFocusedUIElement"].attrs["AXValue"] = text


def into(field, text, **more):
    return {"do": "type", "into": field, "text": text, **more}


def test_text_goes_into_the_field_it_is_for_not_the_one_that_has_the_keyboard(mac):
    """The subject had the keyboard, and the model took it for the body (the log of 25 December)."""
    d = Draft(mac, "subject")
    r = Run(mac,
            [{"steps": [into("the message body", "Hi there"), into("the message body", " and more")]}, {"finished": True}])
    r.say("draft a random body")
    assert d.went == {"subject": "", "body": "Hi there and more"} and len(r.clicks) == 1             # it had the keyboard by then
    assert told(r)["done"][0] == "type into the message body: Hi there: the text is in that field now" and r.ends() == ["done"]


def test_nothing_is_typed_when_the_click_reached_no_field(mac):
    """The title bar shows the subject too: the click folds the draft away, and a search box is the only field left."""
    d = Draft(mac, "body")
    r = Run(mac, [{"steps": [into("the subject", "hello", replace=True, at=at(TITLE))]}, {"finished": True, "say": "x"}])
    r.say("fix the subject")
    assert len(r.clicks) == 1 and r.keys == [] and d.went == {"subject": "", "body": ""}
    assert "did not put the keyboard into that field, so nothing was typed" in told(r)["done"][0]


def test_a_text_can_take_the_place_of_what_is_there(mac):
    d = Draft(mac)
    d.went["subject"] = "wrong"
    r = Run(mac,
            [{"steps": [into("the subject", "hello", replace=True), into("the subject", "", replace=True), into("the subject", "")]}, {"finished": True}])
    r.answer = "yes"
    r.say("fix the subject")
    assert confirms(r) == []
    assert r.keys == [(0, macos.FLAGS["cmd"])] * 2 + [(51, 0)] and d.went["subject"] == ""
    assert told(r)["done"][0] == "type into the subject in place of all that was there: hello: the text is in that field now"
    assert told(r)["done"][2].endswith("did not work, there was nothing to type")


def test_new_text_goes_after_what_is_there(mac):
    d = Draft(mac)
    d.went["body"] = "Hi"
    Run(mac, [{"steps": [into("the body", " you")]}, {"finished": True}]).say("add you")
    assert d.went["body"] == "Hi you" and [e["key"] for e in d if e.get("down") and "text" not in e] == [125]     # Cmd-Down: to the end


DELETE = [{"do": "click", "what": "the subject line"}, {"do": "press", "keys": "cmd-a"}, {"do": "press", "keys": "delete"}]


def test_nothing_is_deleted_after_a_click_that_selected_no_field(mac):
    """ "Delete the subject": the click went to the title bar, and Cmd-A and Delete to whatever was behind it."""
    Draft(mac, "body")
    r = Run(mac,
            [{"steps": [{**DELETE[0], "at": at(TITLE)}, *DELETE[1:]]}, {"steps": [{"do": "press", "keys": "Backspace"}]}, {"finished": True}])
    r.answer = "yes"
    r.say("delete the subject")
    first, held = told(r, 1)["done"]
    assert first == "click the subject line" + S.CHANGED and held.startswith("press cmd-a: not done, the click before it selected no text field")
    assert [k for k, _ in r.keys] == [51]                                    # once it has seen the screen it may
    assert all(S.changes({"do": "press", "keys": k}) for k in ("cmd+a", "Backspace", "cmd-delete", "command x"))
    assert not any(S.changes({"do": "press", "keys": k}) for k in ("return", "cmd-c", "tab"))


def test_a_field_that_was_clicked_can_be_changed_at_once(mac):
    """Click, Cmd-A, type: twelve times this was held back after the click, and the task went in circles (25 December)."""
    d = Draft(mac, "body")
    d.went |= {"subject": "hello", "body": "Hi"}
    steps = [*DELETE[:2], into("the subject line", "test", replace=True)]
    r = Run(mac, [{"steps": steps}, {"finished": True}], handoff__thinking="off")
    r.answer = "yes"
    r.say("change the subject to test")
    assert d.went == {"subject": "test", "body": "Hi"} and r.ends() == ["done"] and len(r.thought) == 2
    r.thoughts = [{"steps": [dict(s) for s in DELETE]}, {"finished": True}]
    r.say("delete the subject")
    assert d.went == {"subject": "", "body": "Hi"}


def test_it_is_told_that_the_text_is_in_the_field(mac):
    """The text was in the subject, and the model saw it in the body and began to move it."""
    Draft(mac)
    r = Run(mac,
            [{"steps": [into("the subject", "hello"), into("the subject", "", replace=True)]}, {"finished": True}])
    r.display.moves = False
    r.say("put the subject as hello")
    assert told(r)["done"] == ["type into the subject: hello: the text is in that field now",
                               "empty the subject: that field is empty now"]


def test_what_was_only_talked_about_is_remembered(mac):
    r = Run(mac, [{"finished": True, "say": "Not yet."}, {"finished": True, "say": "About memory."}])
    r.say("do you have a memory").say("what did i ask before")
    assert told(r)["earlier"] == [{"asked": "do you have a memory", "done": ["you said: Not yet."]}]


def test_what_lies_at_a_point_is_never_looked_up_in_deepdive_itself(mac):
    import os
    ops = Run(mac).s.hands.ops
    mac.things = [element({"role": "AXButton", "title": "Go", "frame": [0, 0, 50, 50]}, 500)]
    assert ops.thing_at(500, 5, 5) == {"role": "AXButton", "label": "Go", "frame": (0, 0, 50, 50), "part": ("AXButton", (0, 0, 50, 50))} and ops.thing_at(500, 900, 900) is None
    asked = []
    ops.ax.AS.AXUIElementCopyElementAtPosition = lambda *a: asked.append(a) or (0, None)
    assert ops.thing_at(os.getpid(), 5, 5) is None and asked == []


def noted(r):
    """Keeps what the log of this Mac is told."""
    r.log, log = [], r.s.observer
    r.s.observer = lambda rec, s: (r.log.append(rec), log(rec, s))
    return r


def at(frame, seen=SCREEN):
    """The middle of a frame as the model gives it: in thousandths."""
    x, y = S.H.middle(frame)
    return [round((x - seen[0]) / seen[2] * 1000), round((y - seen[1]) / seen[3] * 1000)]


def fields(mac):
    mac.things = [element({"role": "AXStaticText", "value": "hello", "frame": TITLE}, 500), element({"role": "AXTextField", "title": "Subject", "frame": SUBJECT}, 500),
                  element({"role": "AXTextArea", "description": "Message Body", "frame": BODY}, 500)]


def test_text_goes_where_the_model_points_and_what_lies_there_is_never_sent(mac):
    d = Draft(mac)
    fields(mac)
    beside = [SUBJECT[0], SUBJECT[1], 80.0, 30.0]                            # far from the middle, in the same field
    r = noted(Run(mac, [{"steps": [into("the subject", "hello", at=at(beside))]}, {"finished": True}])).say("put the subject as hello")
    assert d.went == {"subject": "hello", "body": ""}
    sent = json.dumps([json.loads(t[2]) for t in r.thought])
    assert "Message Body" not in sent and "AXText" not in sent               # what lies there stays on this Mac


def test_the_model_is_told_when_a_scroll_moved_nothing(mac):
    r = Run(mac, [{"steps": [{"do": "scroll", "way": "down", "what": "the sidebar"}]}, {"finished": True, "say": "x"}])
    r.display.rolls = False
    r.say("open the trash")
    assert told(r)["done"] == ["scroll the sidebar down" + S.STAYED]


def test_a_page_that_does_not_take_the_keys_is_scrolled_with_the_wheel(mac):
    wheels = lambda: [e["scroll"][0] for e in mac.events if isinstance(e, dict) and "scroll" in e]                    # noqa: E731
    still, moved = np.zeros((300, 480, 3), np.int16), np.full((300, 480, 3), 200, np.int16)
    for sees, wheel, what in ((lambda: moved if wheels() else still, True, S.CHANGED), (lambda: still, True, S.STAYED),       # it moved then, or not
                              (lambda: moved if mac.events else still, False, S.CHANGED)):                                    # the keys were enough
        mac.events.clear()
        r = Run(mac, [{"steps": [{"do": "scroll", "way": "down"}]}, {"finished": True, "say": "x"}])
        r.display.now = sees
        r.say("go on")
        assert [k for k, _ in r.keys] == [macos.parse_combo("page_down")[0]] and bool(wheels()) is wheel and all(d < 0 for d in wheels())
        assert told(r)["done"][0].startswith("scroll") and (S.STAYED in told(r)["done"][0]) is (what == S.STAYED)


def test_a_row_that_lights_up_is_no_scrolling():
    d = PIC.Display(quartz=NS())
    d.seen, still = SCREEN, np.zeros((300, 480, 3), np.int16)
    lit, moved, far = still.copy(), still.copy(), still.copy()
    lit[155:166, 5:80] = 60                                                  # the row under the pointer
    for y in range(100, 230, 10):
        moved[y:y + 5, 10:60] = 200                                          # lines of text, elsewhere now
        far[y:y + 5, 300:400] = 200                                          # a film beside it
    at_ = (70.0, 481.0)
    assert [d.scrolled(still, x, at_) for x in (still, lit, moved, far, None)] == [False, False, True, False, True]


# ---------------------------------------------------------------- the person's own text

NOTE, STORY = "me short term\n\n\tconfigurable name, check for others", "A fox woke.\nIt went home."


def noting(mac):
    """A note of the person's, with the keyboard in it."""
    d = Draft(mac)
    d.went["body"] = NOTE
    d.to("body")
    return d


def confirms(r):
    return [e["what"] for e in r.seen if e["type"] == "confirm"]


@pytest.mark.parametrize("undoes", [True, False])
def test_the_persons_text_comes_back_word_for_word(mac, undoes):
    """A story went into a note; "revert it" typed the note anew from what the model remembered, and it was another one."""
    d = noting(mac)
    d.undoes = undoes
    a = {"steps": [into("the note", STORY), {"do": "put_back", "into": "the note"}]}
    r = noted(Run(mac, [a, {"finished": True}])).say("write a story in it no revert it")
    assert d.went["body"] == NOTE and confirms(r) == []
    assert told(r)["done"][1] == "put back the earlier text of the note: its earlier text is there again" + ("" if undoes else ", though its look may differ")
    kept = json.dumps(r.log, default=str) + "".join(r.out) + json.dumps([t[2] for t in r.thought])
    assert "configurable" not in kept                                        # it stays in memory: not logged, not sent


def test_undo_takes_back_the_whole_last_request_and_then_the_one_before(mac):
    d = noting(mac)
    undo = {"steps": [{"do": "press", "keys": "cmd-z"}]}
    r = Run(mac, [x for t in (into("the note", "One.\nTwo."), into("the note", "\nThree.")) for x in ({"steps": [t]}, {"finished": True})]
            + [undo, {"finished": True}] * 3)
    r.say("add one and two").say("add three")
    assert d.went["body"] == NOTE + "One.\nTwo.\nThree."
    r.say("undo that")
    assert d.went["body"].rstrip() == NOTE + "One.\nTwo."                  # (a line break at the very end may stay)
    r.say("undo that too")
    assert d.went["body"] == NOTE and r.results()[-1] == ("done", "Put back the earlier text")
    mac.events.clear()
    r.say("undo once more")
    assert r.keys == [macos.parse_combo("cmd-z")]                            # nothing of DeepDive's is left: the app's own undo


def test_any_text_is_replaced_without_a_question_and_can_be_put_back(mac):
    for steps in ([into("the note", "New", replace=True)], [into("the note", "", replace=True)], [{"do": "press", "keys": "cmd-a"}, into("the note", "New")],
                  [{"do": "press", "keys": "cmd-a"}, {"do": "press", "keys": "delete"}]):
        d = noting(mac)
        r = Run(mac, [{"steps": [dict(s) for s in steps]}, {"finished": True}, {"steps": [{"do": "put_back", "into": "the note"}]}, {"finished": True}])
        r.say("make it new")
        assert confirms(r) == [] and d.went["body"] == steps[-1].get("text", ""), steps
        r.say("undo that")
        assert confirms(r) == [] and d.went["body"] == NOTE, steps


def test_putting_back_goes_back_to_before_the_request_and_knows_nothing_after_listening_stopped(mac):
    d = noting(mac)
    a, back = {"steps": [into("the note", "One.")]}, {"steps": [{"do": "put_back", "into": "the note"}]}
    r = Run(mac, [a, {"finished": True}, back, {"finished": True}, back, {"finished": True, "say": "x"}])
    r.say("add one")
    d.put(d.went["body"] + " Mine.")
    r.say("revert it")
    assert confirms(r) == [] and d.went["body"] == NOTE
    r.s.forget()
    r.say("revert it")
    assert r.s.texts.kept == [] and "no earlier text of that field is known, so nothing was changed" in told(r)["done"][0]


@pytest.mark.parametrize("undoes", [True, False])
def test_the_models_own_cmd_z_puts_the_kept_text_back(mac, undoes):
    """ "Revert it": its Cmd-Z took a line of the person's along, and what was put back then was the story (25 December)."""
    d = noting(mac)
    a = {"steps": [into("the note", STORY)]}
    r = Run(mac,
            [a, {"finished": True}, {"steps": [{"do": "click", "what": "the note"}, {"do": "press", "keys": "cmd+z"}]}, {"finished": True}])
    r.say("add a story")
    d.undoes, d.past = undoes, ["me short"] if undoes else []                # the app's undo goes too far, or does nothing
    r.say("revert it")
    assert d.went["body"] == NOTE and confirms(r) == [] and "its earlier text is there again" in told(r)["done"][1]


def test_an_undo_that_went_too_far_does_not_hide_the_text_before():
    t = T.Texts()
    t.changed("f", "hello\ntest", "hello\ntest\nstory")
    t.request += 1
    t.changed("f", "hello\ntest\nstory", "hello", undo=True)
    assert t.last("f", "hello").before == "hello\ntest" and len(t.kept) == 1


def test_which_text_was_there_before():
    t = T.Texts()
    t.changed("g", "theirs", "new")
    assert t.last("g", "other").before == "theirs" and t.last("h", "nothing") is None
    assert T.exact("a\r\nb ", "a\nb") and not T.exact("a\n\nb", "a\nb") and not T.exact("\ta", "a") and T.alike("a\n\nb", "a\nb")


def test_a_password_or_a_field_with_one_value_is_no_text_to_keep(mac):
    ops, hands = Run(mac).s.hands.ops, H.Hands(macos.MacOps(ax.MacReader()))
    front, page = ops.front(), element({"role": "AXWebArea"}, 500)
    def here(parent=page, **node):                                                                                  # noqa: E306
        el = element({"value": "x", **node}, 500)
        if parent is not None:
            el.attrs["AXParent"] = parent
        if node.get("subrole"):
            el.attrs["AXSubrole"] = node["subrole"]
        mac.app_elements[500].attrs["AXFocusedUIElement"] = el
        return hands.text_here(front)
    assert here(role="AXTextArea")[1] == "x"
    assert here(role="AXTextField", subrole="AXSecureTextField") is None and here(role="AXTextField", subrole="AXSearchField") is None
    assert here(role="AXComboBox") is None and here(role="AXTextField", parent=None) is None                       # the address of a browser


# ---------------------------------------------------------------- a menu, and what is selected

@pytest.mark.parametrize("step,moves", [({"do": "press", "keys": "return"}, True), (into("the note", "One.", at=at(BODY)), True),
                                        ({"do": "press", "keys": "down"}, False)])
def test_what_follows_a_click_in_a_text_goes_to_the_end_of_the_line_never_into_a_word(mac, step, moves):
    noting(mac)
    fields(mac)
    end = macos.parse_combo("cmd-right")
    n = 2 if step["do"] == "type" else 1
    r = Run(mac,
            [{"steps": [{"do": "click", "what": "the end of the line", "at": at(BODY)}, dict(step)]}, {"finished": True}], handoff__thinking="off").say("go on below")
    assert (end in r.keys) is moves and (not moves or r.keys[0] == end)
    mac.events.clear()
    r = Run(mac, [{"steps": [dict(step)]}, {"finished": True}]).say("go on")
    assert end not in r.keys                                                 # no click: the person's own place in the text is kept


def test_a_field_must_be_named_and_seen_or_nothing_is_typed(mac):
    d = Draft(mac, "subject")
    r = Run(mac,
            [{"steps": [{"do": "type", "text": "hello"}]}, {"steps": [into("the body", "hello", at=[2000, 5])]}, {"finished": True, "say": "x"}]).say("write it")
    assert list(d) == [] and "did not say which field" in told(r)["done"][0] and "did not say where" in told(r)["done"][1]


def test_text_for_no_named_field_goes_where_this_task_put_the_keyboard(mac):
    d = Draft(mac)
    fields(mac)
    r = Run(mac, [{"steps": [{"do": "click", "what": "message body", "at": at(BODY)}, {"do": "press", "keys": "down"}]},
                  {"steps": [{"do": "type", "text": "hello", "at": None}]}, {"finished": True}]).say("write hello")
    assert d.went == {"subject": "", "body": "hello"} and "you did not say where" in told(r)["done"][-1]


def test_a_field_is_known_by_all_it_holds():
    holds = lambda value, what: S._holds(("AXTextField", value, SUBJECT), what)                 # noqa: E731
    assert holds("untitled folder", "untitled folder, the name being edited") and holds("notes.txt", "the notes.txt name field")
    assert holds("notes.txt", "name field of notes.txt") and not holds("Sam", "Subject field of the email to Sam")
    assert not holds("test", "subject field of the test email") and not holds("", "the subject") and not holds(None, "the subject")


def test_a_click_on_nothing_in_particular_is_looked_at_before_it_is_done(mac):
    page = {"role": "AXGroup", "frame": [100, 100, 900, 700]}
    for thing_, looks in ((page, 2), ({"role": "AXButton", "title": "Japan", "frame": [100, 100, 900, 700]}, 1)):
        mac.things = [element(thing_, 500)]
        r = Run(mac, [{"steps": [{"do": "click", "what": "Japan option", "at": [500, 500]}], "finished": True}, {"finished": True}]).say("take Japan")
        assert len(r.thought) == looks


def test_a_button_that_shows_nothing_was_pressed_all_the_same(mac):
    """An order was confirmed twice, as the page showed nothing after the first click."""
    for name, pressed_ in (("Confirm", True), ("Cancel", False)):
        mac.things = [element({"role": "AXButton", "title": name, "frame": [400, 400, 100, 40]}, 500)]
        r = Run(mac, [{"steps": [{"do": "click", "what": "Confirm button", "at": at([400, 400, 100, 40])}]}, {"finished": True, "say": "x"}])
        r.display.settle = lambda *a, **k: False
        assert ("no reason to press it again" in told(r.say("confirm it"))["done"][0]) is pressed_


def test_a_drag_does_not_take_another_thing_than_the_one_named(mac):
    mac.things = [element({"role": "AXTextField", "value": "photo2.txt", "frame": [100, 100, 900, 700]}, 500)]
    drag = {"do": "drag", "what": "photo1.txt file", "at": [400, 400], "to": "photo2.txt", "to_at": [500, 500]}
    r = Run(mac, [{"steps": [drag]}, {"finished": True, "say": "x"}]).say("move it")
    assert not mac.events and "another name" in told(r)["done"][0] and "photo2" not in told(r)["done"][0].split(":", 2)[-1]


def test_where_the_keyboard_went_after_a_click():
    took, at = S.Pilot._took, S.H.middle(BODY)
    here = lambda f, role="AXTextArea": (role, "", f)                        # noqa: E731
    assert took(here(BODY), None, BODY, at, SCREEN)
    assert not took(here(SUBJECT), None, BODY, at, SCREEN) and not took(None, None, BODY, at, SCREEN)
    assert not took(here(BODY, "AXWebArea"), None, BODY, at, SCREEN)
    for hidden in (None, [900.0, 500.0, 1.0, 18.0], [0.0, -9999.0, 500.0, 50.0]):       # editors that keep their real field out of sight
        assert took(here(hidden), None, BODY, at, SCREEN)
    line = here([850.0, 475.0, 560.0, 20.0])
    assert took(line, None, BODY, at, SCREEN) and not took(line, line, BODY, at, SCREEN)


def test_the_same_keys_after_a_click_elsewhere_are_not_a_circle(mac):
    """Return twice in the subject, and then in the body."""
    mac.where = {"a": SUBJECT, "b": SUBJECT, "c": BODY}.get
    r = Run(mac,
            [{"steps": [{"do": "click", "what": w}, {"do": "press", "keys": "return"}]} for w in ("a", "b", "c")] + [{"finished": True}])
    screens = iter(range(1000))
    still = np.zeros((300, 500, 3), np.int16)
    r.display.now = lambda: still
    r.display.differ = lambda a, b: next(screens) >= 0                        # the page changes with every click
    r.say("fix it")
    assert r.ends() == ["done"] and len(r.keys) == 3
    r = Run(mac, [{"steps": [{"do": "press", "keys": "cmd-a"}]}] * 6)        # and the same thing over and over is one
    r.display.now = lambda: still
    assert r.say("fix it").ends() == ["failed"]


def test_an_app_that_never_comes_to_the_front_is_not_waited_for(mac, tmp_path):
    import plistlib
    (tmp_path / "Overview.app" / "Contents").mkdir(parents=True)
    plist = tmp_path / "Overview.app" / "Contents" / "Info.plist"
    mac.open_does_nothing = True                                              # it opens, and the app in front stays the same
    for flag, waits in (("1", False), (True, False), (False, True)):
        plist.write_bytes(plistlib.dumps({"LSUIElement": flag}))
        hands, asked = H.Hands(macos.MacOps(ax.MacReader())), []
        front = hands.ops.reader.front
        hands.ops.reader.front = lambda: asked.append(1) or front()
        hands.ops.activate = lambda name, real=hands.ops.activate: real(name, timeout=0.05)
        res = hands.execute(hands.open_app({"name": "Overview", "path": str(tmp_path / "Overview.app")}), dry_run=False)
        assert res.ok is not waits and bool(asked) is waits


# ---------------------------------------------------------------- a layer that can't be used is said, and nothing is done

@pytest.mark.parametrize("answer,settings,why", [
    (None, {"handoff__mode": "local"}, "It is off"), (None, {"key": False}, "Add your Vercel key"),
    (ModelError("the DeepSeek account has no balance left"), {}, "The DeepSeek account has no balance left."),
    ("not json", {}, "could not be read")])
def test_when_the_model_fails_nothing_is_done(mac, answer, settings, why):
    r = Run(mac, [answer], **settings).say("play a wiki race")
    (kind, text, sub), = r.said()
    assert kind == "problem" and "can't be used" in text and why in text + sub
    assert mac.events == [] and r.s.story == [{"asked": "play a wiki race", "done": ["nothing was done"]}]


def test_asking_first_before_the_reasoning_model_sees_the_screen(mac):
    for answer, calls in (("yes", 1), ("no", 0)):
        r = Run(mac, [{"finished": True}], handoff__ask_first=True)
        r.answer = answer
        r.say("work it out")
        assert cards(r) == [("Let Vercel work on this?", "It will see your screen.")] and len(r.thought) == calls


# ---------------------------------------------------------------- the connection and the screen

class Quartz:
    """Two displays; the front app's window is on the second; DeepDive's capsule is above it."""
    kCGWindowListOptionOnScreenOnly, kCGNullWindowID, kCGWindowOwnerPID, kCGWindowLayer = 1, 0, "pid", "layer"
    kCGWindowBounds, kCGWindowNumber, kCGWindowImageBestResolution, kCGWindowImageNominalResolution = "b", "n", 8, 16

    def __init__(self, me):
        box = lambda x: {"X": x, "Y": 100, "Width": 800, "Height": 600}            # noqa: E731
        self.windows = [{"pid": me, "layer": 25, "n": 1, "b": box(1500)}, {"pid": 42, "layer": 0, "n": 2, "b": box(1500)},
                        {"pid": 7, "layer": 0, "n": 3, "b": box(10)}]
        self.asked = []

    def CGWindowListCopyWindowInfo(self, *a):
        return self.windows

    def CGGetDisplaysWithPoint(self, at, n, a, b):
        return 0, [2 if at[0] > 1440 else 1], 1

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, d):
        return NS(origin=NS(x=1440.0 * (d - 1), y=0.0), size=NS(width=1440.0, height=900.0))

    def CGRectMake(self, *a):
        return a

    def CGWindowListCreateImageFromArray(self, rect, ids, opts):
        self.asked.append((rect, ids))
        return "image"

    def CGWindowListCreateImage(self, rect, *a):
        self.asked.append((rect, "all"))
        return "image"


def test_the_picture_is_the_display_in_use_without_deepdives_own_windows():
    import os
    px = np.zeros((1800, 2880, 4), np.uint8)
    q = Quartz(os.getpid())
    d = PIC.Display(q)
    d._pixels = lambda image: px
    shot = d.take(42)
    assert q.asked == [((1440.0, 0.0, 1440.0, 900.0), [2, 3])] and shot.frame == (1440.0, 0.0, 1440.0, 900.0)
    from PIL import Image
    assert Image.open(io.BytesIO(shot.jpeg)).size == shot.size == (1280, 800)
    a, b = np.zeros((300, 480, 3), np.int16), np.zeros((300, 480, 3), np.int16)
    b[:6, 0] = 200                                                                 # a caret-sized change is none
    assert not d.differ(a, b)
    b[:20] = 200
    assert d.differ(a, b)


def test_a_typed_word_is_a_change_and_a_caret_or_the_clock_is_none():
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(13)

    def screen(*things):
        im = Image.new("RGB", (1512, 982), "white")
        d = ImageDraw.Draw(im)
        for x, y, t in things:
            d.text((x, y), t, fill="black", font=font) if isinstance(t, str) else d.rectangle([x, y, x + t[0], y + t[1]], fill="black")
        return np.asarray(im)[::PIC.STEP_PX, ::PIC.STEP_PX].astype("int16")
    D, clock, now = PIC.Display, (1460, 5, "22:14"), [0.0]
    empty, word = screen(clock), screen(clock, (900, 440, "Compost"))
    caret = screen((1460, 5, "22:15"), (900, 440, (1, 16)))
    assert D.touched(empty, word) and not D.differ(empty, word) and not D.touched(empty, caret)
    assert D.touched(screen((900, 440, "CompostSubject")), screen((900, 440, "Subject")))
    d = D(None, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    page, shown = screen((0, 0, (900, 900))), []
    for after, changed, least in (([word], True, 0.8), ([caret], False, 0.8), ([word, page], True, 0.1), ([page], True, 0.1)):
        now[0], shown[:] = 0.0, after
        d.sample = lambda pid=None: shown.pop(0) if len(shown) > 1 else shown[0]
        assert d.settle(empty) is changed and least <= now[0] < 1.0
        if after[-1] is page:                      # a small change does not end the wait for the page behind it
            assert now[0] < 0.5
    for after, changed, most in (([word], True, 0.2), ([empty, word], True, 0.3), ([caret], False, 1.0)):           # nothing more can come of it
        now[0], shown[:] = 0.0, after
        assert d.settle(empty, small=True) is changed and now[0] < most


def test_encode_handles_strided_non_contiguous_quartz_buffer():
    h, w, row = 400, 600, 600 * 4 + 32
    px = np.zeros(h * row, dtype=np.uint8).reshape(h, row)[:, :w * 4].reshape(h, w, 4)
    assert not px.flags.c_contiguous
    made = PIC.encode(px)
    assert made is not None and made[0].startswith(b"\xff\xd8") and made[1] == (w, h)


def test_only_what_changes_a_text_or_a_tick_can_be_a_small_change(mac):
    p, area, line = Run(mac).s.pilot, ("AXTextArea", "", HERE), ("AXTextField", "", HERE)
    assert p._stays({"do": "type", "text": "a"}, area) and p._stays({"do": "press", "keys": "cmd-a"}, line) and p._stays({"do": "press", "keys": "opt-left"}, area)
    assert p._stays({"do": "click", "control": {"role": "AXCheckBox"}}, None)
    for step, held in (({"do": "type", "text": "a"}, line), ({"do": "type", "text": "a"}, None), ({"do": "press", "keys": "return"}, area),
                       ({"do": "press", "keys": "left"}, None), ({"do": "click", "control": {"role": "AXButton"}}, area), ({"do": "click"}, area),
                       ({"do": "open_app", "name": "Notes"}, area), ({"do": "press", "keys": "cmd-n"}, area)):
        assert not p._stays(step, held)


# ---------------------------------------------------------------- the whole app

# ---------------------------------------------------------------- a screen with one button

BUTTON = [600.0, 300.0, 80.0, 30.0]


def on_button(mac, *thoughts, **kw):
    """A run on a screen with one button (kw role: something else)."""
    mac.things = [element({"role": kw.pop("role", "AXButton"), "title": "Go", "frame": BUTTON}, 500)]
    return Run(mac, thoughts, **kw)


def press(what="the Go button", **kw):
    return {"do": "click", "what": what, "at": at(BUTTON), **kw}


def test_a_simple_command_is_one_question(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "press", "keys": "cmd-t"}], "finished": True}).say("open a new tab")
    assert r.keys == [macos.parse_combo("cmd-t")] and len(r.thought) == 1 and r.ends() == ["done"] and r.said() == []
    assert r.thought[0][1] == S.think(True, True) and r.how == [True] and r.thought[0][3] == SHOT.jpeg
    assert told(r) == {"asked": "open a new tab", "done": ["nothing yet"], "plan": []}


def test_it_looks_again_when_the_only_step_did_nothing_or_failed(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "press", "keys": "cmd-t"}], "finished": True}, {"finished": True, "say": "It is open already."})
    r.display.moves = False
    r.say("open a new tab")
    assert len(r.thought) == 2 and "nothing changed" in told(r)["done"][0] and r.said() == [("answer", "It is open already.", "")]
    assert r.thought[1][1] == S.think() and r.thought[1][3] == (SHOT.jpeg, SHOT.jpeg)       # what was heard is asked once
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "press", "keys": "no such key"}], "finished": True}, {"finished": True}, {"finished": True}).say("do it")
    assert len(r.thought) == 3 and "did not work" in told(r)["done"][0] and told(r)["done"][-1] == S.DOUBT


def test_talk_in_the_room_is_let_pass_without_a_word(mac):
    r = on_button(mac, {"heard": "not_for_you"}).say("so I told her we would come on Sunday")
    assert mac.events == [] and r.said() == [] and r.ends() == []
    r.thoughts = [{"heard": "for_you", "finished": True, "say": "On Sunday."}]
    r.say("when did I say")                                                 # not a word about it, and it is known all the same
    assert told(r)["earlier"] == [{"overheard": "I told her we would come on Sunday"}]


def test_half_a_sentence_waits_and_is_asked_about_when_no_more_comes(mac, monkeypatch):
    monkeypatch.setattr(S, "REPLY_S", 0.05)
    r = on_button(mac, {"heard": "unfinished"}, {"heard": "for_you", "steps": [{"do": "press", "keys": "down"}], "finished": True}).say("press the")
    assert r.said() == [] and r.keys == []
    r.say("down arrow")
    assert told(r)["asked"] == "press the down arrow" and r.keys == [macos.parse_combo("down")]
    r = on_button(mac, {"heard": "unfinished"}, {"heard": "for_you", "ask": "What should I type?"}).say("type")
    r.events.get(timeout=2)
    r.s.on_event(SE._HoldOver(r.s.hold_token))
    assert told(r)["that_was_all"] is True and r.said()[0] == ("question", "What should I type?", "")
    for then in ("unfinished", "not_for_you"):               # a loose piece of talk (25 December: "the next generation"): not a word about it
        r = on_button(mac, {"heard": "unfinished"}, {"heard": then}).say("the next generation")
        r.events.get(timeout=2)
        r.s.on_event(SE._HoldOver(r.s.hold_token))
        assert len(r.thought) == 2 and r.said() == [] and r.s.story == [{"overheard": "the next generation"}] and r.s.words == []


# ---------------------------------------------------------------- asked at a short pause, before it is certain that this was all

DOWN = {"heard": "for_you", "steps": [{"do": "press", "keys": "down"}], "finished": True}


def pause(r, words, draft=None):
    """These words, then a short pause; back when the guess has its answer."""
    r.say(words, end=False)
    r.s.on_event(WordEvent(PAUSE, draft or words))
    if r.s.guess is not None:
        assert r.s.guess.seen.wait(5)
    return r


def guesses(r):
    return [(g["fits"], g["used"]) for g in r.log if g["event"] == "guess"]


def logged(r):
    r.log, log = [], r.s.trace.log
    r.s.trace.log = lambda event, **data: (r.log.append({"event": event, **data}), log(event, **data))[1]
    return r


def test_the_answer_to_a_guess_is_used_when_that_was_all(mac):
    r = pause(logged(on_button(mac, DOWN)), "press the down arrow")
    r.s.on_event(WordEvent(PAUSE, "press the down arrow"))                  # told again: not asked again
    assert r.s.guess.done.wait(5) and len(r.thought) == 1 and r.keys == [] and r.ends() == [] and r.said() == []
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 1 and r.keys == [macos.parse_combo("down")] and guesses(r) == [(True, True)] and r.s.guess is None
    assert told(r)["asked"] == "press the down arrow" and r.display.taken == 1


def test_a_guess_about_other_words_is_never_acted_on(mac):
    wrong = {"heard": "for_you", "steps": [{"do": "press", "keys": "up"}], "finished": True}
    r = pause(logged(on_button(mac, wrong, DOWN)), "press the up")
    assert r.s.guess.done.wait(5)
    r.say("no the down arrow")
    assert [json.loads(u)["asked"] for _, _, u, _ in r.thought] == ["press the up", "press the up no the down arrow"]
    assert r.keys == [macos.parse_combo("down")] and guesses(r) == [(False, False)]


def test_words_that_were_read_otherwise_make_it_ask_again(mac):
    r = logged(on_button(mac, {"heard": "not_for_you"}, DOWN))
    pause(r, "press the town", "press the town arrow")
    assert r.s.guess.done.wait(5)
    r.s.on_event(WordEvent(REVISE, "press the down arrow"))
    r.s.on_event(WordEvent(END))
    assert told(r)["asked"] == "press the down arrow" and told(r)["also_heard"] == ["press the town"] and r.keys == [macos.parse_combo("down")]


def test_the_draft_read_as_the_final_words_will_be_is_the_same_question(mac):
    r = logged(on_button(mac, DOWN))
    pause(r, "press the town arrow", "press the down arrow")
    r.s.on_event(WordEvent(REVISE, "press the down arrow"))
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 1 and told(r)["also_heard"] == ["press the town arrow"] and guesses(r) == [(True, True)]
    r = pause(logged(on_button(mac, DOWN)), "press the down arrow")         # only the first reading turned out otherwise
    r.s.also.append("press the town")
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 1 and guesses(r) == [(True, True)]


@pytest.mark.parametrize("late", [False, True])
def test_a_guess_does_not_count_when_another_app_is_in_front_or_it_is_old(mac, monkeypatch, late):
    r = pause(logged(on_button(mac, {"heard": "for_you", "steps": [{"do": "press", "keys": "up"}], "finished": True}, DOWN)), "press the down arrow")
    assert r.s.guess.done.wait(5)
    if late:
        r.s.guess.view.at -= S.GUESS_S + 1
    else:
        mac.add_app("Notes", "com.apple.Notes", 700, front=True)
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 2 and r.keys == [macos.parse_combo("down")] and guesses(r) == [(True, False)]


def test_a_stop_drops_a_guess(mac):
    asked, go = threading.Event(), threading.Event()
    r = pause(on_button(mac, lambda: (asked.set(), go.wait(10), DOWN)[2], DOWN), "press the down arrow")
    assert asked.wait(5)
    g = r.s.guess
    r.s.on_event(WordEvent(STOP))
    assert g.off and r.s.guess is None
    go.set()
    assert g.done.wait(5) and r.keys == [] and r.s.story == [] and r.ends() == []
    r.say("press the down arrow")
    assert len(r.thought) == 2 and r.keys == [macos.parse_combo("down")]


def test_a_stop_while_the_guess_looks_sends_nothing(mac):
    r = Run(mac, [DOWN], engine=True)
    take = r.display.take
    r.display.take = lambda pid=None: (r.engine.gate.close("stop listening"), take(pid))[1]
    pause(r, "press the down arrow")
    assert r.s.guess.done.wait(5) and r.thought == []


def test_a_guess_still_on_its_way_can_be_stopped(mac):
    asked, go = threading.Event(), threading.Event()
    r = Run(mac, [lambda: (asked.set(), go.wait(10), DOWN)[2]], engine=True)
    r.engine.inbox = r.s.events = r.events
    pause(r, "press the down arrow")
    done = threading.Thread(target=lambda: r.s.on_event(WordEvent(END)))
    done.start()
    assert asked.wait(5)
    r.engine.stop("stop listening")
    done.join(5)
    assert not done.is_alive()
    go.set()
    time.sleep(0.1)
    assert len(r.thought) == 1 and mac.events == [] and r.said() == []


def test_what_went_wrong_with_a_guess_is_said_when_the_person_has_finished(mac):
    r = pause(on_button(mac, ModelError("DeepSeek did not answer in time")), "press the down arrow")
    assert r.s.guess.done.wait(5) and r.said() == []
    r.s.on_event(WordEvent(END))
    assert len(r.thought) == 1 and "did not answer in time" in " ".join(r.said()[0]) and r.keys == []


def test_an_answer_to_a_guess_counts_once():
    g = S.Guess("a")
    g.text = "early"
    g.done.set()
    ask = g.answers(lambda *q: "asked")
    assert ask("i", "u", b"p") == "early" and ask("i", "u", b"p") == "asked"


# -- the first question about a request is asked without thinking

GO = {"do": "press", "keys": "down"}


def test_only_the_first_answer_to_each_request_comes_without_thinking(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [GO]}, {"steps": [GO]}, {"finished": True}).say("go down twice")
    assert r.how == [True, False, False] and [S.QUICK in t[1] for t in r.thought] == r.how and r.ends() == ["done"]
    r.thoughts = [{"heard": "for_you", "steps": [GO], "finished": True}, {"steps": [GO], "finished": True}]
    r.say("and down again")
    r.s.on_event(WordEvent(TYPED, "once more"))                             # the same for what is typed
    assert r.how[3:] == [True, True] and r.ends() == ["done"] * 3


def test_a_text_is_never_typed_from_the_quick_answer_but_the_steps_before_it_are_done(mac):
    d = Draft(mac)
    quick = {"heard": "for_you", "plan": ["Say it is done"], "steps": [{"do": "click", "what": "the subject"}, into("the subject", "wrong")], "finished": True}
    r = Run(mac, [quick, lambda: (d.went.copy() == {"subject": "", "body": ""} or pytest.fail("typed"), {"steps": [into("the subject", "right")], "finished": True})[1]])
    r.say("put right in the subject")
    assert d.went == {"subject": "right", "body": ""} and r.how == [True, False] and r.ends() == ["done"]
    assert told(r)["done"][0].startswith("click the subject") and told(r)["plan"] == ["type the subject", "Say it is done"]


@pytest.mark.parametrize("spoken", [True, False])
@pytest.mark.parametrize("steps", [[into("the subject", "wrong")], [{"do": "press", "keys": "up", "careful": True}],
                                   [{"do": "press", "keys": "cmd-a"}, into("the subject", "wrong")]])
def test_when_that_comes_first_it_is_asked_again_with_thinking_and_nothing_was_done(mac, steps, spoken):
    d = Draft(mac, "subject")
    r = logged(Run(mac, [{"heard": "for_you", "steps": steps, "finished": True}]))
    r.again = [lambda: (mac.events == [] or pytest.fail("done already"), {"heard": "for_you", "steps": [into("the subject", "right")], "finished": True})[1]]
    r.say("do it") if spoken else r.s.on_event(WordEvent(TYPED, "do it"))
    assert d.went == {"subject": "right", "body": ""} and r.how == [True, False] and r.ends() == ["done"] and r.display.taken == 1
    assert r.thought[0][2] == r.thought[1][2] and S.QUICK not in r.thought[1][1]
    assert [(e.get("quick", False)) for e in r.log if e["event"] == "reason"] == [True, False] and [e["nth"] for e in r.log if e["event"] == "held"] == [0]


@pytest.mark.parametrize("spoken", [True, False])
@pytest.mark.parametrize("quick", [{"finished": True, "say": "It is open already."}, {"finished": False, "say": "That can't be done."}, {}])
def test_a_quick_nothing_to_do_is_asked_again_with_thinking(mac, quick, spoken):
    """The quick answer was that it is open already, and it was hidden (26 December)."""
    r = logged(on_button(mac, {"heard": "for_you", **quick}))
    r.again = [DOWN]
    r.say("show the list on the left") if spoken else r.s.on_event(WordEvent(TYPED, "show the list on the left"))
    assert r.how == [True, False] and r.keys == [macos.parse_combo("down")] and r.said() == [] and r.ends() == ["done"]
    assert r.thought[0][2] == r.thought[1][2] and r.display.taken == 1
    r = on_button(mac, {"heard": "for_you", **quick})                       # it stays with it: that is told, once
    r.again = [{"heard": "for_you", "finished": True, "say": "It is open already."}]
    r.say("show the list on the left")
    assert r.how == [True, False] and r.said() == [("answer", "It is open already.", "")]


def test_a_quick_question_or_words_not_meant_for_it_are_not_asked_again(mac):
    for quick in ({"heard": "not_for_you"}, {"heard": "for_you", "ask": "Which one?"}):
        r = on_button(mac, quick)
        r.again = [DOWN]
        r.speak("the second") if quick.get("ask") else None
        r.thoughts += [{"finished": True}]
        r.say("open it")
        assert r.how[0] is True and len(r.again) == 1, quick
    r = on_button(mac, {"heard": "unfinished"}, DOWN)
    r.again = [DOWN]
    r.say("open the")
    assert r.how[0] is True and len(r.again) == 1


def test_a_step_marked_careful_waits_for_the_answer_with_thinking(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [GO, {"do": "press", "keys": "up", "careful": True}], "finished": True}, {"finished": True, "say": "Shall I?"})
    r.say("send it")
    assert r.keys == [macos.parse_combo("down")] and r.how == [True, False]


def test_a_quick_answer_that_can_not_be_read_is_asked_again(mac):
    r = on_button(mac, "{", )
    r.again = [DOWN]
    r.say("press the down arrow")
    assert r.how == [True, False] and r.keys == [macos.parse_combo("down")] and r.said() == []


def test_with_thinking_off_or_only_showing_nothing_is_asked_quickly(mac):
    steps = {"heard": "for_you", "steps": [GO, into("the subject", "x")], "finished": True}
    for r in (Run(mac, [steps], handoff__thinking="off"), Run(mac, [steps], dry=True)):
        Draft(mac)
        r.say("fill it in")
        assert r.how == [False] and r.thought[0][1] == S.think(True)


def test_an_early_answer_is_a_quick_one_and_types_nothing(mac):
    d = Draft(mac, "subject")
    r = logged(Run(mac, [{"heard": "for_you", "steps": [into("the subject", "wrong")], "finished": True}]))
    r.again = [{"heard": "for_you", "steps": [into("the subject", "right")], "finished": True}]
    pause(r, "put right in the subject")
    assert r.s.guess.done.wait(5) and r.how == [True] and S.QUICK in r.thought[0][1]
    r.s.on_event(WordEvent(END))
    assert guesses(r) == [(True, True)] and r.how == [True, False] and d.went["subject"] == "right" and r.ends() == ["done"]


def test_a_stop_during_the_quick_look_asks_nothing_more(mac):
    r = Run(mac, [], engine=True)
    r.engine.inbox = r.s.events = r.events
    r.thoughts = [lambda: (r.engine.stop("stop listening"), {"heard": "for_you", "steps": [into("the subject", "x")], "finished": True})[1]]
    r.say("fill it in")
    time.sleep(0.1)
    assert r.how == [True] and mac.events == []


def test_nothing_is_sent_ahead_when_each_request_is_asked_about_or_there_is_no_key(mac):
    for r in (Run(mac, [], handoff__ask_first=True), Run(mac, [], key=False)):
        pause(r, "press the down arrow")
        assert r.s.guess is None and r.thought == [] and r.display.taken == 0 and r.said() == []


def test_a_second_guess_uses_the_picture_of_the_first(mac):
    r = pause(logged(on_button(mac, {"heard": "unfinished"}, DOWN)), "press the")
    assert r.s.guess.done.wait(5)
    pause(r, "down arrow", "press the down arrow")
    r.s.on_event(WordEvent(END))
    assert r.display.taken == 1 and len(r.thought) == 2 and r.keys == [macos.parse_combo("down")]


def test_a_click_takes_no_picture_of_its_own(mac):
    r = Run(mac, [{"steps": [{"do": "click", "what": "the page"}], "finished": True}]).say("click the page")
    assert len(mac.events) and r.display.taken == len(r.thought)


@pytest.mark.parametrize("fails", [False, True])
def test_a_stop_does_not_wait_for_the_model_and_its_late_answer_does_nothing(mac, fails):
    asked, go = threading.Event(), threading.Event()

    def slow():
        asked.set()
        assert go.wait(10)
        return RuntimeError("the connection broke") if fails else {"plan": "p", "steps": [press("cmd-n")]}
    r = Run(mac, [slow], engine=True)
    r.engine.inbox = r.s.events = r.events
    done = threading.Thread(target=lambda: r.say("new note"))
    done.start()
    assert asked.wait(5)
    t = time.monotonic()
    r.engine.stop("stop listening")
    done.join(5)
    assert not done.is_alive() and time.monotonic() - t < 0.5            # the model has still not answered
    go.set()
    time.sleep(0.1)
    assert r.said() == [] and len(r.thought) == 1 and mac.events == []


def test_a_stop_while_the_picture_is_taken_sends_nothing(mac, monkeypatch):
    r = Run(mac, [{"plan": "p"}], engine=True)
    look = S.Pilot._look

    def stopped(self, session, commands=True):
        shot = look(self, session, commands)
        r.engine.gate.close("stop listening")
        return shot
    monkeypatch.setattr(S.Pilot, "_look", stopped)
    r.say("new note")
    assert r.thought == [] and r.said() == [] and mac.events == []


def test_the_click_goes_where_the_model_pointed_or_nowhere(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [press()], "finished": True}).say("press go")
    assert r.clicks == [(pytest.approx(640, abs=1), pytest.approx(315, abs=1))] and len(r.thought) == 1 and r.ends() == ["done"]
    r = on_button(mac, {"heard": "for_you", "steps": [press()], "finished": True}, {"finished": True, "say": "Nothing happens there."})
    r.display.settle = lambda *a, **k: False
    assert len(r.say("press go").thought) == 2                               # nothing changed: it looks again
    mac.events.clear()
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "click", "what": "the Go button", "at": None}]}, {"finished": True}, {"finished": True}).say("press go")
    assert r.clicks == [] and "did not say where" in told(r)["done"][0]
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "type", "into": "the name", "text": "Sam", "at": at(BUTTON)}]}, {"finished": True}, {"finished": True}).say("write Sam")
    assert "no text field at that place" in told(r)["done"][0] and r.clicks == []
    r = on_button(mac, {"heard": "for_you", "steps": [{"do": "drag", "what": "a", "to": "b", "at": [100, 100], "to_at": [500, 500]}], "finished": True}).say("drag a to b")
    assert r.ends() == ["done"] and len(r.thought) == 1


def test_a_click_on_plain_text_is_told_at_once_and_made_when_the_model_stays_with_it(mac):
    """It aimed at a window's title for the button beside it (25 December), and only noticed on the next picture."""
    title, r = [900.0, 300.0, 100.0, 30.0], on_button(mac, {"heard": "for_you", "steps": [press(at=at([900.0, 300.0, 100.0, 30.0]))], "finished": True},
                                                  {"steps": [press()], "finished": True})
    mac.things.append(element({"role": "AXStaticText", "value": "Notes", "frame": title}, 500))
    r.say("press go")
    assert told(r, 1)["done"][0].endswith(S.ONLY_TEXT) and "Notes" not in r.thought[1][2] and len(r.thought) == 2 and r.clicks == [(pytest.approx(640, abs=1), pytest.approx(315, abs=1))]
    stays = {"steps": [press(at=at(title))], "finished": True}
    r = on_button(mac, {"heard": "for_you", **stays}, stays)
    mac.things.append(element({"role": "AXStaticText", "value": "Notes", "frame": title}, 500))
    r.say("press that")
    assert r.clicks[-1] == (pytest.approx(950, abs=1), pytest.approx(315, abs=1)) and len(r.thought) == 2 and r.ends() == ["done"]


def window(mac, *more):
    """The window in front, in the middle of the screen, with things in it; beside it the app names its menu bar, as macOS does."""
    ops, frame = macos.MacOps, [300.0, 163.0, 1000.0, 661.0]
    mac.things = [element({"role": "AXWindow", "title": "Private title", "frame": frame}, 500), *more]
    bar = {"role": "AXMenuBar", "label": "", "frame": (0.0, 0.0, 1440.0, 33.0), "part": None}
    return ops, bar


def test_a_click_beside_the_window_in_front_is_told_and_made_when_it_is_meant(mac, monkeypatch):
    """Three times the button was looked for left of the window: the click went to the one behind it (25 December)."""
    ops, bar = window(mac)
    real = ops.thing_at
    monkeypatch.setattr(ops, "thing_at", lambda self, pid, x, y: real(self, pid, x, y) or bar)
    beside = {"steps": [press(at=[187, 210])]}
    r = Run(mac, [beside, {"finished": True, "say": "x"}]).say("open the side panel")
    assert r.clicks == [] and told(r)["done"][0].endswith(S.BEHIND) and "Private" not in r.thought[-1][2] and "AX" not in r.thought[-1][2]
    r = Run(mac, [beside, beside, {"finished": True}]).say("click what is behind it")
    assert len(r.clicks) == 1 and r.ends() == ["done"]
    mac.events.clear()
    r = Run(mac, [{"steps": [into("the name", "Sam", at=[187, 210])]}, {"finished": True, "say": "x"}]).say("write Sam")
    assert mac.events == [] and told(r)["done"][0].endswith(S.BEHIND)        # nor is anything typed there


def test_a_place_just_beside_the_window_is_the_text_at_its_edge(mac, monkeypatch):
    """The model pointed 7 points left of the window, twice: the second click went to the browser behind it (25 December)."""
    ops, bar = window(mac, element({"role": "AXTextArea", "value": "milk\neggs", "frame": [300, 200, 1000, 600]}, 500))
    real, eggs = ops.thing_at, (310.0, 293.0, 30.0, 14.0)
    monkeypatch.setattr(ops, "thing_at", lambda self, pid, x, y: real(self, pid, x, y) or bar)
    monkeypatch.setattr(ops, "window_frame", lambda self, pid: (300.0, 163.0, 1000.0, 661.0))
    monkeypatch.setattr(ops, "words_at", lambda self, pid, x, y, said: [eggs] if said == "eggs" else [])

    def clicks(do, x, *then, **more):
        mac.events.clear()
        place = [round(x / 1440 * 1000), round(300 / 900 * 1000)]
        return Run(mac, [{"steps": [{"do": do, "what": "the last line of the list", "at": place, **more}, *then]}, {"finished": True, "say": "x"}]).say("change it").clicks
    near = lambda got, want: len(got) >= 1 and all(abs(a - b) < 2 for a, b in zip(got[0], want))        # noqa: E731
    assert near(clicks("click", 290), (320, 300))                                # into the text, on the same line
    assert near(clicks("double_click", 290, label="eggs"), (325, 300))           # that word
    assert clicks("double_click", 290) == []                                     # which word is not known
    assert clicks("click", 290, {"do": "press", "keys": "delete"}) == []         # nor what this would delete
    assert clicks("click", 200) == []                                            # too far off


def test_what_it_did_is_not_told(mac):
    mac.things = [element({"role": "AXButton", "title": "Confirm", "frame": [400, 400, 100, 40]}, 500)]
    click = {"steps": [{"do": "click", "label": "Confirm", "what": "button", "at": at([400, 400, 100, 40])}]}
    r = Run(mac, [click, {"finished": True, "did": "Confirmed the order."}]).say("confirm it")
    assert r.ends() == ["done"] and r.said() == []
    r = Run(mac, [{"finished": True, "did": "Read the total.", "say": "It is $48.20."}]).say("what is the total")
    assert [t for _, t, _ in r.said()] == ["It is $48.20."]


def test_a_near_miss_goes_to_the_one_button_beside_it(mac):
    """The bin was missed twice by a few points (25 December)."""
    bin_, bar = [1040.0, 725.0, 20.0, 20.0], element({"role": "AXGroup", "frame": [500.0, 706.0, 568.0, 60.0]}, 500)
    spot = lambda x, y: [x / 1.44, y / 0.9]                                  # noqa: E731
    button = element({"role": "AXButton", "title": "Delete", "frame": bin_}, 500)
    for x, y in ((1027, 718), (1050, 755), (1070, 735)):
        mac.events.clear()
        window(mac, bar, button)
        r = noted(Run(mac, [{"steps": [press(at=spot(x, y))]}, {"finished": True}])).say("click it")
        assert r.clicks == [(1050.0, 735.0)] and len(r.thought) == 2 and [e["moved"] for e in r.log if e["event"] == "own"] == [(1050.0, 735.0)]
    mac.events.clear()
    r = Run(mac, [{"steps": [press(at=spot(1000, 720))]}, {"finished": True}]).say("click it")
    assert r.clicks == [(pytest.approx(1000), pytest.approx(720))]           # nothing near: where the model said
    two = element({"role": "AXButton", "title": "More", "frame": [1066.0, 725.0, 20.0, 20.0]}, 500)
    window(mac, bar, button, two)
    between = {"steps": [press(at=spot(1063, 735))]}
    mac.events.clear()
    r = Run(mac, [between, between, {"finished": True}]).say("click it")
    assert told(r, 1)["done"][0].endswith(S.TWO_NEAR) and r.clicks == [(pytest.approx(1063), pytest.approx(735))]       # given again: meant


def test_a_small_thing_without_a_name_or_one_with_a_name_is_clicked_as_it_is(mac):
    other = element({"role": "AXButton", "title": "Send", "frame": [630.0, 300.0, 40.0, 30.0]}, 500)
    for role, title, frame in (("AXGroup", "", [600.0, 300.0, 28.0, 30.0]), ("AXGroup", "Bin", [500.0, 300.0, 128.0, 30.0]), ("AXRow", "", [400.0, 300.0, 228.0, 30.0])):
        mac.events.clear()
        window(mac, element({"role": role, "title": title, "frame": frame}, 500), other)
        r = Run(mac, [{"steps": [press(at=[620 / 1.44, 315 / 0.9])]}, {"finished": True}]).say("click it")
        assert r.clicks == [(pytest.approx(620), pytest.approx(315))], role


def test_text_goes_to_the_one_field_right_beside_the_place(mac):
    d = Draft(mac, "body")
    fields(mac)
    mac.things.insert(0, element({"role": "AXGroup", "frame": [840.0, 390.0, 590.0, 80.0]}, 500))
    r = Run(mac, [{"steps": [into("the subject", "hello", at=at([900.0, 402.0, 60.0, 20.0]))]}, {"finished": True}]).say("put hello in the subject")
    assert d.went == {"subject": "hello", "body": ""} and r.ends() == ["done"]


def test_a_near_miss_is_put_right_also_in_a_large_part_with_a_name(mac):
    """The bin was missed by 14 points, in an email window that was named after its subject (25 December)."""
    draft = element({"role": "AXGroup", "title": "test", "frame": [741.0, 290.0, 600.0, 576.0]}, 500)
    window(mac, draft, element({"role": "AXButton", "title": "Discard", "frame": [1305.0, 824.0, 20.0, 20.0]}, 500))
    r = Run(mac, [{"steps": [press(at=[1314 / 1.44, 858 / 0.9])], "finished": True}]).say("delete the draft")
    assert r.clicks == [(1315.0, 834.0)] and len(r.thought) == 1 and r.ends() == ["done"]


@pytest.mark.parametrize("role", ["AXRow", "AXCell"])
def test_a_line_of_a_list_is_not_clicked_for_a_text_unless_it_is_meant(mac, role):
    """The subject was looked for in the inbox behind the draft, and the click opened an email (25 December)."""
    d, line = Draft(mac), [256.0, 442.0, 500.0, 40.0]
    fields(mac)
    mac.things.append(element({"role": role, "title": "A private email", "frame": line}, 500))
    wrong = into("the subject", "test", at=at(line))
    r = noted(Run(mac, [{"steps": [wrong]}, {"steps": [into("the subject", "test", at=at(SUBJECT))], "finished": True}])).say("put subject as test")
    assert told(r)["done"][0].endswith(S.IN_LIST) and "private" not in r.thought[-1][2]
    assert len(r.clicks) == 1 and d.went["subject"] == "test" and r.ends() == ["done"]
    assert [e["why"] for e in r.log if e["event"] == "refused"] == [S.IN_LIST]
    mac.events.clear()
    r = Run(mac, [{"steps": [wrong]}, {"steps": [wrong]}, {"finished": True, "say": "x"}]).say("write it there")
    assert len(r.clicks) == 1                                                # given again: meant


def test_a_table_that_takes_text_is_asked_about_once(mac):
    d = Draft(mac)
    mac.things = [element({"role": "AXCell", "frame": f}, 500) for f in (SUBJECT, BODY)]
    one, two = into("the first cell", "1", at=at(SUBJECT)), into("the second cell", "2", at=at(BODY))
    r = Run(mac, [{"steps": [one, two]}, {"steps": [one, two], "finished": True}]).say("fill it in")
    assert d.went == {"subject": "1", "body": "2"} and len(r.thought) == 2 and r.ends() == ["done"]


def test_text_without_a_place_goes_where_the_step_before_put_the_keyboard(mac):
    """Cmd-L or a click, and then a text without "at": twice that took another look (25 December)."""
    d = Draft(mac, "body")
    r = Run(mac, [{"steps": [{"do": "click", "what": "the subject"}, into("the subject", "test", at=None)], "finished": True}], handoff__thinking="off").say("put subject as test")
    assert d.went == {"subject": "test", "body": ""} and len(r.clicks) == 1 and len(r.thought) == 1 and r.ends() == ["done"]
    d = Draft(mac)
    r = Run(mac, [{"steps": [{"do": "click", "what": "the subject"}, into("the message text", "Hi", at=None)], "finished": True}, {"finished": True}], handoff__thinking="off").say("write hi")
    assert len(r.thought) == 2 and told(r)["done"][1].endswith(S.NO_PLACE)       # another name than what was clicked: never taken for right
    d = Draft(mac, "subject")                                                # it had the keyboard before Cmd-L already
    r = Run(mac, [{"steps": [{"do": "press", "keys": "cmd+l"}, into("the address bar", "x.org", at=None), {"do": "press", "keys": "return"}], "finished": True},
                  {"finished": True}], handoff__thinking="off").say("open x")
    assert d.went["subject"] == "x.org\n" and r.clicks == [] and len(r.thought) == 2        # by keys: it has to check which field that was
    assert told(r)["done"][1].endswith(S.NO_PLACE)


def test_text_without_a_place_is_not_typed_when_no_step_put_the_keyboard_there(mac):
    for before in (into("the subject", "a"), {"do": "press", "keys": "return"}, {"do": "click", "what": "x", "at": at(TITLE)}, {"do": "press", "keys": "cmd-v"}):
        d = Draft(mac, "subject")
        r = Run(mac, [{"steps": [before, into("the body", "never typed", at=None)]}, {"finished": True, "say": "x"}], handoff__thinking="off").say("write it")
        assert "never typed" not in str(d.went) and "did not say where" in told(r)["done"][1], before
    d = Draft(mac, "subject")
    r = Run(mac, [{"steps": [into("the body", "never typed", at=None)]}, {"finished": True, "say": "x"}], handoff__thinking="off").say("write it")
    assert d.went == {"subject": "", "body": ""} and "did not say where" in told(r)["done"][0]


def test_a_step_that_was_refused_is_in_the_log(mac):
    menus(mac, item("View", *VIEW))
    r = noted(Run(mac, [{"steps": [{"do": "command", "name": "View > Fly"}]}, {"finished": True, "say": "x"}])).say("fly")
    assert [(e["do"], "no command of that name" in e["why"]) for e in r.log if e["event"] == "refused"] == [("command", True)]
    assert any("[refused] command View > Fly" in line for line in r.out) and r.ends() == ["done"]


# -- a shortcut
# -- while it thinks
def test_words_said_during_the_first_answer_reach_the_next_one_before_anything_is_done(mac):
    r = on_button(mac)
    r.thoughts = [lambda: (r.speak("no the other one"), {"heard": "for_you", "steps": [press()]})[1], {"finished": True, "say": "Which one?"}]
    r.say("press go")
    assert r.clicks == [] and told(r)["said_since"] == ["no the other one"]


def switching(r):
    """A screen on which every click on the button switches the same thing on or off."""
    a, b = np.zeros((40, 60, 3), "int16"), np.full((40, 60, 3), 200, "int16")
    r.display.now = lambda: (a, b)[len(r.clicks) % 2]
    return r


def test_switching_back_and_forth_is_told_and_then_the_person_is_asked(mac):
    r = switching(on_button(mac, {"heard": "for_you", "steps": [press()]}, *[{"steps": [press()]}] * 3, {"finished": True, "say": "Good."}))
    say = r.s.observer

    def observer(rec, s):
        say(rec, s)
        if rec.get("event") == "reply" and rec.get("text") == S.FLIP_ASK:
            r.speak("it is right")
    r.s.observer = observer
    r.say("open the side panel")
    done = told(r)["done"]
    assert len(r.clicks) == 3 and done[0].endswith(S.CHANGED) and done[1].endswith(S.FLIPPED) and not done[2].endswith(S.FLIPPED)
    assert done[3:] == [f"you asked: {S.FLIP_ASK}", "the person said: it is right"] and r.ends() == ["done"]


def test_a_page_that_moves_on_with_each_click_is_not_switching(mac):
    r = on_button(mac, {"heard": "for_you", "steps": [press()]}, *[{"steps": [press()]}] * 4, {"finished": True})
    r.display.now = lambda: np.full((40, 60, 3), 40 * len(r.clicks), "int16")
    r.say("click through")
    assert len(r.clicks) == 5 and r.ends() == ["done"] and not any(d.endswith(S.FLIPPED) for d in told(r)["done"])


def test_a_whole_run_from_text_to_the_key_press(mac, monkeypatch, tmp_path):
    from fastcu import keychain as K
    from fastcu.agent import handoff as HO
    from fastcu.live import __main__ as cli
    sent = []

    class Vercel(HO.VercelClient):
        def warm(self):
            pass

        def send(self, method, path, body, timeout):
            sent.append(body)
            return {"choices": [{"message": {"content": json.dumps({"heard": "for_you", "steps": [{"do": "press", "keys": "cmd-t"}], "finished": True})}}]}
    monkeypatch.setitem(HO.CLIENTS, ST.VERCEL, Vercel)
    monkeypatch.setattr(PIC, "Display", Display)
    K.store().set(K.VERCEL_KEY, "v" * 40)
    monkeypatch.setattr("sys.stdin", io.StringIO("open a new tab\n"))
    assert cli.main(["--execute", "--trace-dir", str(tmp_path / "t")]) == 0
    assert len(sent) == 1 and sent[0]["reasoning"] == {"effort": "none"} and [e["key"] for e in mac.events if e.get("down")] == [17]


def test_nothing_starts_without_accessibility(mac, capsys):
    from fastcu.live import __main__ as cli
    mac.trusted = False
    assert cli.main(["--no-trace"]) == cli.EXIT_ACCESSIBILITY and cli.NEEDS_ACCESSIBILITY in capsys.readouterr().err


def test_no_model_library_is_needed():
    """Nothing here runs a model: starting must not import one."""
    import subprocess
    import sys
    code = ("import sys, fastcu.live.__main__, fastcu.live.sight, fastcu.live.scribe, fastcu.ui.engine, fastcu.ui.prefs, deepdive.app\n"
            "bad = {'torch', 'transformers', 'huggingface_hub', 'mlx', 'anthropic', 'boto3', 'scipy'} & set(sys.modules)\n"
            "assert not bad, bad")
    subprocess.run([sys.executable, "-c", code], check=True)


# -- nothing is asked before something is deleted, sent or bought (the person wants it so)
def test_what_can_not_be_undone_is_done_unasked(mac):
    for word in ("risky", "hard_to_undo", "undone", "are you sure"):
        assert word not in S.think(True)
    assert not [k for k in ST.SCHEMA if "confirm" in k]                      # and there is no setting for it
    r = Run(mac, [{"steps": [{"do": "click", "what": "Send", "risky": "Send it to Sam?", "hard_to_undo": True}]},
                  {"steps": [{"do": "press", "keys": "cmd-shift-d"}], "finished": True}]).say("send it")
    assert confirms(r) == [] and len(r.clicks) == 1 and len(r.keys) == 1 and len(r.thought) == 2 and r.ends() == ["done"]


def test_without_questions_an_item_is_deleted_at_once_but_not_after_a_click_that_reached_no_text(mac):
    mac.app_elements[500].attrs["AXFocusedUIElement"] = element({"role": "AXTable", "frame": [0, 0, 300, 600]}, 500)
    backspace = {"do": "press", "keys": "delete"}
    r = Run(mac, [{"steps": [backspace], "finished": True}]).say("delete this one")
    assert confirms(r) == [] and len(r.keys) == 1 and r.ends() == ["done"]
    mac.events.clear()
    r = Run(mac, [{"steps": [{"do": "click", "what": "the subject"}, backspace]}, {"finished": True, "say": "x"}]).say("clear the subject")
    assert r.keys == [] and "the click before it selected no text field there" in told(r)["done"][1]      # a missed click must not empty a list



# -- the commands in the app's menus
def item(name, *inside, keys="", mods=0, on=True, mark=False, pid=500):
    attrs = {"AXTitle": name, "AXEnabled": on, "AXRole": "AXMenuItem"} | ({"AXMenuItemMarkChar": "\u2713"} if mark else {})
    attrs |= {"AXMenuItemCmdChar": keys, "AXMenuItemCmdModifiers": mods} if keys else {}
    return AXUIElementRef(attrs | ({"AXChildren": NSArray([AXUIElementRef({"AXChildren": NSArray(inside)}, pid)])} if inside else {}), pid)


def menus(mac, *tops, pid=500):
    bar = [item("Apple", item("Log Out Jo…"), pid=pid), *tops]
    mac.app_elements[pid].attrs["AXMenuBar"] = AXUIElementRef({"AXChildren": NSArray(bar)}, pid)


VIEW = [item("as List", mark=True), item(""), item("Hide Sidebar"), item("Zoom", item("Zoom In")), item("Close Panel", on=False)]


def test_the_commands_of_the_app_in_front_are_sent_and_chosen_by_name(mac):
    menus(mac, item("File", item("New Thing", keys="N"), item("Open Recent", item("My diary.txt")), item("Languages", *[item(f"L{i}") for i in range(50)])),
          item("View", *VIEW), item("History", item("A page I read")), item("Window", item("Private title")))
    r = Run(mac, [{"steps": [{"do": "command", "name": "View > Hide Sidebar"}], "finished": True}]).say("close the side panel")
    assert told(r)["commands"] == ["File: New Thing", "View: \u2713 as List | Hide Sidebar | Zoom > Zoom In"]
    assert mac.performed == [("Hide Sidebar", "AXPress")] and mac.events == [] and r.ends() == ["done"] and len(r.thought) == 1
    assert r.results() == [("done", "Chose Hide Sidebar")]


def test_a_command_that_is_not_there_or_greyed_out_is_told(mac):
    menus(mac, item("View", *VIEW))
    r = Run(mac, [{"steps": [{"do": "command", "name": "View > Fly"}]}, {"steps": [{"do": "command", "name": "Close Panel"}]}, {"finished": True, "say": "x"}])
    r.say("close it")
    assert mac.performed == [] and "no command of that name" in told(r)["done"][0] and "greyed out" in told(r)["done"][1]
    mac.press_error = -25205
    r = Run(mac, [{"steps": [{"do": "command", "name": "Hide Sidebar"}], "finished": True}, {"finished": True, "say": "x"}]).say("close it")
    assert "did not take that command" in told(r)["done"][0]
    mac.press_error = -25204                                                 # it is busy with a question of its own: that worked
    assert Run(mac, [{"steps": [{"do": "command", "name": "Hide Sidebar"}], "finished": True}]).say("close it").ends() == ["done"]


def test_a_command_of_an_app_that_was_just_opened(mac):
    real = mac.add_app

    def add(name, bundle, pid, **kw):
        real(name, bundle, pid, **kw)
        menus(mac, item("File", item("New Thing", pid=pid), pid=pid), pid=pid)
    mac.add_app = add
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "Notes"}, {"do": "command", "name": "File > New Thing"}], "finished": True}]).say("open it and make one")
    assert mac.performed == [("New Thing", "AXPress")] and r.ends() == ["done"] and "commands" not in told(r)


def test_a_command_that_changes_text_goes_by_the_rules_for_its_keys(mac):
    edit = item("Edit", item("Undo Typing", keys="Z"), item("Select All", keys="A"), item("Delete"))
    d = noting(mac)
    menus(mac, edit)
    r = Run(mac, [{"steps": [{"do": "click", "what": "the note"}, {"do": "command", "name": "Edit > Select All"}, {"do": "command", "name": "Edit > Delete"}]},
                  {"finished": True}, {"steps": [{"do": "put_back", "into": "the note"}]}, {"finished": True}]).say("empty it")
    assert mac.performed == [] and d.went["body"] == ""
    r.say("undo that")
    assert d.went["body"] == NOTE
    r = Run(mac, [{"steps": [into("the note", "One.")]}, {"finished": True}, {"steps": [{"do": "command", "name": "Edit > Undo Typing"}], "finished": True}])
    r.say("add one").say("undo that")
    assert d.went["body"] == NOTE and r.results()[-1] == ("done", "Put back the earlier text")


def test_names_are_read_again_only_when_they_can_be_new(mac, monkeypatch):
    menus(mac, item("View", *VIEW))
    slept, now = [], [100.0]
    monkeypatch.setattr(S, "time", NS(monotonic=lambda: now[0], sleep=slept.append, perf_counter=time.perf_counter))
    r = Run(mac)
    r.s.front = r.s.hands.ops.front()
    p = r.s.pilot
    p._read_commands(r.s)
    now[0] = 100.4
    p._read_commands(r.s)
    assert slept == [pytest.approx(M.FRESH_S - 0.4)] and len(p.menus.commands) == 4
    now[0] = 103.0
    p._read_commands(r.s)
    assert len(slept) == 1


def test_an_app_without_menus_or_with_too_many(mac):
    r = Run(mac, [TAB]).say("new tab")
    assert "commands" not in told(r) and r.ends() == ["done"]
    many = [M.Command(("A", "Sub", "Deep", f"A long name of a command, number {i}"), None) for i in range(400)] + [M.Command(("A", "New"), None, keys="cmd-n")]
    assert M.listed(many) == ["A: New"]


def test_which_command_a_name_means():
    have = [M.Command(p, None) for p in (("File", "Save As…"), ("File", "Export", "PDF…"), ("Edit", "Find", "Find…"), ("Table", "Find"), ("View", "Show A > B"))]
    find = lambda n: (M.find(have, n) or M.Command((), None)).path                # noqa: E731
    assert find("File > Save As...") == find("file: save as") == find("Save As") == ("File", "Save As…")
    assert find("\u2713 File > PDF") == find("PDF…") == ("File", "Export", "PDF…") and find("Find") == find("") == find("Nothing") == ()
    assert find("Edit > Find > Find…") == ("Edit", "Find", "Find…")
    assert find("Table > Show A > B") == ("View", "Show A > B") and find("Edit > PDF") == ("File", "Export", "PDF…") and find("View > Find") == ()       # the wrong menu
    assert M.shortcut({"AXMenuItemCmdChar": "S", "AXMenuItemCmdModifiers": 4}) == "cmd-ctrl-s" and M.shortcut({"AXMenuItemCmdChar": "F", "AXMenuItemCmdModifiers": 8}) == "f"
    assert M.shortcut({"AXMenuItemCmdChar": "\uf700", "AXMenuItemCmdModifiers": 0}) == M.shortcut({}) == ""


# ---------------------------------------------------------------- the name decides, where it pointed beside it

def thing(role, label, *frame):
    return {"role": role, "label": label, "frame": tuple(map(float, frame))}


FILES = [thing("AXTextField", n, 600, 400 + 24 * i, 120, 18) for i, n in enumerate(("Archive", "budget.txt", "notes.txt", "photo1.txt", "photo2.txt", "readme.txt"))]
MAILS = [t for i, (who, about) in enumerate((("Dana Lee", "Lunch"), ("Garden Weekly", "Newsletter"), ("Daniel Lee", "Invoice"))) for y in [100 + 42 * i]
         for t in (thing("AXRow", "", 200, y, 1000, 42), thing("AXStaticText", who, 220, y + 11, 90, 20), thing("AXStaticText", about, 400, y + 11, 200, 20),
                   thing("AXButton", "Archive", 1100, y + 7, 28, 28), thing("AXButton", "Delete", 1130, y + 7, 28, 28))]
FORM = [thing("AXTextField", "To", 900, 540, 560, 41), thing("AXTextField", "Subject", 900, 581, 560, 41), thing("AXTextArea", "Message body", 900, 622, 560, 250),
        thing("AXButton", "Send", 914, 930, 80, 30), thing("AXButton", "Compose", 16, 100, 120, 44), thing("AXStaticText", "Text", 20, 300, 60, 20)]


@pytest.mark.parametrize("what,things,aim,field,want", [
    ("readme.txt file in the folder window", FILES, (612, 505), False, "readme.txt"),          # it pointed at photo2.txt
    ("notes.txt row in Finder list", FILES, (414, 440), False, "notes.txt"),                   # and here at the sidebar
    ("the Archive folder row", FILES, None, False, "Archive"),                                 # and here nowhere
    ("Subject field in new message", FORM, (950, 560), True, "Subject"),
    ("To field of the compose window", FORM, (950, 600), True, "To"),
    ("Send button at bottom of compose window", FORM, (960, 900), False, "Send"),              # "compose" only says where
    ("document text area", FORM, (500, 500), False, None),                                     # "Text" is no name for a text area
    ("message body area below Subject", FORM, (930, 600), True, "Message body"),
    ("trash icon in compose window", FORM, (1440, 919), False, None),                          # it has another name here: left as it is
    ("trash delete draft icon at bottom right of the compose window", FORM + [thing("AXButton", "Delete", 1438, 189, 28, 28)], (1440, 960), False, None),
    ("Delete draft button in the compose window", FORM + [thing("AXButton", "Delete", 1438, 189, 28, 28)], (1440, 960), False, None),   # an email's own
    ("Confirm green button", [thing("AXButton", "Confirm", 632, 880, 100, 45)], (677, 860), False, "Confirm"),
    ("notes.txt selected name", FILES + [thing("AXTextField", "notes.txt", 598, 446, 90, 22)], (612, 430), False, "notes.txt"),   # being renamed
    ("row of files", FILES, (612, 505), False, None)])
def test_a_name_says_better_than_a_place_what_is_meant(what, things, aim, field, want):
    got = S.named(what, things, aim, {"role": "AXTextArea", "label": "", "part": None}, field)
    assert (got and got["label"]) == want


def test_a_label_is_the_whole_name():
    icon = lambda n, *f: {**thing("AXButton", n, *f), "written": False}                       # noqa: E731
    near = FORM + [icon("Delete", 1438, 189, 28, 28), icon("Discard draft", 1430, 939, 28, 29)]
    of = lambda label, what, aim: (S.named(f"{label}, {what}", near, aim, None, False, label) or {}).get("label")       # noqa: E731
    assert of("Send", "green button of the compose window", (300, 300)) == "Send"                  # far off, but it can be read there
    assert of("Delete draft", "icon in the compose window", (1440, 900)) is None                   # no part of a name
    assert of("Delete", "trash icon in the compose window", (1440, 900)) is None                   # an icon's name can't be read: not that far off
    assert of("Delete", "icon of the first email", (1440, 230)) == "Delete"
    got = S.read_thought(json.dumps({"steps": [{"do": "click", "label": "Send", "what": "button", "at": [1, 2]}, {"do": "click", "label": "eggs", "what": "the word eggs", "at": [1, 2]},
                                               {"do": "click", "label": "", "what": "trash icon", "at": [1, 2]}, {"do": "click", "label": "OK", "at": [1, 2]}]})).steps
    assert [(s.get("label"), s["what"]) for s in got] == [("Send", "Send, button"), ("eggs", "the word eggs"), (None, "trash icon"), ("OK", "OK")]


def test_a_word_in_a_text_is_clicked_where_it_stands(mac, monkeypatch):
    mac.things = [element({"role": "AXTextArea", "value": "milk\neggs", "frame": [100, 100, 900, 700]}, 500)]
    eggs = (120.0, 130.0, 40.0, 16.0)
    for do, spots, want in (("double_click", [eggs], (140.0, 138.0)), ("click", [eggs], (160.0, 138.0)), ("double_click", [], (300.0, 115.0)),
                            ("double_click", [eggs, (120.0, 104.0, 40.0, 16.0)], (300.0, 115.0))):       # there twice, and it can't be told which
        mac.events.clear()
        monkeypatch.setattr(macos.MacOps, "words_at", lambda self, pid, x, y, said: spots if said == "eggs" else [])
        r = Run(mac, [{"steps": [{"do": do, "label": "eggs", "what": "word in the list", "at": at([300, 115, 0, 0])}]}, {"finished": True, "say": "x"}]).say("change it")
        assert all(max(abs(a - b) for a, b in zip(c, want)) < 1.5 for c in r.clicks) and r.clicks, do


def test_a_button_is_not_pressed_twice_unless_that_is_meant(mac):
    mac.things = [element({"role": "AXButton", "title": "Confirm", "frame": [400, 400, 100, 40]}, 500)]
    click = {"steps": [{"do": "click", "label": "Confirm", "what": "green button", "at": at([400, 400, 100, 40])}]}
    r = Run(mac, [click, click, {"finished": True}])
    r.display.differ = lambda a, b: False                                    # only a line around it changes
    assert len(r.say("confirm it").clicks) == 1 and "not pressed again" in told(r)["done"][1] and r.ends() == ["done"] and len(r.thought) == 3
    again = {"steps": [{**click["steps"][0], "again": True}]}
    focus = lambda self, session: ("AXButton", None, (400.0, 400.0, 100.0, 40.0))                   # noqa: E731
    for thoughts, clicks, says in (([click, again, {"finished": True}], 2, []),                     # it says that this is what they asked for
                                   ([click, click, click], 1, [S.ONCE]),                            # it still sees nothing: they can tell
                                   ([click, {"steps": [{"do": "press", "keys": "return"}]}, {"finished": True}], 1, [])):        # nor by its key
        mac.events.clear()
        r = Run(mac, thoughts)
        r.display.differ = lambda a, b: False
        r.s.pilot._field = lambda session: focus(None, session)
        r.say("press confirm")
        assert (len(r.clicks), [t for _, t, _ in r.said()], r.ends(), len(r.keys)) == (clicks, says, ["done"], 0)


def test_a_word_just_picked_is_what_the_text_takes_the_place_of(mac, monkeypatch):
    """"Change eggs to oranges" picked the word and then replaced the whole list by "oranges" (25 December, twice)."""
    cmd_a, end = macos.parse_combo("cmd-a"), macos.parse_combo("cmd-down")
    for picked, more, whole in (((3, 4), {"replace": True}, False), ((3, 4), {}, False), ((3, 0), {"replace": True}, True)):
        noting(mac)
        monkeypatch.setattr(macos.MacOps, "selection", lambda self, el: picked)
        r = Run(mac, [{"steps": [{"do": "double_click", "what": "the word name", "at": at(BODY)}, into("name", "title", at=at(BODY), **more)]},
                      {"finished": True, "say": "x"}]).say("change name to title")
        assert (cmd_a in r.keys, end in r.keys, len(r.clicks)) == (whole, False, 2), more      # the double click, and no other
        assert any(e.get("text") == "title" for e in mac.events if isinstance(e, dict)) or "title" in mac.app_elements[500].attrs["AXFocusedUIElement"].attrs["AXValue"]


def test_text_goes_behind_what_is_there_when_nobody_put_the_cursor_anywhere(mac, monkeypatch):
    end = macos.parse_combo("cmd-down")
    for cursor, moves in (((0, 0), True), ((4, 0), False), ((0, 5), False)):
        noting(mac)
        monkeypatch.setattr(macos.MacOps, "selection", lambda self, el: cursor)
        r = Run(mac, [{"steps": [into("the note", " more", at=at(BODY))]}, {"finished": True}]).say("add more")
        assert (end in r.keys) is moves and r.clicks == [], cursor


def test_a_text_is_put_back_where_the_keyboard_is_without_a_place(mac):
    d = noting(mac)
    r = Run(mac, [{"steps": [into("the note", "One.", replace=True)]}, {"steps": [{"do": "put_back", "into": "the note", "at": None}]}, {"finished": True}])
    r.say("write one, no, put it back")
    assert d.went["body"] == NOTE


def test_a_name_that_is_still_being_edited_is_not_finished(mac, monkeypatch):
    """A new folder and a renamed file kept their old names: return was never pressed, and it said it was finished (25 December)."""
    for listed, thoughts, says in ((True, 3, True), (False, 1, False)):
        d = Draft(mac, "subject")
        monkeypatch.setattr(H.Hands, "in_a_list", lambda self, front: listed)
        r = Run(mac, [{"steps": [into("the subject", "Reports")], "finished": True}, {"finished": True}, {"steps": [{"do": "press", "keys": "return"}], "finished": True}])
        r.say("name it Reports")
        assert len(r.thought) == thoughts and ("still being edited" in "".join(told(r)["done"])) is says and r.ends() == ["done"]
        assert (macos.parse_combo("return") in r.keys) is says


def test_a_text_after_a_picked_word_needs_no_field(mac, monkeypatch):
    noting(mac)
    monkeypatch.setattr(macos.MacOps, "selection", lambda self, el: (3, 4))
    r = Run(mac, [{"steps": [{"do": "double_click", "what": "the word name", "at": at(BODY)}, {"do": "type", "text": "title", "at": None}]},
                  {"finished": True, "say": "x"}]).say("change name to title")
    assert "did not say which field" not in "".join(told(r)["done"]) and len(r.clicks) == 2 and [x for x in r.results() if x[1].startswith("Type")][0][0] == "done"


def test_before_it_gives_up_it_may_still_say_that_it_is_finished(mac):
    mac.things = [element({"role": "AXStaticText", "value": "Drafts", "frame": [100, 300, 60, 20]}, 500)]
    look = {"steps": [{"do": "press", "keys": "down"}]}
    r = Run(mac, [look] * 3 + [{"finished": True}])
    r.display.differ = r.display.touched = lambda a, b: False
    r.say("delete the draft")
    assert r.ends() == ["done"] and r.said() == [] and S.ENOUGH in told(r)["done"][-1]


def test_an_icon_missed_by_a_little_is_found_by_what_was_asked_for(mac):
    """The trash icon of a draft was looked for in the text above it, up to eight times (25 December)."""
    text = {"role": "AXTextArea", "description": "Message body", "frame": [500, 300, 560, 290]}
    icon = lambda name, x=1010, w=28: {"role": "AXButton", "title": name, "frame": [x, 600, w, 28]}                    # noqa: E731
    for icons, asked, hit in (([icon("Discard draft")], "delete the draft", True), ([icon("Discard draft")], "remove it", False),
                              ([icon("Archive")], "delete the draft", False), ([icon("Send draft", 970, 90)], "delete the draft", False),       # no icon
                              ([icon("Discard draft"), icon("Keep draft", 970)], "delete the draft", False)):           # which of the two is not known
        mac.events.clear()
        mac.things = [element(t, 500) for t in (text, *icons)]
        page = {"role": "AXWindow", "frame": [0, 100, 1440, 800], "children": [text, *icons]}
        mac.app_elements[500].attrs["AXFocusedWindow"] = element(page, 500)
        r = Run(mac, [{"steps": [{"do": "click", "what": "trash can icon at the bottom right", "at": at([1000, 540, 40, 20])}]}, {"finished": True, "say": "x"}]).say(asked)
        assert (len(r.clicks) == 1 and r.clicks[0][1] > 600) is hit, (icons, asked)
        assert "Discard" not in json.dumps({k: v for k, v in told(r).items() if k != "controls"})         # its name is told in the list alone


def test_a_thing_with_another_name_beside_the_place_is_not_taken_for_the_one_named(mac):
    """"Select All" was looked for right beside the button that closes the window, and that was clicked (25 December)."""
    click = lambda label: {"steps": [{"do": "click", "label": label, "what": "item of the menu", "at": at([385, 410, 10, 10])}]}       # noqa: E731
    for name, label, hit in (("", "Select All", False), ("Close", "Select All", False), ("Select everything", "Select All", True)):
        mac.events.clear()
        button = {"role": "AXButton", "title": name, "frame": [398, 405, 20, 20]}
        mac.things = [element(t, 500) for t in (button, {"role": "AXGroup", "frame": [100, 100, 900, 700]})]
        r = Run(mac, [click(label), {"finished": True, "say": "x"}]).say("select all")
        assert not any(398 <= x <= 418 for x, _ in r.clicks) or hit, name


def test_the_word_it_quotes_is_the_word_that_is_clicked(mac, monkeypatch):
    mac.things = [element({"role": "AXTextArea", "value": "eggs\nbread", "frame": [100, 100, 900, 700]}, 500)]
    monkeypatch.setattr(macos.MacOps, "words_at", lambda self, pid, x, y, said: [(120.0, 130.0, 40.0, 14.0)] if said == "bread" else [])
    for what, y in (("after 'bread', end of the last line", 137), ("the text\u2019s end, it isn't far", 122), ("between 'eggs' and 'bread'", 122)):
        mac.events.clear()
        r = Run(mac, [{"steps": [{"do": "click", "what": what, "at": at([170, 112, 20, 20])}]}, {"finished": True, "say": "x"}]).say("add a line")
        assert len(r.clicks) == 1 and abs(r.clicks[0][1] - y) < 1.5, what


def test_what_the_last_step_opened_can_be_written_into_without_a_place(mac):
    """A new folder's name was ready to be typed, or the app had just come up, and the text was turned down for naming no field."""
    d = Draft(mac)
    fields(mac)

    def opened():
        d.to("body")                                                         # it gets the keyboard a moment after the step
        return {"steps": [{"do": "type", "text": "hello", "at": None}]}
    r = Run(mac, [{"steps": [{"do": "press", "keys": "cmd-n"}]}, opened, {"finished": True}]).say("write hello in a new one")
    assert d.went["body"] == "hello" and "did not say which" not in "".join(told(r)["done"])
    d = Draft(mac, "body")
    r = Run(mac, [{"steps": [{"do": "type", "text": "hello", "at": None}]}, {"finished": True, "say": "x"}]).say("write hello")
    assert d.went["body"] == "" and "did not say which" in told(r)["done"][0]                                 # none of its own steps


def test_what_was_undone_is_not_undone_once_more_unless_that_is_meant(mac):
    """"Undo that" worked, then the model pressed it again and wrote the undone text anew (25 December)."""
    undo = {"steps": [{"do": "press", "keys": "cmd-z"}]}
    more = {"steps": [{"do": "press", "keys": "cmd-z", "again": True}]}
    for thoughts, presses in (([undo, {"finished": True}], 2), ([undo, undo, {"finished": True}], 2), ([undo, undo, undo], 2), ([undo, more, {"finished": True}], 3)):      # (putting it back takes two)
        d = noting(mac)
        r = Run(mac, [{"steps": [into("the note", "done", replace=True)]}, {"finished": True}, *thoughts])
        r.say("replace it with done")
        mac.events.clear()
        d.undoes = False
        r.say("undo that")
        assert d.went["body"] == NOTE and r.keys.count(macos.parse_combo("cmd-z")) == presses and r.ends()[-1] == "done" and r.said() == [], thoughts


def test_a_scroll_needs_no_place_and_a_text_field_that_is_pointed_at_no_name(mac):
    r = Run(mac, [{"steps": [{"do": "scroll", "way": "down", "what": "the page", "at": None}]}, {"finished": True, "say": "x"}]).say("scroll down")
    assert "did not say where" not in "".join(told(r)["done"]) and r.results()[0][0] == "done"
    d = Draft(mac)
    fields(mac)
    Run(mac, [{"steps": [{"do": "type", "text": "hello", "at": at(BODY)}]}, {"finished": True}]).say("write hello in the body")
    assert d.went == {"subject": "", "body": "hello"}


def test_what_bears_another_name_than_the_label_is_not_clicked(mac):
    """It said "Japan", pointed at "France", and France was chosen (25 December)."""
    click = lambda label: {"steps": [{"do": "click", "label": label, "what": "option of the list", "at": at([400, 400, 100, 20])}]}        # noqa: E731
    for role, title, value, label, times, clicks in (
            ("AXMenuItem", "France", None, "Japan", 1, 0), ("AXMenuItem", "France", None, "Japan", 2, 0), ("AXMenuItem", "Japan", None, "Japan", 1, 1),
            ("AXButton", "Close", None, "Dismiss", 1, 0), ("AXButton", "Close", None, "Dismiss", 2, 1),           # its hidden name may be another one
            ("AXButton", "", None, "Dismiss", 1, 1), ("AXPopUpButton", "Country", "Australia", "Australia", 1, 1), ("AXButton", "Reply to Dana", None, "Reply", 1, 1)):
        mac.events.clear()
        mac.things = [element({"role": role, "title": title, "frame": [400, 400, 100, 20], **({"value": value} if value else {})}, 500)]
        r = Run(mac, [click(label)] * times + [{"finished": True, "say": "x"}]).say("take it")
        assert len(r.clicks) == clicks, (role, title, label, times)
        assert "France" not in r.thought[-1][2]


# ---------------------------------------------------------------- the list of buttons and fields

def page(mac, *things, **window):
    """The window in front with these things in it, which also lie where they say."""
    mac.things = [element(t, 500) for t in things]
    mac.app_elements[500].attrs["AXFocusedWindow"] = element({"role": "AXWindow", "title": "Private title", "frame": [0, 100, 1440, 800], "children": list(things), **window}, 500)


def btn(name, x, y, w=100, h=30, role="AXButton", **more):
    return {"role": role, "title": name, "frame": [x, y, w, h], **more}


def test_the_list_holds_buttons_and_fields_and_nothing_that_is_private(mac):
    row = {"role": "AXRow", "frame": [100, 300, 400, 20], "children": [btn("", 100, 300, 300, 20, role="AXTextField", value="salary.xlsx", description="salary.xlsx")]}
    form = {"role": "AXWebArea", "title": "Private page", "frame": [600, 100, 700, 700], "children": [
        {"role": "AXCell", "frame": [600, 300, 400, 30], "children": [btn("Card number", 600, 300, 200, 30, role="AXTextField", value="4111")]},
        {"role": "AXLink", "title": "Private link", "frame": [600, 400, 100, 20]}, {"role": "AXStaticText", "value": "Private text", "frame": [600, 430, 100, 20]},
        btn("Below the fold", 600, 5000), btn("Country", 600, 460, role="AXPopUpButton", value="Private choice")]}
    page(mac, btn("Send", 100, 200), row, form, btn("Private tab", 100, 110, role="AXRadioButton", subrole="AXTabButton"),
         btn("", 10, 110, 16, 16, subrole="AXCloseButton"), btn("Private words", 100, 500, role="AXTextArea", value="Private words"), btn("x" * 90, 100, 600))
    got = macos.MacOps(ax.MacReader()).controls(500, S.EVERYWHERE)
    assert {(c["kind"], c["name"]) for c in got} == {("button", "Send"), ("button", "close this window"), ("field", "Card number"), ("dropdown", "Country"), ("field", ""), ("button", "x" * 59 + "\u2026")}
    r = Run(mac, [{"finished": True, "say": "Hello."}]).say("hello")
    sent = r.thought[-1][2]
    x, y = at([100, 200, 100, 30])
    assert ["Send #1", "button", pytest.approx(x, abs=1), pytest.approx(y, abs=1)] in told(r)["controls"]
    assert not any(w in sent for w in ("Private", "salary", "4111", "Below", "AX"))


def test_a_thing_is_picked_by_its_number(mac):
    page(mac, btn("Send", 100, 200), btn("Discard", 300, 200))
    r = Run(mac, [{"steps": [{"do": "click", "id": "Discard #2", "at": None}]}, {"finished": True}]).say("discard it")
    assert r.clicks == [(350.0, 215.0)] and told(r)["done"][0].startswith("click Discard, button") and r.ends() == ["done"]
    for step, says in (({"do": "click", "id": "Discard #2", "label": "Send"}, S.OTHER_NUMBER.format("Discard")), ({"do": "click", "id": 2}, S.NO_NAME), ({"do": "click", "id": "2"}, S.NO_NAME),
                       ({"do": "click", "id": "Send #9"}, "did not say"), ({"do": "click", "id": True}, "did not say"), ({"do": "click", "id": "Trash"}, "did not say"),
                       ({"do": "type", "id": "Send #1", "text": "hello"}, "no text field")):
        mac.events.clear()
        r = Run(mac, [{"steps": [{"at": None, **step}]}, {"finished": True, "say": "x"}]).say("send it")
        assert r.clicks == [] and says in told(r)["done"][0], step


def test_a_number_one_line_off_is_noticed_by_the_name(mac):
    """Asked to tick "Gift wrap" it gave the number of "Add a note", alone, and called it done (25 December). The name is part of the id since."""
    page(mac, btn("Gift wrap", 100, 200, role="AXCheckBox"), btn("Add a note", 100, 240, role="AXCheckBox"))
    r = Run(mac, [{"steps": [{"do": "click", "id": "Gift wrap #2", "at": None}], "finished": True},
                  {"steps": [{"do": "click", "id": "Gift wrap #1", "at": None}], "finished": True}]).say("tick gift wrap")
    assert r.clicks == [(150.0, 215.0)] and S.OTHER_NUMBER.format("Add a note") in told(r)["done"][0] and r.ends() == ["done"]


def test_a_name_that_is_a_sign_or_a_number_is_told_apart(mac):
    page(mac, btn("+", 100, 200), btn("\u2212", 100, 240), btn("7", 100, 280), btn("", 100, 320))
    for given, y in (("+ #1", 215), ("\u2212 #1", 0), ("7 #3", 295), ("7", 295), ("#4", 335), ("4", 335), ("+ #4", 0), ("\u2212", 255)):
        mac.events.clear()
        r = Run(mac, [{"steps": [{"do": "click", "id": given, "at": None}]}, {"finished": True, "say": "x"}]).say("press it")
        assert [c[1] for c in r.clicks] == ([y] if y else []), given


def test_the_name_beside_a_number():
    listed = [{"name": n} for n in ("Gift wrap", "Add a note", "Reply", "Send reply", "Close", "Close and keep draft", "To", "Row", "", "Save As\u2026")]
    for wrote, name, right in (("Gift wrap", "Gift wrap", True), ("gift wrap checkbox", "Gift wrap", True), ("Gift wrap", "Add a note", False),
                               ("Gift wrap, the one above Add a note", "Add a note", False), ("Gift wrap, the one above Add a note", "Gift wrap", True),
                               ("Send reply", "Reply", False), ("Send reply", "Send reply", True), ("Close and keep draft", "Close", False), ("Close", "Close", True),
                               ("the To field", "To", True), ("To", "Gift wrap", False), ("Row", "Row", True), ("", "Reply", False), ("", "", True),
                               ("the text", "", True), ("Reply", "", False), ("a thing to wrap", "Add a note", False), ("wrap it", "Gift wrap", True), ("Save as", "Save As\u2026", True)):
        assert (S._misnamed(wrote, name, listed) == "") is right, (wrote, name)


def test_of_several_with_one_name_only_the_one_in_the_row_it_means_is_clicked(mac):
    """Each email has a "Delete": the number of another row would delete the wrong one."""
    rows = [t for i, who in enumerate(("Dana Lee", "Chess Club", "Garden Weekly")) for t in
            ({"role": "AXStaticText", "value": who, "frame": [100, 200 + 40 * i, 200, 20]}, btn("Delete", 900, 196 + 40 * i, 28, 28))]
    page(mac, *rows)
    for nr, what, clicks, says in (("Delete #2", "Delete button of the Chess Club row", 1, ""), ("Delete #1", "Delete button of the Chess Club row", 0, S.OTHER_ROW),
                                   ("Delete #3", "row of Chess Club", 0, S.OTHER_ROW),
                                   ("Delete #2", "the row of Chess Club", 1, ""), (2, "the row of Chess Club", 0, S.OTHER_NUMBER.format("Delete")),
                                   (2, None, 0, S.NO_NAME), ("Delete #2", None, 0, S.WHICH), ("Delete #2", "Delete button", 0, S.WHICH), ("Delete", "row of Chess Club", 0, "did not say")):
        mac.events.clear()
        r = Run(mac, [{"steps": [{"do": "click", "id": nr, "at": None, **({"what": what} if what else {})}]}, {"finished": True, "say": "x"}]).say("delete the chess email")
        assert len(r.clicks) == clicks and says in told(r)["done"][0], (nr, what)
        assert "Dana" not in r.thought[-1][2]
    assert r.clicks == [] or abs(r.clicks[0][1] - 250) < 1


def test_a_thing_that_moved_is_found_again_but_never_guessed(mac):
    """The first of three was deleted, so the others moved up: the number of the third would now be the one below it."""
    def after(*things):
        def moved():
            page(mac, *things)
            return {"steps": [{"do": "click", "id": before[0]["title"] + " #1", "what": "in the first row", "at": None}]}
        return moved
    for before, now, clicks in (([btn("Save", 100, 200)], [btn("Save", 100, 260)], [(150.0, 275.0)]), ([btn("Save", 100, 200)], [btn("Close", 100, 200)], []),
                                ([btn("Delete", 900, y) for y in (200, 240, 280)], [btn("Delete", 900, y) for y in (200, 240)], []),
                                ([btn("Save", 100, 200)], [btn("Save", 100, 200), {"role": "AXGroup", "frame": [0, 100, 1440, 800]}], [])):       # something lies over it
        mac.events.clear()
        page(mac, *before)
        r = Run(mac, [after(*now), {"finished": True, "say": "x"}]).say("do it")
        assert r.clicks == clicks and (clicks or told(r)["done"][0].endswith(S.GONE)), now


def test_text_goes_into_the_field_with_that_number_and_a_word_in_a_text_is_found(mac, monkeypatch):
    d = Draft(mac)
    page(mac, btn("Subject", *SUBJECT, role="AXTextField"), btn("Message", *BODY, role="AXTextArea"))
    for says in ({"id": "Message #2"}, {"id": 2, "into": "Message"}, {"id": 2, "what": "Message"}, {"id": "Message"}):  # refused under "what" (26 December)
        d.went.update(body="")
        r = Run(mac, [{"steps": [{"do": "type", **says, "text": "hello", "at": None}]}, {"finished": True}]).say("write hello in the message")
        assert "not done" not in told(r)["done"][0], says
    assert d.went == {"subject": "", "body": "hello"} and r.ends() == ["done"] and "into Message" in told(r)["done"][0]
    for spots, clicks in (([(900.0, 500.0, 40.0, 14.0)], 2), ([(900.0, 500.0, 40.0, 14.0), (900.0, 540.0, 40.0, 14.0)], 0)):
        mac.events.clear()
        monkeypatch.setattr(macos.MacOps, "words_at", lambda self, pid, x, y, said: spots)
        r = Run(mac, [{"steps": [{"do": "double_click", "id": "Message #2", "label": "eggs", "at": None}]}, {"finished": True, "say": "x"}]).say("change eggs")
        assert len(r.clicks) == clicks and all(abs(c[0] - 920) < 1 and abs(c[1] - 507) < 1 for c in r.clicks)


def test_what_is_written_on_a_list_to_choose_from_finds_it():
    country = {**thing("AXPopUpButton", "Country", 500, 560, 120, 30), "value": "Australia"}
    of = lambda label, aim: S.named(f"{label}, the dropdown of the form", [country], aim, None, False, label)       # noqa: E731
    assert of("Australia", (586, 657)) is country and of("Country", (586, 657)) is country and of("Japan", (586, 657)) is None


def test_a_click_beside_an_icon_says_what_is_there(mac):
    for role, says in (("AXTextArea", "inside a text field"), ("AXGroup", "nothing to click at exactly that place")):
        mac.things = [element({"role": role, "frame": [100, 100, 900, 700]}, 500)]
        r = Run(mac, [{"steps": [{"do": "click", "what": "trash icon at the bottom", "at": [500, 500]}]}, {"finished": True, "say": "x"}])
        r.display.differ = lambda a, b: False
        assert says in told(r.say("delete the draft"))["done"][0], role


def test_which_of_several_with_the_same_name():
    of = lambda what, aim: S.named(what, MAILS, aim, None)                   # noqa: E731
    assert of("archive icon on the Garden Weekly newsletter row", (1114, 205))["frame"][1] == 149            # it pointed two lines lower
    assert of("Archive button", (1110, 160))["frame"][1] == 149              # the nearest by far
    assert of("Archive button", (700, 142)) is None and of("Archive button", None) is None                   # it can't be told
    page = [thing("AXStaticText", "Country", 440, 480, 60, 20), thing("AXPopUpButton", "Country", 510, 476, 120, 30)]
    assert S.named("Country dropdown", page, (470, 520), None)["role"] == "AXPopUpButton"                    # not the word beside it


def test_an_app_that_answers_with_what_it_showed_before_is_asked_again(mac, monkeypatch):
    """Brave, right after scrolling: the first answer to what lies at a place was the page, the second the button."""
    button = {"role": "AXButton", "label": "Confirm", "frame": (100.0, 100.0, 90.0, 40.0), "part": ("AXButton", (100.0, 100.0, 90.0, 40.0))}
    page, asked_ = {"role": "AXGroup", "label": "", "frame": (0.0, 0.0, 900.0, 900.0), "part": None}, []
    monkeypatch.setattr(macos.MacOps, "things_around", lambda *a: [thing("AXButton", "Confirm", 100, 100, 90, 40)])
    monkeypatch.setattr(macos.MacOps, "thing_at", lambda self, pid, x, y: asked_.append((x, y)) or (
        button if S.inside(button["frame"], (x, y)) and asked_.count((x, y)) > 1 else page))
    r = Run(mac, [{"steps": [{"do": "click", "what": "Confirm button", "at": [300, 300]}]}, {"finished": True}]).say("confirm it")
    assert r.clicks == [(145.0, 120.0)]


def test_a_click_goes_to_what_bears_the_name_and_only_when_it_can_be_reached(mac):
    rows = {"role": "AXWindow", "title": "Private", "frame": [0, 0, 1440, 900], "children": [
        {"role": "AXTextField", "value": n, "frame": [600, 400 + 24 * i, 120, 18]} for i, n in enumerate(("photo2.txt", "readme.txt"))]}
    mac.app_elements[500].attrs["AXFocusedWindow"] = element(rows, 500)
    step = lambda **k: [{"steps": [{"do": "double_click", "what": "readme.txt file in the list", **k}]}, {"finished": True}]     # noqa: E731
    r = noted(Run(mac, step(at=at([600, 400, 120, 18])))).say("open readme")
    assert {e["pos"] for e in mac.events if "pos" in e} == {(660.0, 433.0)}
    assert [e["by"] for e in r.log if e["event"] == "own"] == ["name"]
    assert "photo2" not in json.dumps([t[2] for t in r.thought])             # what else is there stays on this Mac
    mac.events.clear()
    rows["children"].append({"role": "AXGroup", "frame": [580, 410, 300, 80], "children": [{"role": "AXButton", "title": "OK", "frame": [590, 415, 200, 60]}]})
    mac.app_elements[500].attrs["AXFocusedWindow"] = element(rows, 500)      # something lies over it
    Run(mac, step(at=at([600, 400, 120, 18]))).say("open readme")
    assert (660.0, 433.0) not in {e["pos"] for e in mac.events if "pos" in e}


def test_a_step_without_a_place_is_done_when_only_one_thing_has_that_name(mac):
    mac.app_elements[500].attrs["AXFocusedWindow"] = element({"role": "AXWindow", "frame": [0, 0, 1440, 900], "children": [
        {"role": "AXButton", "title": "Confirm", "frame": [600, 700, 100, 40]}]}, 500)
    for what, clicks in (("green Confirm button", 1), ("green button", 0)):
        mac.events.clear()
        r = Run(mac, [json.dumps({"steps": [{"do": "click", "what": what}]}), {"finished": True, "say": "x"}]).say("confirm")
        assert sum(e.get("mouse") == 1 for e in mac.events) == clicks and ("did not say where" in told(r)["done"][0]) is not bool(clicks)


def test_a_place_written_into_the_words_counts():
    got = S.read_thought(json.dumps({"steps": [
        {"do": "click", "what": "Rename in the menu at [494, 622]"}, {"do": "type", "into": "Subject field [790, 593]", "text": "see [1, 2]"},
        {"do": "drag", "what": "a", "at": [1, 2], "to": "b at [3, 4]"}, {"do": "click", "what": "cell at [5, 6]", "at": [7, 8]}, {"do": "click", "what": "b"}]})).steps
    assert [(s.get("what") or s.get("into"), s.get("aim"), s.get("aim_end")) for s in got] == [
        ("Rename in the menu", [494, 622], None), ("Subject field", [790, 593], None), ("a", [1, 2], [3, 4]), ("cell", [7, 8], None)]
    assert got[1]["text"] == "see [1, 2]"


# ---------------------------------------------------------------- it does what was asked, and nothing else (26 December)

def quitting(mac, *thoughts, **kw):
    """Notes is in front and quits on cmd-q (or its command); then Brave is in front."""
    mac.add_app("Notes", "com.apple.Notes", 700, front=True)
    for pid, name in ((700, "Notes"), (500, "Brave")):
        menus(mac, item(name, item(f"Quit {name}", keys="Q", pid=pid), pid=pid), pid=pid)
    r = Run(mac, thoughts, handoff__thinking="off", **kw)

    def moves(*a, **k):
        if 700 in mac.apps:
            mac.leave(700, 500)
        return True
    r.display.settle = moves
    return r


def test_the_model_is_told_that_the_app_has_quit_and_which_one_is_in_front(mac):
    """It saw the browser behind it, took the quit for failed, and quit the browser too."""
    r = quitting(mac, {"steps": [{"do": "press", "keys": "cmd+q"}]}, {"finished": True}).say("command q")
    assert told(r)["done"] == ["press cmd+q", "Notes has quit. In front now: Brave Browser"] and r.ends() == ["done"]
    assert "in front" not in str(told(r, 0)) and len(r.keys) == 1


@pytest.mark.parametrize("again", [{"do": "press", "keys": "cmd+q"}, {"do": "command", "name": "Brave > Quit Brave"}])
def test_a_second_app_is_not_quit_after_the_one_they_meant(mac, again):
    r = quitting(mac, {"steps": [{"do": "press", "keys": "cmd+q"}]}, {"steps": [again]}, {"finished": True}).say("command q")
    assert len(r.keys) == 1 and mac.performed == [] and S.QUIT_ALREADY in told(r)["done"][-1] and r.ends() == ["done"]
    r = quitting(mac, {"steps": [{"do": "press", "keys": "cmd+q"}]}, {"steps": [again]}, {"steps": [again]}).say("command q")       # it insists
    assert len([k for k in r.keys]) == 2 and mac.performed == [] and r.ends() == ["done"] and r.said() == []


def test_two_apps_are_quit_when_that_was_asked(mac):
    quit_ = {"do": "press", "keys": "cmd+q"}
    r = quitting(mac, {"steps": [quit_]}, {"steps": [{**quit_, "again": True}], "finished": True}).say("quit notes and the browser")
    assert len(r.keys) == 2 and r.ends() == ["done"]
    r = quitting(mac, {"steps": [quit_]}, {"finished": True}, {"steps": [quit_], "finished": True}).say("command q")
    before = len(r.keys)
    r.say("command q")                                                              # the next request is a new one
    assert len(r.keys) == before + 1 and r.ends() == ["done"] * 2


def test_an_app_that_only_came_to_the_front_is_told_too(mac):
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "Notes"}]}, {"finished": True}], handoff__thinking="off").say("open my notes")
    assert told(r)["done"][-1] == "in front now: Notes"
    r = Run(mac, [{"steps": [{"do": "press", "keys": "down"}]}, {"finished": True}], handoff__thinking="off").say("go down")
    assert "in front" not in str(told(r))


def test_what_came_up_by_itself_is_left_alone_and_the_newest_request_wins():
    rules = S.think()
    for said in ("came up by itself is theirs to answer: leave it alone", "leave full screen, just to get ready", "It takes the place of this one"):
        assert said in rules
    assert macos.WINDOW_BUTTONS["AXFullScreenButton"].startswith("full screen") and macos.WINDOW_BUTTONS["AXZoomButton"].startswith("zoom")


def test_a_new_request_takes_the_place_of_the_old_one_also_when_it_came_in_pieces(mac):
    r = Run(mac, handoff__thinking="off")
    r.thoughts = [lambda: (r.speak("open"), r.speak("a new tab"), {"steps": [{"do": "press", "keys": "down"}]})[2],
                  {"finished": True, "later": "open a new tab"}, TAB]
    r.say("double tap again").later()
    assert asked(r) == ["double tap again", "open a new tab"] and [k for k, _ in r.keys] == [macos.KEYCODES["t"]]        # nothing more of the old one
    r = Run(mac, handoff__thinking="off")
    r.thoughts = [lambda: (r.speak("open a new tab"), {"steps": [{"do": "press", "keys": "down"}]})[1],
                  lambda: (r.speak("and go down"), {"finished": True})[1], {"finished": True, "later": "open a new tab"}, TAB, {"steps": [{"do": "press", "keys": "down"}], "finished": True}]
    r.say("double tap again").later()
    assert asked(r) == ["double tap again", "open a new tab"] and told(r)["said_since"] == ["and go down"] and len(r.keys) == 2      # what came after that is done, too
    assert S.put_together("open a new tab", ["the second one", "open", "a new tab", "go on"]) == ["open a new tab", "go on"]
    assert S.put_together("open notes", ["close it", "open notes"]) == ["open notes"] and S.put_together("delete all", ["go on"]) == []


# -- a word that sounds like an app that is open
OPEN = ["Finder", "Brave Browser", "Claude"]


def test_a_word_that_sounds_like_an_open_app_is_also_read_as_its_name():
    read = lambda s: S.heard_as(s, OPEN)                                            # noqa: E731
    assert read("open my work profile in brief") == "open my work profile in Brave" and read("open cloud") == "open Claude"
    for same in ("open brave", "open preview", "close the tab", "click it", "find the folder", "maximize", ""):
        assert read(same) == "", same
    assert S.heard_as("open brief", ["Finder"]) == ""                               # only what is open


def test_the_other_reading_is_told_at_every_place_it_is_heard(mac):
    r = Run(mac, handoff__thinking="off")
    r.thoughts = [lambda: (r.speak("the top bar in brief"), {"steps": [{"do": "press", "keys": "down"}]})[1], {"finished": True}, {"finished": True, "say": "x"}]
    r.say("double tap in brief")
    assert told(r, 0)["also_heard"] == ["double tap in Brave"] and told(r, 1)["said_since"] == ["the top bar in brief (also heard: the top bar in Brave)"]
    assert r.s.story[-1]["also_heard"] == ["double tap in Brave"]                    # and later on, too
    r = Run(mac, [{"finished": True, "say": "x"}]).say("open the page")
    assert "also_heard" not in told(r) and "Brave" not in r.thought[0][2]           # no name is sent for nothing
    r = Run(mac, [{"finished": True, "say": "x"}])
    r.s.on_event(WordEvent(TYPED, "in brief"))
    assert "also_heard" not in told(r)                                              # what is typed is not misheard


def test_an_open_app_goes_before_one_that_is_not(mac):
    apps = [{"name": "Preview", "path": "", "bundle_id": "x.preview"}, {"name": "Brave Browser", "path": "", "bundle_id": "com.brave.Browser"}]
    assert S.app_like("Brief", apps)["name"] == "Preview" and S.app_like("Brief", apps, OPEN)["name"] == "Brave Browser"
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "Brief"}], "finished": True}])
    r.s.pilot.apps = lambda: apps
    r.say("open brief")
    assert mac.opened == ["Brave Browser"] and cards(r) == [] and r.ends() == ["done"]


# -- the Dock and Mission Control lie over every app
def dock_click(mac, what, at_, *more, **kw):
    mac.events.clear()
    r = Run(mac, [{"steps": [{"do": "click", "what": what, "at": at([*at_, 0, 0]), **kw}], "finished": True}, *more, {"finished": True, "say": "x"}])
    return r.say("click the icon")


def test_the_icon_of_the_dock_that_was_named_is_clicked_also_when_the_model_points_beside_it(mac):
    """The browser's icon was refused four times, and the place given was that of another app's icon (26 December)."""
    mac.add_dock("Finder", "Brave Browser", "Maps", "Mail")
    middle, near = (590, 858), lambda r, p: len(r.clicks) == 1 and all(abs(a - b) < 2 for a, b in zip(r.clicks[0], p))
    for place in ((590, 850), (650, 850), (640, 790), (780, 800)):                  # on it, on the next one, above, far along the Dock
        assert near(dock_click(mac, "Brave's lion icon in the Dock, between Finder and the green icon", place), middle), place
    assert near(dock_click(mac, "the first icon", (650, 850), label="Mail"), (710, 858))
    r = dock_click(mac, "the green icon", (650, 850), {"steps": [{"do": "click", "what": "the green icon", "at": at([650, 850, 0, 0])}], "finished": True})
    assert S.OTHER_THING in told(r)["done"][0] and near(r, (650, 850))              # not named: asked once, then it is meant
    r = dock_click(mac, "the icon between Finder and Mail", (650, 850))
    assert r.clicks == [] and S.OTHER_THING in told(r)["done"][0]                   # these two only tell where it is


def test_a_hidden_dock_takes_no_click_and_a_window_above_it_keeps_its_own(mac, monkeypatch):
    ops, bar = window(mac, element({"role": "AXButton", "title": "Brave settings", "frame": [600, 770, 80, 30]}, 500))
    real = ops.thing_at
    monkeypatch.setattr(ops, "thing_at", lambda self, pid, x, y: real(self, pid, x, y) or (bar if pid == 500 else None))
    mac.add_dock("Finder", "Brave Browser")
    assert dock_click(mac, "the Brave settings button", (640, 785)).clicks == [(pytest.approx(640, abs=1), pytest.approx(785, abs=1))]
    mac.add_dock("Finder", "Brave Browser", top=905)
    r = dock_click(mac, "the Brave icon in the Dock", (590, 880))
    assert r.clicks == [] and told(r)["done"][0].endswith(S.BEHIND)


@pytest.mark.parametrize("old", [False, True])
def test_a_window_in_mission_control_is_clicked_at_once_and_hidden_buttons_are_not_offered(mac, monkeypatch, old):
    menus(mac, item("File", item("Close Window")))
    ops, bar = window(mac, element({"role": "AXButton", "title": "Block", "frame": [600, 500, 80, 30]}, 500))
    monkeypatch.setattr(ops, "controls", lambda self, pid, seen: [{"role": "AXButton", "kind": "button", "name": "Block", "frame": (600.0, 500.0, 80.0, 30.0)}])
    r = Run(mac, [{"finished": True, "say": "x"}]).say("what is this")
    assert "controls" in told(r) and "commands" in told(r) and "note" not in told(r)
    mac.add_dock("Finder", "Brave Browser", overview=["Private page", "Secret page"], old=old)
    r = noted(Run(mac, [{"steps": [{"do": "click", "what": "the window at the left", "at": at([250, 300, 0, 0])}], "finished": True}])).say("go to that window")
    assert r.clicks == [(pytest.approx(250, abs=1), pytest.approx(300, abs=1))] and r.ends() == ["done"] and not {"controls", "commands"} & set(told(r)) and told(r)["note"] == S.OVERVIEW
    assert "Private" not in str(r.thought) and [e["overview"] for e in r.log if e["event"] == "reason"] == [True]
    mac.events.clear()
    r = Run(mac, [{"steps": [{"do": "click", "what": "the desktop", "at": at([700, 600, 0, 0])}], "finished": True}]).say("go to the desktop")
    assert len(r.clicks) == 1                                                        # nothing is known of that place: it is not refused
    mac.events.clear()
    r = Run(mac, [{"steps": [into("the name", "Sam", at=at([700, 600, 0, 0]))]}, {"finished": True, "say": "x"}]).say("write Sam")
    assert mac.events == [] and S.COVERED in told(r)["done"][0]


def test_an_app_opened_from_mission_control_is_seen(mac, monkeypatch):
    mac.add_app("Notes", "com.apple.Notes", 700)
    mac.add_dock("Finder", overview=["A page"])
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "Notes"}], "finished": True}]).say("open notes")
    assert [k for k, _ in r.keys] == [macos.KEYCODES["esc"]] and r.ends() == ["done"]
    closing = [True, True, False]
    monkeypatch.setattr(macos.MacOps, "overview", lambda self: closing.pop(0) if closing else False)
    mac.events.clear()
    r = Run(mac, [{"steps": [{"do": "open_app", "name": "Notes"}], "finished": True}]).say("open notes")
    assert r.keys == []                                                              # it went away by itself: no key reaches the app


def test_leaving_mission_control_is_told_and_the_early_question_knows_it_too(mac):
    """"Go back" closed it, and then went back a page in the browser as well (26 December)."""
    mac.add_dock("Finder", overview=["A page"])
    r = Run(mac, [lambda: (mac.add_dock("Finder"), {"steps": [{"do": "press", "keys": "escape"}]})[1], {"finished": True}], handoff__thinking="off").say("go back")
    assert "press escape, and that is all" in told(r, 0)["note"] and "note" not in told(r) and told(r)["done"][-1] == S.LEFT and r.ends() == ["done"]
    mac.add_dock("Finder", overview=["A page"])
    r = Run(mac, [{"finished": True, "say": "x"}, {"finished": True, "say": "x"}])
    r.s.pilot.guess("go back", [], r.s)
    assert r.s.guess.done.wait(2) and told(r, 0)["note"] == S.OVERVIEW               # this pilot has not looked before


# -- the window they meant, and not the next one
SHUT_BUTTON = [306.0, 170.0, 16.0, 16.0]


def windows(mac, *thoughts, stays=False, more=True, **kw):
    """Two windows of one app, one over the other; what closes a window (its red button, cmd-w) closes the one in front."""
    def one(title):
        el = element({"role": "AXWindow", "title": title, "frame": [300.0, 163.0, 1000.0, 661.0], "children": [
            {"role": "AXButton", "subrole": "AXCloseButton", "frame": SHUT_BUTTON}, {"role": "AXButton", "title": "Go", "frame": BUTTON}]}, 500)
        return el
    front, behind = one("Private one"), one("Private two")
    mac.app_elements[500].attrs["AXFocusedWindow"] = front
    menus(mac, item("File", item("Close Window", keys="W", mods=M.SHIFT)))
    r = Run(mac, thoughts, handoff__thinking="off", **kw)
    did = [0]

    def moves(*a, **k):
        events = [e for e in mac.events if isinstance(e, dict) and (e.get("mouse") == 1 or e.get("down"))] + mac.performed
        if len(events) > did[0] and not stays and mac.app_elements[500].attrs.get("AXFocusedWindow") is front:
            front.attrs = {"_dead": True}
            mac.app_elements[500].attrs.pop("AXFocusedWindow")
            if more:
                mac.app_elements[500].attrs["AXFocusedWindow"] = behind
        did[0] = len(events)
        return True
    r.display.settle = moves
    return r


SHUTS = [{"do": "press", "keys": "cmd+w"}, {"do": "command", "name": "File > Close Window"},
         {"do": "click", "what": "the red close button", "at": [round(314 / 1.44), round(178 / 0.9)]}]


def acted(mac, r):
    return len(r.clicks) + len(r.keys) + len(mac.performed)


@pytest.mark.parametrize("first", SHUTS)
@pytest.mark.parametrize("second", SHUTS)
def test_the_next_window_is_not_closed_after_the_one_they_meant(mac, first, second):
    """"Close the browser window" closed two: the second look saw the next window and took the first click for failed."""
    r = windows(mac, {"steps": [first]}, {"steps": [second]}, {"finished": True}).say("close the window")
    assert acted(mac, r) == 1 and r.ends() == ["done"]
    assert told(r, 1)["done"][0].endswith(S.SHUT + S.NEXT_ONE) and S.SHUT_ALREADY in told(r)["done"][-1] and "Private" not in str(r.thought)


def test_more_windows_are_closed_when_that_was_asked_and_tabs_as_ever(mac):
    shut = SHUTS[0]
    r = windows(mac, {"steps": [shut]}, {"steps": [{**shut, "again": True}], "finished": True}).say("close all windows")
    assert len(r.keys) == 2 and r.ends() == ["done"]
    mac.events.clear()
    r = windows(mac, {"steps": [shut]}, {"steps": [shut]}, {"finished": True}, stays=True).say("close two tabs")                    # the window stays
    assert len(r.keys) == 2 and S.SHUT not in str(told(r)["done"])
    mac.events.clear()
    r = windows(mac, {"steps": [shut]}, {"finished": True}, {"steps": [shut], "finished": True}).say("close the window").say("close the window")
    assert len(r.keys) == 2                                                          # the next request is a new one
    mac.events.clear()
    down = {"steps": [{"do": "press", "keys": "down"}]}
    r = windows(mac, down, {"steps": [shut]}, {"finished": True}, {"steps": [shut], "finished": True}, stays=True)
    r.say("go down and close it")
    r.s.pilot.shut = 2                                                               # (as when its second answer did close a window)
    assert r.say("close the window").ends() == ["done"] * 2 and len(r.keys) == 3
    mac.events.clear()
    r = windows(mac, {"steps": [shut, shut], "finished": True}).say("close both windows")
    assert len(r.keys) == 2 and len(r.thought) == 1 and r.ends() == ["done"]         # both in one answer: both are meant


def test_the_last_window_and_a_dialog_that_was_answered(mac):
    r = windows(mac, {"steps": [SHUTS[0]]}, {"finished": True}, more=False).say("close the window")
    assert told(r)["done"][0].endswith(S.SHUT)                                       # there is no other one
    mac.events.clear()
    go = {"do": "click", "what": "the Go button", "at": at(BUTTON)}
    r = windows(mac, {"steps": [go]}, {"steps": [SHUTS[0]], "finished": True}).say("press go and close the window")
    assert len(r.clicks) == 1 and len(r.keys) == 1 and S.SHUT + S.NEXT_ONE in told(r)["done"][0]      # a dialog went: the window is still to be closed


def test_what_the_model_says_of_a_step_does_not_make_it_a_closing_one(mac):
    th = S.read_thought(json.dumps({"steps": [{"do": "click", "what": "x", "at": [1, 1], "closes": True}]}))
    assert "closes" not in th.steps[0]


# -- as large as the screen, without full screen
def test_the_macs_own_window_commands_are_offered_and_no_title_of_a_window(mac):
    def own(mark, name):
        el = item(name)
        el.attrs["AXIdentifier"] = mark
        return el
    menus(mac, item("File", item("New")), item("Window", own("performZoom:", "Zoom"), own("_zoomFill:", "Fill"), own("makeKeyAndOrderFront:", "Secret page"),
                                               item("Another secret"), item("History", item("Third secret"))))
    r = Run(mac, [{"steps": [{"do": "command", "name": "Window > Maximize"}], "finished": True}]).say("maximize the window")
    assert told(r)["commands"] == ["File: New", "Window: Zoom | Maximize"] and "ecret" not in str(r.thought)
    assert mac.performed == [("Fill", "AXPress")] and r.ends() == ["done"]


def test_peek_captures_screen_ahead_without_calling_the_model_and_reuses_it(mac):
    # Case 1: peek during Scribe commit, then EOS arrives before a second PAUSE -> reuses screenshot with 0 wasted model calls
    r = logged(on_button(mac, DOWN))
    r.say("press the down arrow", end=False)
    r.s.on_event(WordEvent(PAUSE, ""))
    assert r.s.guess is not None and r.s.guess.done.wait(5)
    assert r.display.taken == 1 and len(r.thought) == 0
    r.s.on_event(WordEvent(END))
    assert r.display.taken == 1 and len(r.thought) == 1 and guesses(r) == [] and r.keys == [macos.parse_combo("down")]
    # Case 2: peek during Scribe commit, then committed words arrive as PAUSE -> guess reuses peek's screenshot and fires once
    mac.events.clear()
    r2 = logged(on_button(mac, DOWN))
    r2.say("press the down arrow", end=False)
    r2.s.on_event(WordEvent(PAUSE, ""))
    assert r2.s.guess is not None and r2.s.guess.done.wait(5)
    r2.s.on_event(WordEvent(PAUSE, "press the down arrow"))
    assert r2.s.guess is not None and r2.s.guess.done.wait(5)
    r2.s.on_event(WordEvent(END))
    assert r2.display.taken == 1 and len(r2.thought) == 1 and guesses(r2) == [(True, True)]


def test_prior_picture_is_downscaled_for_multi_step_turns(mac):
    from PIL import Image
    rng = np.random.default_rng(7)
    px = rng.integers(0, 256, (831, 1280, 4), dtype=np.uint8)
    full_jpeg, size = PIC.encode(px)
    assert size == (1280, 831)
    pic = PIC.Picture(full_jpeg, size, SCREEN)
    thumb = pic.thumb()
    assert thumb is pic.thumb()                                           # cached
    assert len(thumb) < len(full_jpeg)
    assert Image.open(io.BytesIO(thumb)).size == (640, 416)
    assert PIC.shrink(b"\xff\xd8fake") == b"\xff\xd8fake"                 # non-image test bytes pass through unchanged
    r = Run(mac, [
        {"plan": ["Step 1"], "steps": [{"do": "click", "what": "first"}]},
        {"plan": [], "steps": [], "finished": True},
    ])
    r.display.take = lambda pid=None: pic
    r.say("do two steps")
    assert r.thought[0][3] == full_jpeg
    assert r.thought[1][3] == (thumb, full_jpeg)

