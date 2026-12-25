"""fastcu.ui: the events, how they are worded, what the engine makes of the session's records, and its commands: stop, listen,
confirm. The pages themselves are run in test_pages.py."""
import json
import os
import queue
import re
import threading
import time

import pytest

from fastcu.live import hands as H
from fastcu.live import session as SE
from fastcu.live.speech import END, FORGET, KEEP, STOP, TYPED, WORD, WordEvent
from fastcu.ui import events as E
from fastcu.ui import labels as L
from fastcu.ui.engine import Engine, Translator

HUD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fastcu", "ui", "hud")


class Pilot:
    """Runs what it is given as one action: "ask" asks first, "slow" waits until it is let go."""

    def __init__(self):
        self.done, self.entered, self.release = [], threading.Event(), threading.Event()

    def warm(self):
        pass

    def run(self, said, s):
        s.note("thinking", on=True)
        if "slow" in said:
            self.entered.set()
            assert self.release.wait(10)
        s.note("thinking", on=False)
        plan = H.Plan("app", f"Open {said}", said, said)
        plan.does(self.done.append, said)
        s.note("plan", kind=plan.kind, label=plan.label, rect=None)
        r = H.Result(H.FAILED, said, "no") if "ask" in said and not s.ask("Really?", "I heard “cloud”") else \
            s.hands.execute(plan, dry_run=s.dry_run)
        s.log("result", status=r.status, reason=r.reason)
        return SE.DONE if r.ok else SE.FAILED


def parts(dry_run=False):
    seen = queue.Queue()
    tr = Translator(seen.put, mode="show" if dry_run else "act")
    return SE.Session(Pilot(), H.Hands(object()), out=lambda t: None, dry_run=dry_run, observer=tr), tr, seen


def until(seen, pred, timeout=10.0):
    got, t = [], time.monotonic()
    while time.monotonic() - t < timeout:
        try:
            e = seen.get(timeout=0.1)
        except queue.Empty:
            continue
        E.validate_event(e)
        got.append(e)
        if pred(e):
            return got
    raise AssertionError(f"timed out; got {[x['type'] for x in got]}")


def say(eng, text):
    for w in text.split():
        eng.inbox.put(WordEvent(WORD, w))
    eng.inbox.put(WordEvent(END))


def over(e):
    return e["type"] == "command" and e["phase"] == "end"


# ---------------------------------------------------------------- the events and their words

def test_events_and_commands_are_checked():
    e = E.event("word", 1.234567, i=0, text="open", revised=False)
    assert e == {"v": 1, "type": "word", "t": 1.235, "i": 0, "text": "open", "revised": False} == json.loads(json.dumps(e))
    E.event("reply", 0, kind="answer", text="It is due on 3 March.", sub="")
    E.event("action", 0, id=1, kind="app", label="Open Notes", rect=None, mode="show")
    word = {"v": 1, "type": "word", "t": 0, "i": 0, "text": "x", "revised": False}
    for bad in ({**word, "v": 2}, {"v": 1, "type": "nope", "t": 0}, {k: v for k, v in word.items() if k != "revised"}, {**word, "i": "0"},
                {**word, "i": True}, {"v": 1, "type": "state", "t": 0, "state": "dancing", "prev": None},
                {"v": 1, "type": "reply", "t": 0, "kind": "shout", "text": "", "sub": ""}, {"v": 1, "type": "level", "t": 0, "level": 1.5}):
        with pytest.raises(ValueError):
            E.validate_event(bad)
    with pytest.raises(ValueError):
        E.event("action", 0, id=1, kind="click", label="", rect=[1, 2, 3], mode="act")
    assert E.command("confirm", id=3, answer="no") == {"v": 1, "cmd": "confirm", "id": 3, "answer": "no"}
    E.command("layout", width=460, height=52.5, surfaces=[[0, 0, 460, 52, 26]], visible=True)
    for bad in ({"v": 1, "cmd": "confirm", "id": 1, "answer": "maybe"}, {"v": 1, "cmd": "word", "text": "typed"}, {"cmd": "stop"},
                {"v": 1, "cmd": "layout", "width": 460, "height": 52, "visible": "no"}):
        with pytest.raises(ValueError):
            E.validate_command(bad)


