"""fastcu.live.session, words, speech and trace: how what is said becomes commands. The Pilot is a list that notes them."""
import json
import os
import queue
import time

import pytest

from fastcu.live import session as SE
from fastcu.live import trace as TR
from fastcu.live import words as W
from fastcu.live.speech import BROKEN, END, KEEP, PAUSE, REVISE, STOP, TYPED, WORD, LineSource, WordEvent


class Pilot:
    def __init__(self, *ends):
        self.ran, self.ends, self.warmed, self.guessed = [], list(ends), 0, []

    def warm(self):
        self.warmed += 1

    def guess(self, said, also, session):
        self.guessed.append((said, also))

    def run(self, said, session, whole=False):
        self.ran.append(said)
        return self.ends.pop(0) if self.ends else SE.DONE


def session(*ends, **kw):
    s = SE.Session(Pilot(*ends), None, out=lambda t: None, observer=lambda r, s: seen.append(r), **kw)
    seen = s.seen = []
    return s


def say(s, *lines):
    for line in lines:
        for w in line.split():
            s.on_event(WordEvent(WORD, w))
        s.on_event(WordEvent(END))
    return s.pilot.ran


def test_a_command_is_everything_up_to_the_pause():
    s = session()
    s.run(LineSource(["open notes\n", "\n", "ah great, close it\n"]))
    assert s.pilot.ran == ["open notes", "close it"] and s.pilot.warmed == 2 and [e["asked"] for e in s.story] == ["open notes", "close it"]


@pytest.mark.parametrize("said, runs", [
    ("stop", []), ("open notes stop", []), ("stop the music", ["stop the music"]), ("stop stop", []), ("um okay", []), ("k", []),
    ("go up", ["go up"]), ("okay so open notes", ["open notes"])])
def test_stop_and_noise(said, runs):
    assert say(session(), said) == runs


@pytest.mark.parametrize("words, draft, guessed", [
    ("open", "open notes", [("open notes", [])]), ("ah open", "ah open notes", [("open notes", [])]), ("", "um okay", []), ("", "", []),
    ("open", "open notes stop", []), ("stop", "stop the music", []), ("open nodes", "open notes now", [("open notes now", ["open nodes now"])])])
def test_a_short_pause_asks_ahead_for_what_the_command_would_be(words, draft, guessed):
    s = session()
    for w in words.split():
        s.on_event(WordEvent(WORD, w))
    s.on_event(WordEvent(PAUSE, draft))
    assert s.pilot.guessed == guessed and s.pilot.ran == []


def test_a_short_pause_in_the_rest_of_a_half_sentence_counts_all_of_it_and_none_does_during_a_task():
    s = session(SE.UNFINISHED)
    say(s, "press the")
    s.on_event(WordEvent(WORD, "down"))
    s.on_event(WordEvent(PAUSE, "down arrow"))
    assert s.pilot.guessed == [("press the down arrow", [])]
    s = session()
    h = SE.Heard(s)
    for ev in (WordEvent(WORD, "wait"), WordEvent(PAUSE, "wait a bit"), WordEvent(WORD, "please"), WordEvent(END)):
        s.events.put(ev)
    assert h.take() == ["wait please"] and s.pilot.guessed == []
    s.events.put(WordEvent(WORD, "and"))
    s.events.put(WordEvent(PAUSE, "and then"))
    h.take(), h.close()
    assert [e.kind for e in s.deferred] == [WORD]
    s.deferred.clear()
    for ev in (WordEvent(PAUSE, "yes"), WordEvent(WORD, "confirm", time.monotonic() + 2), WordEvent(PAUSE, "confirm"), WordEvent(END)):
        s.events.put(ev)
    assert s.confirm("Really?") and s.pilot.guessed == [] and s.deferred == []


def test_a_stop_drops_what_was_said_so_far():
    s = session()
    s.on_event(WordEvent(WORD, "delete"))
    s.on_event(WordEvent(STOP))
    assert say(s, "open notes") == ["open notes"] and [r["event"] for r in s.seen].count("stop") == 1


def test_the_final_reading_replaces_the_words():
    s = session()
    for ev in (WordEvent(WORD, "book"), WordEvent(WORD, "granola"), WordEvent(REVISE, "open granola"), WordEvent(END)):
        s.on_event(ev)
    assert s.pilot.ran == ["open granola"]


