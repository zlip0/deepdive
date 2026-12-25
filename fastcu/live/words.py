"""Small helpers for spoken words: what is only a sound or a polite start, and letters that were said one by one."""
from __future__ import annotations

import re

# said before a command and no part of it ("ah great, can you open my browser")
FILLERS = frozenset(("ah", "aha", "oh", "uh", "um", "er", "erm", "eh", "hmm", "hm", "mm", "huh", "great", "cool", "nice",
                     "awesome", "perfect", "sweet", "alright", "alrighty", "okay", "ok", "so", "well", "yeah", "yep", "yup",
                     "wow", "thanks", "anyway", "actually", "now", "hey"))
LEAD = FILLERS | frozenset(("and", "then", "next", "please", "also", "can", "could", "would", "you"))
HESITATIONS = frozenset(("um", "umm", "uhm", "uh", "uhh", "erm", "hm", "hmm", "hmmm"))
DIGITS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())}


def plain(words) -> list[str]:
    """Lower-case words without punctuation; from a string or a list."""
    text = words if isinstance(words, str) else " ".join(str(w) for w in words)
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def filler(word) -> bool:
    return str(word).lower().strip(".,!?") in FILLERS


def noise(said) -> bool:
    """No command at all: only fillers and polite starts, or a stray letter or two."""
    ws = plain(said)
    real = [w for w in ws if w not in LEAD]
    return not real or (len(real) == 1 and len(real[0]) <= 2 and real[0] not in ("go", "up"))


def drop_hesitations(heard):
    """[(word, confidence)] without the "um" and "uh" in it."""
    return [(w, c) for w, c in heard if str(w).lower().strip(".,!?") not in HESITATIONS]


def join_spelled(text: str) -> str:
    """Letters said one by one are one word: "a l d e n" -> "alden". Three or more in a row, or two when they are all of
    the text ("j p"): "plan b" stays. Digits after the letters go with them ("a l d e n six six" -> "alden66") when
    nothing but more of the same comes after."""
    ws, out, i = text.split(), [], 0

    def letter(w):
        return len(w) == 1 and w.isascii() and w.isalpha()
    while i < len(ws):
        k = i
        while k < len(ws) and letter(ws[k]):
            k += 1
        if k - i >= 3 or (k - i == 2 and len(ws) == 2):
            m = k
            while m < len(ws) and (letter(ws[m]) or ws[m].lower() in DIGITS or ws[m].isdigit()):
                m += 1
            k = m if m == len(ws) else k
            out.append("".join(DIGITS.get(w.lower(), w) for w in ws[i:k]))
            i = k
        else:
            out.append(ws[i])
            i += 1
    return " ".join(out) if len(out) < len(ws) else text