@pytest.mark.parametrize("status, label, reason, says", [
    (H.DONE, "Open Notes", "", "Opened Notes"), (H.DONE, "Volume up", "", "Volume up"), (H.DONE, "Click: Send", "", "Clicked: Send"),
    (H.DRY_RUN, "Open Notes", "", "Would open Notes"), (H.DRY_RUN, "Volume up", "", "Would do: Volume up"),
    (H.FAILED, "Open Notes", "x", "Couldn’t open Notes"),
    (H.FAILED, "Volume up", "x", "Didn’t work: Volume up"), (H.FAILED, "Open Notes", L.STOPPED + "stop", "Stopped, not done: Open Notes")])
def test_how_a_result_is_worded(status, label, reason, says):
    assert L.result_label(status, label, reason) == says


def test_reasons_are_short():
    assert L.short_reason(H.FAILED, "the app did not come to the front; it may be hidden") == "the app did not come to the front"
    assert L.short_reason(H.FAILED, "word " * 40).endswith("…") and len(L.short_reason(H.FAILED, "word " * 40)) <= 61
    assert L.short_reason(H.FAILED, L.STOPPED + "esc esc") == "you stopped it" and L.short_reason(H.DONE, "x") == ""
    assert L.confirm_reason("it was “cloud”") == "It was “cloud”." and L.confirm_reason("") == ""


# ---------------------------------------------------------------- what the engine makes of a session

def run(*lines, dry_run=False, answer=None):
    sess, tr, seen = parts(dry_run)
    eng = Engine(sess, tr)
    eng.start()
    got = []
    for line in lines:
        say(eng, line)
        if answer:
            got += until(seen, lambda e: e["type"] == "confirm")
            time.sleep(0.15)
            assert sess.pilot.done == []                         # nothing confirms on its own
            eng.command(E.command("confirm", id=got[-1]["id"] + 7, answer="yes"))          # an old card's answer counts for nothing
            time.sleep(0.15)
            assert sess.pilot.done == []
            eng.command(E.command("confirm", id=got[-1]["id"], answer=answer))
        got += until(seen, over)
    eng.close()
    return got, sess.pilot.done


def test_a_command_from_its_first_word_to_its_result():
    got, done = run("open notes")
    assert [e["type"] for e in got if e["type"] != "state"] == ["command", "word", "word", "action", "result", "command"]
    assert [e["state"] for e in got if e["type"] == "state"] == ["listening", "thinking", "listening", "acting"][:4] or \
        [e["state"] for e in got if e["type"] == "state"][:2] == ["listening", "thinking"]
    assert got[-1]["utterance"] == "open notes" and done == ["open notes"]
    assert [e["t"] for e in got] == sorted(e["t"] for e in got)


def test_show_me_does_nothing():
    got, done = run("notes", dry_run=True)
    assert done == [] and [(e["status"], e["label"]) for e in got if e["type"] == "result"] == [("dry_run", "Would open notes")]
    assert [e["mode"] for e in got if e["type"] == "action"] == ["show"]


@pytest.mark.parametrize("answer, status", [("yes", "done"), ("no", "failed")])
def test_a_card_waits_for_the_person(answer, status):
    got, done = run("ask", answer=answer)
    assert [(e["what"], e["reason"]) for e in got if e["type"] == "confirm"] == [("Really?", "I heard “cloud”.")]
    assert [e["answer"] for e in got if e["type"] == "confirm_result"] == [answer] and bool(done) == (answer == "yes")
    assert [e["status"] for e in got if e["type"] == "result"] == [status]


def test_a_stop_is_shown_at_once_and_an_answer_that_comes_later_is_not_acted_on():
    sess, tr, seen = parts()
    eng = Engine(sess, tr)
    eng.start()
    say(eng, "slow thing")
    assert sess.pilot.entered.wait(5)
    eng.command(E.command("stop"))
    until(seen, lambda e: e["type"] == "state" and e["state"] == "stopped", timeout=2)           # while the model is still busy
    sess.pilot.release.set()
    got = until(seen, lambda e: over(e) and e["stopped"])
    assert sess.pilot.done == [] and [(e["status"], e["why"]) for e in got if e["type"] == "result"] == [("failed", "you stopped it")]
    say(eng, "notes")                                                                            # the next command acts again
    until(seen, over)
    assert sess.pilot.done == ["notes"]
    eng.close()


