"""The person's own text: what a field held before OpenDive changed it, so that it can be put back word for word.

In memory only and forgotten when listening stops. It is never sent to a model, logged or written to disk: the reasoning
model can only ask for it to be put back.
"""
from __future__ import annotations

from dataclasses import dataclass

MOST, LONGEST = 40, 400_000               # changes kept; a longer text (characters) is not


@dataclass
class Kept:
    el: object                            # the field
    before: str                           # its text before the first change of this request
    after: str                            # and after the last one
    request: int


def plain(text: str) -> str:
    """A text without what apps tell differently: line breaks at its end, spaces that don't break."""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\xa0", " ").replace("\u200b", "").rstrip()


def exact(a, b) -> bool:
    return isinstance(a, str) and isinstance(b, str) and plain(a) == plain(b)


def alike(a, b) -> bool:
    """The same words: a web page can tell its line breaks in more than one way."""
    return isinstance(a, str) and isinstance(b, str) and "".join(plain(a).split()) == "".join(plain(b).split())


class Texts:
    def __init__(self):
        self.kept: list[Kept] = []
        self.request = 0

    def clear(self) -> None:
        self.kept = []

    def changed(self, el, before: str, after: str, undo: bool = False) -> None:
        """undo: by the app's own undo, which can stop too early or go too far: what was there before the change it undoes
        stays known."""
        if max(len(before), len(after)) > LONGEST:
            return
        last = self.kept[-1] if self.kept else None
        if last is not None and (undo or last.request == self.request) and last.el == el and alike(last.after, before):
            last.after = after
            return
        self.kept = [*self.kept, Kept(el, before, after, self.request)][-MOST:]

    def last(self, el, text) -> Kept | None:
        """The last change of this field: the one that led to the text there now, else the last one there was."""
        return next((k for k in reversed(self.kept) if alike(k.after, text)), None) or next((k for k in reversed(self.kept) if k.el == el), None)

    def drop(self, kept: Kept) -> None:
        self.kept = [k for k in self.kept if k is not kept]
