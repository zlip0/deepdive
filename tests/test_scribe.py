"""Scribe (ElevenLabs) as a speech model (fastcu/live/scribe.py): its protocol against a local server that behaves
as the documentation says, what happens when it fails, what may leave the Mac and when, and Settings."""
import base64
import hashlib
import json
import socket
import struct
import threading
import time
import urllib.parse

import numpy as np
import pytest

from fastcu import keychain as K
from fastcu.live import scribe as S
from fastcu.live import speech as SP
from fastcu.live import voice as V
from fastcu.ui import prefs as P

KEY = "el-key-0123456789abcdef0123"
LOUD = np.full(V.STEP, 0.3, np.float32)
QUIET = np.zeros(V.STEP, np.float32)


class Server:
    """One word per 0.4 s of sound; nothing before 2 s of audio; a commit is answered with all of it.
    mode: ok | auth | mute (never a final) | hangup (after the first sound) | noop (sound is no speech) | throttle (a commit is
    refused, the first `refuse` times) | late (as the real one, 26 December 2026: a commit is answered after `late` seconds, and another
    one before that is refused)."""
    late = 0.2

    def __init__(self, words, mode="ok", delay=0.0):
        self.words, self.mode, self.delay = words.split(), mode, delay
        self.refuse = 1
        self.requests, self.loud, self.quiet, self.commits, self.pongs = [], 0, 0, 0, 0
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.sock.getsockname()[1]}/v1/speech-to-text/realtime"
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    @staticmethod
    def say(c, op=1, **m):
        data = json.dumps(m).encode() if op == 1 else b"hi"
        n = len(data)
        c.sendall(bytes([0x80 | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n)) + data)

    def serve(self, c):
        try:
            f = c.makefile("rb")
            lines = []
            while (line := f.readline().strip()):
                lines.append(line.decode())
            head = dict(x.split(": ", 1) for x in lines[1:])
            self.requests.append((lines[0], head))
            time.sleep(self.delay)
            acc = base64.b64encode(hashlib.sha1((head["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
                                                .encode()).digest()).decode()
            c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())
            if self.mode == "auth" or head.get("xi-api-key") != KEY:
                self.say(c, message_type="auth_error", error="You must be authenticated")
                return c.close()
            self.say(c, message_type="session_started", session_id="x", config={})
            self.say(c, op=9)
            got = loud = 0
            due = 0.0
            while True:
                a, b = f.read(2)
                n = b & 0x7F
                assert b & 0x80, "a client frame must be masked"
                n = struct.unpack(">H", f.read(2))[0] if n == 126 else struct.unpack(">Q", f.read(8))[0] if n == 127 else n
                mask, data = f.read(4), f.read(n)
                data = bytes(x ^ mask[i % 4] for i, x in enumerate(data)) if n < 200 else \
                    (np.frombuffer(data, np.uint8) ^ np.resize(np.frombuffer(mask, np.uint8), n)).tobytes()
                if a & 15 == 8:
                    return c.close()
                if a & 15 == 10:
                    self.pongs += 1
                    continue
                m = json.loads(data)
                assert set(m) == {"message_type", "audio_base_64", "commit", "sample_rate"} and m["sample_rate"] == 16000
                x = np.frombuffer(base64.b64decode(m["audio_base_64"]), "<i2")
                got += len(x)
                n_loud = int((np.abs(x) > 3000).sum())
                loud, self.loud, self.quiet = loud + n_loud, self.loud + n_loud, self.quiet + len(x) - n_loud
                if self.mode == "hangup" and loud:
                    return c.close()
                said = " ".join(self.words[:int(loud / 6400 + 0.5)])
                if m["commit"]:
                    self.commits += 1
                    if self.mode == "throttle" and self.commits <= self.refuse:
                        self.say(c, message_type="commit_throttled", error="too many")
                        return c.close()
                    if self.mode == "late":
                        if time.monotonic() < due:
                            self.say(c, message_type="commit_throttled", error="too many")
                            return c.close()
                        due = time.monotonic() + self.late
                        threading.Timer(self.late, self.say, (c,), {"message_type": "committed_transcript", "text": said}).start()
                    elif self.mode == "noop" or self.mode == "deaf" and self.commits <= self.refuse:
                        self.say(c, message_type="insufficient_audio_activity", error="no speech")
                    elif self.mode != "mute":
                        self.say(c, message_type="committed_transcript", text=said and said.capitalize() + ".")
                    loud = 0
                elif got >= 32000 and said:
                    self.say(c, message_type="partial_transcript", text=said)
        except (OSError, ValueError):
            pass


@pytest.fixture
def made(monkeypatch):
    monkeypatch.setattr(S, "FINAL_S", 0.4)
    monkeypatch.setattr(S, "CONNECT_S", 1.0)
    recs = []

    def make(words="open a new tab please", mode="ok", key=KEY, may_send=None, url=None, **kw):
        srv = Server(words, mode, **kw)
        said, logs = [], []
        rec = S.ScribeRecognizer(lambda: key, may_send, log=logs.append, on_fail=said.append,
                                 connect=lambda k, m: S.Connection(k, m, url=url or srv.url, timeout=1.0))
        recs.append((rec, srv))
        return rec, srv, said, logs
    yield make
    for rec, srv in recs:
        rec._drop()
        srv.sock.close()


def listen(rec, blocks, pace=0.004):
    li = V.Listener(rec, eos_ms=240, vad=lambda b: bool(np.abs(b).max() > 0.1))
    out = []
    for b in blocks:
        out += li.push(b)
        time.sleep(pace)
    return [(h.kind, h.text) for h in out + li.close()]


def early(rec, blocks, pace=0.015, clock=None):
    """As `listen`, with a short pause of 160 ms and the end after 480 ms: (what was heard, what the pauses told)."""
    li = V.Listener(rec, eos_ms=480, pause_ms=160, vad=lambda b: bool(np.abs(b).max() > 0.1))
    out = []
    for b in blocks:
        out += li.push(b)
        time.sleep(pace)
    out += li.close()
    words = []
    for h in out:
        words = words + [h.text] if h.kind == "word" else h.text.split() if h.kind == "revise" else words
    return words, [h.text for h in out if h.kind == "pause"], out[-1].kind if out else ""


def test_the_final_words_are_asked_for_at_the_short_pause_and_not_twice(made):
    rec, srv, said, _ = made()
    words, told, end = early(rec, [LOUD] * 25 + [QUIET] * 8)
    assert words == "open a new tab please".split() and end == "end" and told[-1] == "open a new tab please"
    assert srv.commits == 1 and said == [] and rec.calls == 1


def test_the_end_waits_for_the_answer_to_the_pause_and_does_not_ask_again(made):
    rec, srv, said, logs = made(mode="late")                       # the end comes 0.12 s after the pause here, the answer 0.2 s after it
    for n in (1, 2):
        rec.committed = 0.0
        words, _, end = early(rec, [LOUD] * 25 + [QUIET] * 8, pace=0.03)
        assert words == "open a new tab please".split() and end == "end" and srv.commits == n and len(srv.requests) == 1, logs
    assert said == [] and rec.refused == 0 and rec.last_ms < 150   # (not a whole answer's time once more)


def test_what_is_said_after_a_short_pause_goes_on_from_it(made, monkeypatch):
    monkeypatch.setattr(S, "EARLY_GAP_S", 0.0)
    rec, srv, said, _ = made()                                     # (the server begins its words again after a commit)
    words, told, end = early(rec, [LOUD] * 25 + [QUIET] * 4 + [LOUD] * 10 + [QUIET] * 8)
    assert words == "open a new tab please open a".split() and end == "end" and srv.commits == 2 and said == []
    assert told[-1] == "open a new tab please open a" and srv.loud == 35 * V.STEP and len(srv.requests) == 1
    monkeypatch.setattr(S, "EARLY_GAP_S", 60.0)                    # not again so soon: the end asks as it always did
    rec.committed = rec.clock()
    assert early(rec, SAY + [QUIET] * 3)[0] == "open a new tab please".split() and srv.commits == 3


@pytest.mark.parametrize("mode", ["throttle", "deaf"])
@pytest.mark.parametrize("more", [0, 10])
def test_when_scribe_refuses_the_pause_nothing_is_lost_and_the_next_one_is_asked_early_again(made, mode, more):
    rec, srv, said, logs = made(mode=mode)
    words, _, end = early(rec, [LOUD] * 25 + [QUIET] * 4 + [LOUD] * more + [QUIET] * 8)
    assert words == "open a new tab please".split() and end == "end" and said == [] and rec.failures == 0
    assert not rec.quick and len(srv.requests) == 2 and srv.commits == 2 and any("once more" in x for x in logs)
    assert any({"throttle": "commit_throttled", "deaf": "insufficient_audio_activity"}[mode] in x or "heard no speech" in x for x in logs)      # and why
    n, rec.committed = srv.commits, 0.0
    assert early(rec, SAY + [QUIET] * 3)[0] == "open a new tab please".split() and srv.commits == n + 1
    assert rec.quick and rec.early and rec.refused == 0


def test_a_pause_that_scribe_keeps_refusing_is_tried_less_and_less_often(made):
    rec, *_ = made()
    tried = []
    for n in range(100):
        rec.start()
        if rec.quick:
            tried.append(n)
            rec.early = True
            assert rec._again(S.ScribeError("no", "commit_throttled")) and not rec.quick
    assert tried == [0, 1, 6, 23, 88]


def test_a_real_failure_is_still_one(made):
    rec, srv, said, _ = made(mode="throttle")
    srv.refuse = 9
    assert early(rec, [LOUD] * 25 + [QUIET] * 8)[2] == "end" and len(said) == 1 and rec.failed and srv.commits == 2


SAY = [LOUD] * 25 + [QUIET] * 5                      # 2 s of sound: five words


def test_words_come_while_speaking_and_the_final_text_ends_the_command(made):
    rec, srv, said, logs = made()
    got = listen(rec, SAY, pace=0.015)
    assert [w for k, w in got if k == "word"] == "open a new tab please".split() and got[-1] == ("end", "")
    assert srv.commits == 1 and said == [] and rec.status()["error"] == "" and rec.calls == 1
    line, head = srv.requests[0]
    q = dict(urllib.parse.parse_qsl(line.split()[1].split("?")[1]))
    assert q == {"model_id": "scribe_v3_live", "audio_format": "pcm_16000", "commit_strategy": "manual", "language_code": "en"}
    assert head["xi-api-key"] == KEY and KEY not in line and srv.pongs == 1
    assert srv.loud == 25 * V.STEP                                 # every block of the command, once
    assert any("final words came" in x for x in logs) and KEY not in " ".join(logs)


def test_the_next_command_uses_the_same_connection_and_starts_clean(made):
    rec, srv, said, _ = made()
    listen(rec, SAY)
    got = listen(rec, [LOUD] * 10 + [QUIET] * 5)                   # 0.8 s: shorter than the 2 s a connection needs
    assert [w for k, w in got if k == "word"] == ["open", "a"]
    assert len(srv.requests) == 1 and srv.commits == 2 and said == []


def test_a_short_first_command_is_heard_and_a_slow_connection_loses_nothing(made):
    rec, srv, said, _ = made(delay=0.3)
    got = listen(rec, [LOUD] * 5 + [QUIET] * 4, pace=0)            # over before the connection is there
    assert [w for k, w in got if k == "word"] == ["open"] and said == [] and srv.loud == 5 * V.STEP


@pytest.mark.parametrize("mode,why", [("auth", "not accepted"), ("mute", "too long"), ("hangup", "closed the connection")])
def test_when_scribe_fails_it_says_why_and_nothing_is_a_command(made, mode, why):
    rec, srv, said, logs = made(mode=mode)
    for n in (1, 2):                                               # tried again at once, and said again
        got = listen(rec, SAY, pace=0.015)
        assert ("end", "") not in got and (got == [] or got[-1] == ("end", SP.BROKEN)), got
        assert len(said) == n == rec.failures == len(srv.requests) and why in said[-1] and rec.failed
        assert why in rec.status()["error"] and KEY not in " ".join(logs + said)
    srv.mode = "ok"                                                # it is back: so is the hearing
    assert listen(rec, SAY)[-1] == ("end", "") and len(said) == 2 and rec.status()["error"] == ""


def test_offline_and_without_a_key(made):
    s = socket.create_server(("127.0.0.1", 0))
    url = f"ws://127.0.0.1:{s.getsockname()[1]}/"
    s.close()
    rec, _, said, _ = made(url=url)
    assert listen(rec, SAY) == [] and "offline" in said[0]
    rec, srv, said, _ = made(key=None)
    assert listen(rec, SAY) == [] and said == ["Add an ElevenLabs key in Settings > Accounts."]
    assert srv.requests == [] and not rec.status()["on"]


def test_words_heard_before_the_failure_are_not_a_command(made):
    rec, srv, said, _ = made(mode="mute")                          # words come while speaking, the final text never does
    got = listen(rec, SAY, pace=0.015)
    assert got[0] == ("word", "open") and got[-1] == ("end", SP.BROKEN) and len(said) == 1


def test_noise_that_is_no_speech_is_an_empty_command_not_a_failure(made):
    rec, srv, said, _ = made(words="", mode="noop")
    assert listen(rec, SAY) == [] and said == [] and rec.last_error == "" and srv.commits == 1


def test_nothing_leaves_the_mac_before_deepdive_listens(made):
    on = [False]
    rec, srv, said, _ = made(may_send=lambda: on[0])
    assert listen(rec, SAY) == []                                  # not listening
    time.sleep(0.05)
    assert srv.requests == [] and said == []
    li = V.Listener(rec, eos_ms=240, vad=lambda b: bool(np.abs(b).max() > 0.1))
    for b in [LOUD] * 5:                                           # it began just before listening did: that counts
        li.push(b)
    on[0] = True
    for b in [LOUD] * 20 + [QUIET] * 5:
        li.push(b)
    assert srv.loud == 25 * V.STEP


def test_after_a_stop_nothing_more_is_sent_and_nobody_waits(made):
    on = [True]
    rec, srv, said, _ = made(may_send=lambda: on[0])
    rec.start()
    for _ in range(10):
        rec.feed(LOUD)
    time.sleep(0.1)
    on[0], sent, t = False, srv.loud, time.monotonic()
    rec.feed(LOUD)
    assert rec.finish() == [] and time.monotonic() - t < 0.2
    time.sleep(0.05)
    assert srv.loud == sent and srv.commits == 0 and said == []


def test_a_quiet_connection_is_closed_and_the_next_command_opens_another(made):
    rec, srv, _, _ = made()
    rec.connect = lambda k, m: S.Connection(k, m, url=srv.url, timeout=1.0, idle_s=0.2)
    listen(rec, SAY, pace=0)
    c = rec.conn
    c.thread.join(3)
    assert not c.thread.is_alive() and not c.usable
    assert ("end", "") in listen(rec, SAY, pace=0) and len(srv.requests) == 2


def test_frames_split_anywhere_and_messages_in_parts():
    def raw(first, data):
        return bytes([first]) + (bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack(">H", len(data))) + data
    big = b"x" * 300
    stream = raw(0x81, big) + raw(0x01, b"he") + raw(0x89, b"p") + raw(0x80, b"llo") + raw(0x88, b"\x03\xe8")
    f, got = S.Frames(), []
    for i in range(len(stream)):
        got += f.push(stream[i:i + 1])
    assert got == [(1, big), (9, b"p"), (1, b"hello"), (8, b"\x03\xe8")]
    assert S.accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="          # RFC 6455
    assert S.spoken("Open (laughs) a [music] tab.") == ["Open", "a", "tab."]


def test_the_test_button_sends_no_audio(made):
    _, srv, _, _ = made()
    con = lambda k, m: S.Connection(k, m, url=srv.url)      # noqa: E731
    ok, msg = S.check(KEY, connect=con)
    assert ok and msg.startswith("Connected in") and srv.commits == 0
    assert S.check("wrong-key-000000000000", connect=con) == (False, "The ElevenLabs key was not accepted.")
    assert S.check(None) == (False, "Add a key first.")


def test_a_key_saved_or_removed_in_settings_counts_at_once(tmp_path, made, monkeypatch):
    monkeypatch.setattr(P, "test_connection", lambda account, key, values: (key == KEY, "Connected in 300 ms."))
    st = K.MemoryStore()
    rec, *_ = made(key=None)
    rec.read_key = lambda: K.key(K.ELEVENLABS_KEY, {}, st)[0]
    pr = P.Prefs(path=str(tmp_path / "s.toml"), env={}, store=st, speech=rec, run_async=lambda fn: fn())
    assert pr.state()["speech"]["on"] is False
    pr.command({"cmd": "save_key", "account": "elevenlabs", "value": KEY})
    s = pr.state()
    assert s["keys"]["elevenlabs"]["saved"] and s["speech"]["on"] and s["tests"]["elevenlabs"]["ok"] and KEY not in json.dumps(s)
    pr.command({"cmd": "remove_key", "account": "elevenlabs"})
    assert not pr.state()["speech"]["on"]


def test_pause_peeks_while_early_commit_is_in_flight_and_waits_for_final_words(made):
    rec, srv, said, _ = made(mode="late")
    srv.late = 0.08
    words, told, end = early(rec, [LOUD] * 25 + [QUIET] * 8, pace=0.03)
    assert words == "open a new tab please".split() and end == "end" and srv.commits == 1 and said == []
    # Empty pause ("") triggers screen pre-capture while awaiting_early, followed by final committed words
    assert "" in told and told[-1] == "open a new tab please" and all(t in ("", "open a new tab please") for t in told)


def test_short_utterance_without_partials_does_not_commit_early(made):
    rec, srv, said, _ = made(words="", mode="noop")
    words, _, end = early(rec, [LOUD] * 6 + [QUIET] * 8, pace=0.02)
    assert words == [] and said == [] and rec.refused == 0 and rec.quick and not rec.early and len(srv.requests) == 1