def test_a_question_asked_after_a_stop_is_a_no_without_waiting():
    sess, tr, _ = parts()
    eng = Engine(sess, tr)
    eng.gate.close("esc esc")
    t = time.monotonic()
    assert sess.ask("Empty the Trash?", "") is False and time.monotonic() - t < 0.5


def test_what_opendive_says_and_its_question_that_goes_when_it_is_answered():
    seen = []
    tr = Translator(seen.append)
    sess = SE.Session(Pilot(), H.Hands(object()), out=lambda t: None, observer=tr)
    sess.reply(SE.TOLD, "It is due on 3 March.")
    sess.reply(SE.QUESTION, "To whom?")
    sess.note("answered")
    tr.problem("Scribe can't be used.", "Offline.")
    assert [(e["kind"], e["text"], e["sub"]) for e in seen if e["type"] == "reply"] == [
        ("answer", "It is due on 3 March.", ""), ("question", "To whom?", ""), ("question", "", ""),
        ("problem", "Scribe can't be used.", "Offline.")]


def test_the_reasoning_model_at_work():
    seen = []
    tr = Translator(seen.append)
    for rec in ({"phase": "start", "label": "DeepSeek"}, {"phase": "plan", "text": "Opening the email"}, {"phase": "end", "status": "done"}):
        tr({"event": "agent", "label": "", "text": "", "status": None, **rec}, None)
        assert tr.state == ("idle" if rec["phase"] == "end" else "thinking")
    assert [(e["phase"], e["label"], e["text"], e["status"]) for e in seen if e["type"] == "agent"] == [
        ("start", "DeepSeek", "", None), ("plan", "DeepSeek", "Opening the email", None), ("end", "DeepSeek", "", "done")]


def test_the_words_as_they_were_finally_read():
    sess, tr, seen = parts()
    eng = Engine(sess, tr)
    eng.start()
    from fastcu.live.speech import REVISE
    for w in ("book", "granola", "now"):
        eng.inbox.put(WordEvent(WORD, w))
    eng.inbox.put(WordEvent(REVISE, "open granola")), eng.inbox.put(WordEvent(END))
    line = []
    for e in until(seen, over):
        if e["type"] == "word":
            line[e["i"]:e["i"] + 1] = [e["text"]]
    assert line == ["open", "granola", ""] and sess.pilot.done == ["open granola"]
    eng.close()


def test_a_record_that_cannot_be_shown_never_takes_the_session_down():
    seen = []
    Translator(seen.append)({"event": "result", "status": "done"}, None)
    tr = Translator(seen.append)
    tr({"event": "plan"}, None)
    assert [e["where"] for e in seen if e["type"] == "error"] == ["ui:plan"]


# ---------------------------------------------------------------- listening

class Ear:
    """What the engine tells the listener (fastcu.live.voice.Listener)."""

    def __init__(self):
        self.begun = 0

    def begin(self):
        self.begun += 1

    def unhold(self):
        pass


class FakeVoice:
    """Reports a level per block of sound and hears two words (fastcu.live.voice.VoiceSource)."""

    def __init__(self):
        self.audio, self.listener, self.on_level, self.go = type("A", (), {"closed": True, "close": lambda s: None})(), Ear(), None, threading.Event()

    def events(self):
        self.go.wait(5)
        for lv in (0.0, 0.4, 1.7):
            self.on_level(lv)
        yield WordEvent(WORD, "hello")
        yield WordEvent(END)


def test_the_level_and_the_words_come_only_while_listening():
    sess, tr, seen = parts()
    voice = FakeVoice()
    eng = Engine(sess, tr, voice=voice)
    assert voice.listening() is False
    eng.start()
    tr.level(0.9)                                               # not listening: nothing
    eng.command(E.command("ready"))
    assert until(seen, lambda e: e["type"] == "hello")[-1]["voice"] is True
    eng.command(E.command("listen", on=True))
    assert voice.listening() is True
    voice.go.set()
    got = until(seen, lambda e: e["type"] == "word")
    assert [e["level"] for e in got if e["type"] == "level"] == [0.0, 0.4, 1.0]
    eng.close()


