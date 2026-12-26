"""Where the words come from. The session reads WordEvents from a source:

    word    a word, in order, each once
    revise  voice, right before `end`: the utterance as it was finally read
    pause   voice, a short pause before that: all that was said in this breath so far, as it is read now. It may go on
    end     a pause. BROKEN: the speech model failed during it, its words are not a command
    stop    drop everything at once, and forget what was asked and done so far (KEEP: do not forget it)
    answer  a click on a question's own button: "yes" | "no"
    typed   text mode: a whole request, written instead of said
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Protocol

WORD, END, STOP, TYPED = "word", "end", "stop", "typed"
KEEP = "keep"         # the text of a `stop`: what was asked and done so far stays known
PAUSE = "pause"       # voice: the person may have finished (text: the words of this breath so far)
BROKEN = "broken"     # the text of an `end`: the speech model failed during this utterance, its words are not a command
ANSWER = "answer"     # a click on the question's own button: "yes" | "no" (text)
REVISE = "revise"     # voice, right before `end`: the command's words as the recogniser finally read them (text)


@dataclass
class WordEvent:
    kind: str                     # word | pause | end | stop | revise | answer | typed
    text: str = ""
    t: float = field(default_factory=time.monotonic)


class SpeechSource(Protocol):
    def events(self) -> Iterator[WordEvent]: ...


class LineSource:
    """Whole lines (piped input, tests): each line is fed word by word, then `end`.
    `wps` > 0 paces the words like speech (words per second; end of speech `eos_s` after the last
    word), so a piped list of commands exercises the timing of the live loop."""

    def __init__(self, lines: Iterable[str], wps: float = 0.0, eos_s: float = 0.5, sleep=time.sleep):
        self.lines, self.wps, self.eos_s, self.sleep = lines, wps, eos_s, sleep

    def events(self) -> Iterator[WordEvent]:
        for line in self.lines:
            line = line.rstrip("\n")
            if line.strip() == "":
                continue
            for w in line.split():
                if self.wps > 0:
                    self.sleep(1.0 / self.wps)
                yield WordEvent(WORD, w)
            if self.wps > 0:
                self.sleep(self.eos_s)
            yield WordEvent(END)