def test_words_of_a_failed_speech_model_are_no_command():
    s = session()
    s.on_event(WordEvent(WORD, "delete"))
    s.on_event(WordEvent(END, BROKEN))
    assert say(s, "open notes") == ["open notes"]


def test_half_a_sentence_waits_for_the_rest_and_is_said_when_none_comes(monkeypatch):
    monkeypatch.setattr(SE, "HOLD_S", 0.03)
    s = session(SE.UNFINISHED)
    assert say(s, "open the", "second email") == ["open the", "open the second email"]
    s = session(SE.UNFINISHED, SE.UNFINISHED)
    say(s, "open the")
    s.on_event(s.events.get(timeout=2))
    assert [(r["kind"], r["text"]) for r in s.seen if r["event"] == "reply"] == [("problem", "“open the” didn't sound finished.")]
    assert s.words == [] and s.story == [{"overheard": "open the"}]
    s = session(*[SE.UNFINISHED] * 9)                                                # not for ever
    say(s, *["and the"] * (SE.HOLDS + 1))
    assert len(s.pilot.ran) == SE.HOLDS + 1 and s.words == []


def test_what_was_asked_is_kept_until_listening_stops():
    s = session(*[SE.DONE] * 9)
    say(s, "open notes", "new tab")
    say(s, "stop")                                                                  # said: listening goes on
    assert [e["asked"] for e in s.story] == ["open notes", "new tab"]
    say(s, "delete the stop")                                                       # what was said before a "stop" is known too
    assert s.story[-1] == {"asked": "delete the", "done": ["the person said stop before anything was done"]}
    say(s, "open mail")
    s.on_event(WordEvent(STOP))
    assert s.story == [] and s.did == [] and s.also == []


def test_what_is_typed_is_one_request_word_for_word():
    s = session(SE.DONE, SE.DONE, SE.FAILED)
    text = "write:\n  a  b\n\nstop here"
    for t in (text, "ok", "k"):                                                     # no pause, filler or noise in it
        s.on_event(WordEvent(TYPED, t))
    assert s.pilot.ran == [text, "ok", "k"] and s.story[0] == {"asked": text, "typed": True, "done": ["nothing was done"]}
    s.on_event(WordEvent(TYPED, "Stop."))
    assert len(s.pilot.ran) == 3 and len(s.story) == 3 and [r["event"] for r in s.seen].count("stop") == 1
    s.on_event(WordEvent(STOP, KEEP))                                               # Escape twice: the task ends, nothing is forgotten
    assert len(s.story) == 3
    say(s, "open notes")
    assert "typed" not in s.story[-1]                                               # talking goes on from what was typed
    s.on_event(WordEvent(STOP))
    assert s.story == []


def test_half_a_sentence_is_kept_when_the_rest_is_typed():
    s = session(SE.UNFINISHED)
    say(s, "send it to")
    s.on_event(WordEvent(TYPED, "send it to Sam"))
    assert s.pilot.ran == ["send it to", "send it to Sam"] and s.story[0] == {"overheard": "send it to"}


def test_what_is_typed_during_a_task_or_to_a_card():
    s = session()
    s.events.put(WordEvent(TYPED, "ok,  the\nblue one"))
    h = SE.Heard(s)
    h.unused = h.take()
    assert h.unused == ["ok,  the\nblue one"]
    h.close()
    assert [(e.kind, e.text) for e in s.deferred] == [(TYPED, "ok,  the\nblue one")]
    s.deferred.clear()
    s.events.put(WordEvent(TYPED, "stop"))
    assert h.take() == [] and h.stopped
    for text, yes in (("yes", True), ("no", False)):
        s.events.put(WordEvent(TYPED, text, time.monotonic() + 5))
        assert s.ask("Really?", "x") is yes and s.deferred == []
    s.events.put(WordEvent(TYPED, "yes"))                                            # sent before the question could be read
    assert not s.confirm("Really?", wait=0.2) and [e.text for e in s.deferred] == ["yes"]


def test_a_stop_during_a_task_is_seen_and_kept_for_after_it():
    s = session(SE.DONE)
    s.events.put(WordEvent(STOP))
    h = SE.Heard(s)
    assert h.take() == [] and h.stopped
    h.unused = []
    h.close()
    assert [e.kind for e in s.deferred] == [STOP]


