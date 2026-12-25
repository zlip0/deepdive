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
from fastcu.live.speech import BROKEN, END, REVISE, STOP, TYPED, WORD, WordEvent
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

    def model(self, system, user, image=None):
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
        """What OpenDive said, in its bubble: (kind, text, sub)."""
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
        mac.opened.clear()
        mac.launchable["Claude"] = ("x.claude", 800)
        r = Run(mac, [{"steps": [{"do": "open_app", "name": "cloud"}], "finished": True}, {"finished": True, "say": "x"}], engine=True)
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
    """Asked to open these apps, one request each."""
    mac.opened.clear()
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
    assert len(S.think()) < 4000 and len(S.think(True)) < 5300                                                              # short on purpose: every word costs time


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
        {"finished": True}]).say("open wikipedia and find something")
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
    assert len(r.thought) == 4 and r.ends() == ["failed"] and "nothing changed on the screen" in r.said()[0][1]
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
    assert r.ends() == ["failed"] and r.said() == [("problem", "I went in circles and stopped: click the cross, look 2", "")] and len(r.clicks) == 2   # not a third time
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
    r = Run(mac, [{"steps": steps}, {"finished": True}])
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


def test_what_lies_at_a_point_is_never_looked_up_in_opendive_itself(mac):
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
    assert r.keys == [macos.parse_combo("cmd-z")]                            # nothing of OpenDive's is left: the app's own undo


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
            [{"steps": [{"do": "click", "what": "the end of the line", "at": at(BODY)}, dict(step)]}, {"finished": True}]).say("go on below")
    assert (end in r.keys) is moves and (not moves or r.keys[0] == end)
    mac.events.clear()
    r = Run(mac, [{"steps": [dict(step)]}, {"finished": True}]).say("go on")
    assert end not in r.keys                                                 # no click: the person's own place in the text is kept


def test_a_field_must_be_named_and_seen_or_nothing_is_typed(mac):
    d = Draft(mac, "subject")
    r = Run(mac,
            [{"steps": [{"do": "type", "text": "hello"}]}, {"steps": [into("the body", "hello", at=[2000, 5])]}, {"finished": True, "say": "x"}]).say("write it")
    assert list(d) == [] and "did not say which field" in told(r)["done"][0] and "did not say where" in told(r)["done"][1]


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
    """Two displays; the front app's window is on the second; OpenDive's capsule is above it."""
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


def test_the_picture_is_the_display_in_use_without_opendives_own_windows():
    import os
    px = np.zeros((1800, 2880, 4), np.uint8)
    q = Quartz(os.getpid())
    d = PIC.Display(q)
    d._pixels = lambda image: px
    shot = d.take(42)
    assert q.asked == [((1440.0, 0.0, 1440.0, 900.0), [2, 3])] and shot.frame == (1440.0, 0.0, 1440.0, 900.0)
    from PIL import Image
    assert Image.open(io.BytesIO(shot.jpeg)).size == (1568, 980)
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
    assert r.thought[0][1] == S.think(True) and r.thought[0][3] == SHOT.jpeg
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


def test_whoever_holds_the_talk_keys_is_not_asked_whether_it_was_meant(mac, monkeypatch):
    monkeypatch.setattr(S, "REPLY_S", 0.05)
    r = on_button(mac, {"ask": "What should I type?"})
    r.s.held_listen = True
    r.say("type")
    assert r.thought[0][1] == S.think() and r.said()[0][1] == "What should I type?"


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
    assert len(sent) == 1 and sent[0]["reasoning"] == {"effort": "low"} and [e["key"] for e in mac.events if e.get("down")] == [17]


def test_nothing_starts_without_accessibility(mac, capsys):
    from fastcu.live import __main__ as cli
    mac.trusted = False
    assert cli.main(["--no-trace"]) == cli.EXIT_ACCESSIBILITY and cli.NEEDS_ACCESSIBILITY in capsys.readouterr().err


def test_no_model_library_is_needed():
    """Nothing here runs a model: starting must not import one."""
    import subprocess
    import sys
    code = ("import sys, fastcu.live.__main__, fastcu.live.sight, fastcu.live.scribe, fastcu.ui.engine, fastcu.ui.prefs, opendive.app\n"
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
    assert M.shortcut({"AXMenuItemCmdChar": "S", "AXMenuItemCmdModifiers": 4}) == "cmd-ctrl-s" and M.shortcut({"AXMenuItemCmdChar": "F", "AXMenuItemCmdModifiers": 8}) == "f"
    assert M.shortcut({"AXMenuItemCmdChar": "\uf700", "AXMenuItemCmdModifiers": 0}) == M.shortcut({}) == ""