def test_when_it_cannot_listen_it_says_so():
    sess, tr, seen = parts()
    off = ["the screen is locked"]
    eng = Engine(sess, tr, voice=FakeVoice(), screen_off=lambda: off[0])
    eng.listen(True)
    e = seen.get(timeout=1)
    assert (e["type"], e["kind"], e["text"], e["sub"]) == ("reply", "problem", "I can't listen now.", "The screen is locked.")
    assert not tr.listening and eng._voice_thread is None         # no microphone, no words, no actions
    off[0] = ""
    eng.listen(True)
    assert tr.listening and eng._voice_thread is not None
    eng.close()
    sess, tr, seen = parts()
    Engine(sess, tr).listen(True)
    assert "no microphone" in seen.get(timeout=1)["text"] and not tr.listening


def drained(eng):
    out = []
    while not eng.inbox.empty():
        e = eng.inbox.get()
        out.append((e.kind, e.text))
    return out


def test_text_mode_keeps_what_is_known_until_stop():
    sess, tr, seen = parts()
    eng = Engine(sess, tr, voice=FakeVoice())
    eng.command(E.command("say", text="too early"))
    eng.listen(True)
    eng.text()                                                    # from talking to typing: the microphone goes off, nothing is forgotten
    assert tr.texting and not tr.listening and drained(eng) == []
    eng.command(E.command("say", text=" open notes\n"))
    eng.command(E.command("say", text="  "))
    assert drained(eng) == [(TYPED, "open notes")]
    for why in ("esc esc", "you took over"):
        eng.stop(why, end=False)
        assert tr.texting and eng.gate.closed and drained(eng) == [(STOP, KEEP)]
    eng.listen(True)                                              # and back to talking
    assert tr.listening and not tr.texting and drained(eng) == []
    eng.stop("esc esc", end=False)                                # while listening it is over, as ever
    assert not tr.listening and drained(eng) == [(FORGET, ""), (STOP, "")]
    eng.text()
    eng.command(E.command("stop"))
    assert not tr.texting and drained(eng) == [(STOP, "")]
    on = [e["on"] for e in list(seen.queue) if e["type"] == "typing"]
    assert on == [True, False, True, False]
    eng.close()


def test_text_mode_needs_no_microphone_and_the_page_is_told_again():
    sess, tr, seen = parts()
    eng = Engine(sess, tr)
    eng.start()
    eng.text()
    eng.command(E.command("ready"))
    assert [e["type"] for e in until(seen, lambda e: e["type"] == "hello" or None)][0] == "typing"
    assert until(seen, lambda e: e["type"] == "typing")[-1]["on"]
    eng.command(E.command("say", text="Notes"))
    got = until(seen, over)
    assert [e["phase"] for e in got if e["type"] == "command"] == ["start", "end"] and sess.pilot.done == ["Notes"]
    assert not any(e["type"] == "word" for e in got) and [e["asked"] for e in sess.story] == ["Notes"]
    eng.close()


def test_the_microphone_is_open_only_while_listening():
    sess, tr, _ = parts()

    pause = threading.Event()

    class Audio:                                   # a microphone: blocks until closed
        def __init__(self):
            self.closed, self.opened = False, 0

        def close(self):
            self.closed = True

    class Voice:
        def __init__(self):
            self.audio, self.listener, self.open_now = Audio(), Ear(), False

        def events(self):
            self.audio.opened += 1
            self.open_now = True
            try:
                while not self.audio.closed:
                    pause.wait(0.01)
                    yield from ()
            finally:
                self.open_now = False
            return
            yield
    v = Voice()
    eng = Engine(sess, tr, voice=v)

    def until(f):
        for _ in range(200):
            if f():
                return True
            pause.wait(0.01)
        return False
    eng.listen(True)
    assert until(lambda: v.open_now)
    eng.listen(False)
    assert until(lambda: not v.open_now) and until(lambda: not eng._voice_thread.is_alive())   # closed
    assert eng.inbox.get_nowait().kind == FORGET                                      # and what was asked is over
    eng.listen(True)
    assert until(lambda: v.open_now) and v.audio.opened == 2                          # and opened again
    eng.listen(False)
    assert until(lambda: not v.open_now)
    eng.close()