def test_a_very_long_session_keeps_the_newest():
    s = session()
    for i in range(100):
        s.did = ["type " + "x" * 1500]
        s.remember(f"command {i}")
    assert s.story[-1]["asked"] == "command 99" and 25 <= len(s.story) <= 40
    s.did = ["x" * (SE.STORY_MAX + 1)]
    s.remember("huge")
    assert [e["asked"] for e in s.story] == ["huge"]


def test_everything_that_is_heard_is_kept_with_both_its_readings():
    s = session(SE.DONE, SE.IGNORED, SE.DONE)
    say(s, "open notes", "we eat at seven", "hmm")
    assert s.story == [{"asked": "open notes", "done": ["nothing was done"]}, {"overheard": "we eat at seven"}]
    for ev in (WordEvent(WORD, "open"), WordEvent(WORD, "male"), WordEvent(REVISE, "open mail"), WordEvent(END)):
        s.on_event(ev)
    assert s.story[-1] == {"asked": "open mail", "also_heard": ["open male"], "done": ["nothing was done"]} and s.also == []


def test_both_readings_across_a_pause():
    s = session(SE.UNFINISHED, SE.DONE)
    for ev in (WordEvent(WORD, "open"), WordEvent(WORD, "de"), WordEvent(REVISE, "open the"), WordEvent(END),
               WordEvent(WORD, "note"), WordEvent(REVISE, "notes"), WordEvent(END)):
        s.on_event(ev)
    assert s.pilot.ran == ["open the", "open the notes"] and s.story[-1]["also_heard"] == ["open de", "note"]


@pytest.mark.parametrize("said, answer", [
    ("yes", True), ("yes please", True), ("do it", True), ("go ahead", True), ("yeah", None), ("okay", None), ("no", False),
    ("okay no", False), ("don't", False), ("yes but later", None), ("what is that", None), ("", None)])
def test_only_a_clear_yes_is_one(said, answer):
    assert SE.yes_or_no(said.split()) is answer


@pytest.mark.parametrize("said, typed", [
    ("a l d e n", "alden"), ("A L D E N", "ALDEN"), ("j p", "jp"), ("a l d e n six six", "alden66"), ("a b c 123", "abc123"),
    ("a l d e n six six b", "alden66b"), ("my name is a l d e n thanks", "my name is alden thanks"),
    ("a b c one of them", "abc one of them"), ("plan b", "plan b"), ("what i a said", "what i a said"), ("a", "a"), ("", ""),
    ("i have six six", "i have six six"), ("the quick brown fox", "the quick brown fox")])
def test_letters_said_one_by_one_are_one_word(said, typed):
    assert W.join_spelled(said) == typed


def test_lines_can_be_paced_like_speech():
    slept = []
    evs = list(LineSource(["open notes"], wps=4, eos_s=0.5, sleep=slept.append).events())
    assert [(e.kind, e.text) for e in evs] == [(WORD, "open"), (WORD, "notes"), (END, "")] and slept == [0.25, 0.25, 0.5]


def test_the_log_stays_here_and_old_ones_go(tmp_path):
    folder = tmp_path / "t"
    TR.Trace(str(folder)).log("word", word="open")
    (new,) = folder.glob("session-*.jsonl")
    assert json.loads(new.read_text())["word"] == "open" and "*" in (folder / ".gitignore").read_text()
    old, other = folder / "session-20200101-000000.jsonl", folder / "notes.txt"
    for f in (old, other):
        f.write_text("x")
        os.utime(f, (time.time() - 30 * 86400,) * 2)
    TR.Trace(str(folder))
    assert not old.exists() and other.exists() and new.exists()                       # only its own logs, only old ones
    assert TR.Trace(None).path is None


def test_a_source_that_breaks_ends_the_session():
    class Bad:
        def events(self):
            yield WordEvent(WORD, "open")
            raise queue.Empty
    s = session()
    import threading
    hook, threading.excepthook = threading.excepthook, lambda a: None
    try:
        s.run(Bad())
    finally:
        threading.excepthook = hook
    assert s.eof and s.pilot.ran == []