def test_a_flushing_stop_lets_the_last_words_through_before_listening_goes_off():
    """The hold keys let go (fastcu.ui.mac.HoldToTalk): the command ends there. The words the recogniser still
    held come through, then the end, then listening goes off; a plain listen(False) drops them."""
    sess, tr, _ = parts()
    pause = threading.Event()

    class Audio:
        closed = False

        def close(self):
            self.closed = True

    class Voice:                                   # holds its last word until the microphone closes
        def __init__(self):
            self.audio, self.listener, self.said = Audio(), Ear(), False

        def events(self):
            if not self.said:
                self.said = True
                yield WordEvent(WORD, "open")
            while not self.audio.closed:
                pause.wait(0.01)
            yield WordEvent(WORD, "notes")
            yield WordEvent(END)
    v = Voice()
    eng = Engine(sess, tr, voice=v)
    got = []
    put = eng.inbox.put
    eng.inbox.put = lambda e: (got.append(e), put(e))

    def until(f):
        for _ in range(300):
            if f():
                return True
            pause.wait(0.01)
        return False
    eng.listen(True)
    assert until(lambda: [e.text for e in got if e.kind == WORD] == ["open"])
    eng.listen(False, flush=True, tail_s=0.05)
    assert tr.listening and not v.audio.closed                         # the tail: still open
    assert until(lambda: not tr.listening)
    assert [(e.kind, e.text) for e in got] == [(WORD, "open"), (WORD, "notes"), (END, "")] or \
        [(e.kind, e.text or "") for e in got] == [(WORD, "open"), (WORD, "notes"), (END, "")]
    # pressed again inside the tail: listening simply goes on
    v.said, v.audio.closed = True, False
    got.clear()
    eng.listen(True)
    assert until(lambda: eng._voice_thread.is_alive())
    eng.listen(False, flush=True, tail_s=0.2)
    eng.listen(True)
    pause.wait(0.4)
    assert tr.listening and not v.audio.closed and got == []
    # a plain stop drops what was held
    eng.listen(False)
    assert until(lambda: not eng._voice_thread.is_alive())
    assert not tr.listening and [e for e in got if e.kind == WORD] == []
    eng.close()


def test_the_microphone_opens_when_the_hold_keys_go_down_and_nothing_is_heard_until_the_hold():
    """The microphone takes about 0.2 s to open: it opens while the hold waits to see whether a shortcut
    follows (prime), nothing it hears is passed on, and a shortcut closes it again (unprime) with nothing kept."""
    sess, tr, _ = parts()
    pause = threading.Event()

    class Audio:
        closed = True

        def close(self):
            self.closed = True

    class Voice:
        def __init__(self):
            self.audio, self.listener, self.opened, self.said = Audio(), Ear(), 0, []

        def events(self):
            self.opened += 1
            k = 0
            while not self.audio.closed:
                if k < len(self.said):
                    yield WordEvent(WORD, self.said[k])
                    k += 1
                pause.wait(0.005)
            yield WordEvent(END)
    v = Voice()
    eng = Engine(sess, tr, voice=v)
    got = []
    put = eng.inbox.put
    eng.inbox.put = lambda e: (got.append(e), put(e))

    def until(f):
        for _ in range(400):
            if f():
                return True
            pause.wait(0.005)
        return False
    # the keys go down: the microphone opens, listening is still off, the listener was not told to start
    eng.prime()
    assert until(lambda: v.opened == 1) and not tr.listening and v.listener.begun == 0 and not v.audio.closed
    eng.prime()                                    # again: nothing more
    v.said.append("early")                         # heard before the hold began: dropped
    pause.wait(0.03)
    assert got == []
    # it is a hold: the same opening goes on, and what is heard from now on comes through
    eng.listen(True, held=True)
    assert tr.listening and v.listener.begun == 1 and v.opened == 1
    v.said.append("open")
    assert until(lambda: [e.text for e in got if e.kind == WORD] == ["open"])
    eng.unprime()                                  # too late to matter: the hold has it
    assert tr.listening and not v.audio.closed
    eng.listen(False, flush=True)
    assert until(lambda: not tr.listening) and until(lambda: not eng._voice_thread.is_alive())
    # the keys go down and a shortcut follows: the microphone closes again, nothing was heard or kept
    n = len(got)
    v.said = []
    eng.prime()
    assert until(lambda: v.opened == 2)
    v.said.append("noise")
    pause.wait(0.03)
    eng.unprime()
    assert v.audio.closed and not tr.listening
    assert until(lambda: not eng._voice_thread.is_alive()) and len(got) == n
    eng.close()


def test_a_hold_right_after_a_release_is_not_lost_and_a_hold_starts_on_the_first_block():
    """The microphone was still closing when the next hold began: the voice thread opens it again itself."""
    sess, tr, _ = parts()
    pause = threading.Event()
    slow = threading.Event()                       # closing the microphone takes a while

    class Audio:
        closed = False

        def close(self):
            self.closed = True

    class Voice:
        def __init__(self):
            self.audio, self.listener, self.opened = Audio(), Ear(), 0

        def events(self):
            self.opened += 1
            n = self.opened
            yield WordEvent(WORD, f"word{n}")
            while not self.audio.closed:
                pause.wait(0.005)
            slow.wait(0.3)                         # ... longer than the next hold waits
            yield WordEvent(END)
    v = Voice()
    eng = Engine(sess, tr, voice=v)
    got = []
    put = eng.inbox.put
    eng.inbox.put = lambda e: (got.append(e), put(e))

    def until(f):
        for _ in range(400):
            if f():
                return True
            pause.wait(0.005)
        return False
    eng.listen(True, held=True)
    assert v.listener.begun == 1
    assert until(lambda: len(got) == 1)
    eng.listen(False, flush=True)                  # let go ...
    eng.listen(True, held=True)                    # ... and held again at once: returns without waiting
    assert tr.listening and v.listener.begun == 2
    assert until(lambda: v.opened == 2) and until(lambda: [e.text for e in got if e.kind == WORD] == ["word1", "word2"])
    # the close of the first opening clears the listener's hold (Listener.close): the reopening sets it again,
    # or a pause would end the second command
    assert v.listener.begun == 3
    assert tr.listening
    eng.listen(False, flush=True)
    assert until(lambda: not tr.listening) and until(lambda: not eng._voice_thread.is_alive())
    assert [e.kind for e in got].count(END) == 2   # each command got its end
    eng.close()


# ---------------------------------------------------------------- the start options and the pages' files

def test_how_the_app_is_started(monkeypatch):
    import opendive.__main__ as M
    from fastcu import settings as S
    from fastcu.live import __main__ as cli
    seen = []
    ap = cli.build_parser()
    d = S.load(None, env={"FASTCU_SETTINGS": "/nonexistent/s.toml"}).values
    assert cli.shortcuts(ap.parse_args(["--ui"]), d) == {"shortcut": "ctrl-opt-space", "hold": "ctrl-opt", "text": "ctrl-opt-t"}
    assert cli.shortcuts(ap.parse_args(["--ui", "--ui-hold", "none"]), d)["hold"] == ""
    assert cli.shortcuts(ap.parse_args(["--ui", "--ui-shortcut", "cmd-shift-l"]), d)["shortcut"] == "cmd-shift-l"
    monkeypatch.setattr(M, "main", lambda argv, **kw: seen.append(argv) or 0)
    assert M.run([]) == 0 and M.run(["--no-voice"]) == 0
    assert "--ui" in seen[0] and "--voice" in seen[0] and "--ui" in seen[1] and "--voice" not in seen[1]


def test_the_pages_load_nothing_from_elsewhere():
    for name in ("index.html", "ring.html"):
        html = open(os.path.join(HUD, name), encoding="utf-8").read()
        assert "connect-src 'none'" in html and "style-src 'self'" in html and "<style" not in html and " style=" not in html
        for f in re.findall(r'(?:src|href)="([^"]+)"', html):
            assert os.path.isfile(os.path.join(HUD, f)), f
