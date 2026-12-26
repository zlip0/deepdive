"""fastcu.live.voice: which words are final, the end of speech, plain words, audio inputs and the start options, with a scripted
recogniser and made-up sound (no network, no microphone)."""
import sys
import wave

import numpy as np
import pytest

from fastcu.live import __main__ as cli
from fastcu.live import voice as V
from fastcu.live.speech import BROKEN, END, PAUSE, REVISE, WORD
from fastcu.live.words import drop_hesitations

SR, STEP = V.SR, V.STEP


def tone(s, amp=0.3):
    t = np.arange(int(s * SR)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def talk(s):
    """Speech-like: 240 ms syllables with 80 ms dips 20 dB down between them."""
    x = tone(s)
    for a in range(int(0.24 * SR), len(x), int(0.32 * SR)):
        x[a: a + STEP] *= 0.1
    return x


def quiet(s, db=-75.0, seed=0):
    return np.random.default_rng(seed).normal(0, 10 ** (db / 20), int(s * SR)).astype(np.float32)


class FakeRec:
    """Each 80 ms step fed reveals the next scripted hypothesis [(word, confidence)] of the utterance; a new
    utterance (start) takes the next script."""

    def __init__(self, *scripts):
        self.scripts, self.u, self.i, self.starts, self.fed = list(scripts), -1, 0, 0, 0

    def start(self):
        self.u, self.i, self.starts = self.u + 1, 0, self.starts + 1

    def _cur(self):
        s = self.scripts[min(self.u, len(self.scripts) - 1)]
        return s[min(self.i, len(s) - 1)] if s else []

    def feed(self, chunk):
        out = []
        for _ in range(max(1, len(chunk) // STEP)):
            out.append(self._cur())
            self.i += 1
            self.fed += 1
        return out

    def finish(self):
        s = self.scripts[min(self.u, len(self.scripts) - 1)]
        return s[-1] if s else []


def hyps(*lines):
    """'open:0.9 spot:0.4' -> [('open', 0.9), ('spot', 0.4)] per line."""
    return [[(w.split(":")[0], float(w.split(":")[1])) for w in l.split()] for l in lines]


def run_listener(rec, audio, eos_ms=500, **kw):
    lis = V.Listener(rec, eos_ms=eos_ms, **kw)
    out = []
    for i in range(0, len(audio), STEP):
        out += lis.push(audio[i: i + STEP])
    return out + lis.close(), lis


# ------------------------------------------------------------------ normalisation

@pytest.mark.parametrize("raw,want", [
    ("Remind", ["remind"]), ("meeting.", ["meeting"]), ("Don't", ["dont"]), ("today’s", ["todays"]),
    ("Wi-Fi", ["wifi"]), ("flip-flop", ["flip", "flop"]), ("github.com", ["github", "dot", "com"]),
    ("50%", ["50", "percent"]), ("3,000", ["3000"]), ("8", ["eight"]), ("20", ["twenty"]), ("500", ["500"]),
    ("8:30", ["eight", "30"]), ("R&D", ["r", "and", "d"]), ("Spotify,", ["spotify"]), ("?", []),
    ("I'm", ["im"]), ("e-mail", ["email"]), ("2.5", ["two", "point", "five"]),
])
def test_normalize_gives_plain_words(raw, want):
    assert V.normalize(raw) == want


def test_normalize_words_keeps_each_words_confidence():
    assert V.normalize_words([("Open", 0.9), ("github.com.", 0.5)]) == [
        ("open", 0.9), ("github", 0.5), ("dot", 0.5), ("com", 0.5)]


# ------------------------------------------------------------------ which words are final

def feed(c, steps, t0=0.0):
    out = []
    for i, h in enumerate(steps):
        out += [(x.word, round(x.t, 2)) for x in c.update(h, t0 + 0.08 * (i + 1))]
    return out


def test_a_sure_word_comes_when_the_next_one_starts_and_the_last_one_at_the_end():
    steps = hyps("open:0.99", "open:0.99", "open:0.99 spotify:0.99", "open:0.99 spotify:0.99")
    c = V.Committer()
    assert feed(c, steps) == [("open", 0.24)]
    assert [(x.word, x.flushed) for x in c.flush(steps[-1], 0.9)] == [("spotify", True)]


def test_an_unsure_word_waits_until_it_stays_the_same_and_holds_the_later_ones():
    steps = hyps("play:0.95 my:0.5 song:0.95", "play:0.95 mike:0.5 song:0.95", *["play:0.95 my:0.5 song:0.95"] * 4)
    got = feed(V.Committer(), steps)
    assert got == [("play", 0.08), ("my", round(0.08 * (2 + V.STABLE), 2))]


def test_an_emitted_word_is_never_emitted_twice_and_a_change_of_mind_is_kept():
    c = V.Committer()
    assert feed(c, hyps("open:0.95 notes:0.95 x:0.9")) == [("open", 0.08), ("notes", 0.08)]
    assert feed(c, hyps("open:0.95")) == []
    assert feed(c, hyps("open:0.95 boats:0.95 now:0.95 y:0.1")) == [("now", 0.08)] and c.revisions == [(1, "notes", "boats")]


# ------------------------------------------------------------------ end of speech

def test_energy_vad_follows_the_noise_floor():
    vad = V.EnergyVad()
    assert not any(vad(quiet(0.08, db=-65, seed=i)) for i in range(10))   # a quiet room
    assert vad(tone(0.08, amp=0.01))                                       # -43 dB: speech
    vad = V.EnergyVad()
    noisy = [vad(quiet(0.08, db=-40, seed=i)) for i in range(30)]          # a fan at -40 dB from the start
    assert not any(noisy[13:])                                             # adapted after the first second
    assert vad(tone(0.08, amp=0.1)) and not vad(tone(0.08, amp=0.01))     # -23 dB is speech, -43 dB not
    assert not V.EnergyVad()(np.zeros(STEP, np.float32))


def test_one_end_per_utterance_after_the_silence_and_words_after_it_start_a_new_one():
    rec = FakeRec(hyps("open:0.9", "open:0.9 notes:0.9"), hyps("zoom:0.9", "zoom:0.9 in:0.9"))
    audio = np.concatenate([quiet(0.4), tone(0.8), quiet(0.8), tone(0.8), quiet(1.0)])
    out, lis = run_listener(rec, audio, eos_ms=500)
    assert [(h.kind, h.text) for h in out] == [(WORD, "open"), (WORD, "notes"), (END, ""),
                                               (WORD, "zoom"), (WORD, "in"), (END, "")]
    ends = [h.t for h in out if h.kind == END]
    assert ends[0] == pytest.approx(1.2 + 0.48, abs=0.09)      # speech stopped at 1.2 s, + 480-560 ms
    assert rec.starts == 2 and lis.utterances == 2


def test_a_short_pause_tells_the_words_so_far_once_and_again_when_they_change():
    audio = np.concatenate([quiet(0.3), tone(0.4), quiet(0.4), tone(0.4), quiet(1.0)])
    rec = FakeRec(hyps(*["open:0.9"] * 12, "open:0.9 the:0.4", "open:0.9 the:0.9 notes:0.9"))
    out, _ = run_listener(rec, audio, pause_ms=240)
    told = [(h.kind, h.text) for h in out if h.kind in (PAUSE, END)]
    assert told == [(PAUSE, "open"), (PAUSE, "open the"), (PAUSE, "open the notes"), (END, "")]
    pause, end = [h.t for h in out if h.kind in (PAUSE, END)][-2:]
    assert 0.2 <= end - pause <= 0.35
    assert not [h for h in run_listener(FakeRec(hyps("open:0.9")), audio)[0] if h.kind == PAUSE]
    words = FakeRec(hyps(*[" ".join(["a:0.9"] * (i + 1)) for i in range(40)]))          # never the same twice
    assert len([h for h in run_listener(words, np.concatenate([tone(0.4), quiet(2.0)]), eos_ms=1600, pause_ms=80)[0] if h.kind == PAUSE]) == V.PAUSES


@pytest.mark.parametrize("script, says, asked_after", [
    (["open:0.9"], [True], [3]),                                # at the pause, and not again
    ([""] * 8 + ["open:0.9"], [True], [4]),                     # no draft yet at the pause: as soon as there is one
    (["open:0.9"], [False, False, True], [3, 4, 5]),            # it could not be asked then: at the next block
    (["open:0.9"], [False] * 9, [3, 4, 5]),                     # never: the end asks, as before
])
def test_the_final_words_are_asked_for_as_soon_as_they_can_be_in_a_pause(script, says, asked_after):
    class Rec(FakeRec):
        def pause(self):
            asked.append(li.silent)
            return says[len(asked) - 1]

        def finish(self, asked=False):
            ends.append(asked)
            return super().finish()
    asked, ends = [], []
    li = V.Listener(Rec(hyps(*script)), eos_ms=500, pause_ms=240, preroll_ms=0, vad=lambda b: bool(np.abs(b).max() > 0.01))
    for b in [np.full(STEP, 0.3, np.float32)] * 5 + [np.zeros(STEP, np.float32)] * 8:
        li.push(b)
    assert asked == asked_after and ends == [any(says[:len(asked)])]


def test_eos_ms_changes_when_the_end_comes_and_a_short_pause_does_not_split():
    rec = FakeRec(hyps("open:0.9", "open:0.9 notes:0.9"))
    audio = np.concatenate([tone(0.5), quiet(0.3), tone(0.5), quiet(1.5)])
    out, _ = run_listener(rec, audio, eos_ms=500)
    assert [h.kind for h in out].count(END) == 1
    out, _ = run_listener(FakeRec(hyps("open:0.9")), audio, eos_ms=200)
    assert [h.kind for h in out].count(END) == 2                # 200 ms: the 300 ms pause splits it
    t1000 = [h.t for h in run_listener(FakeRec(hyps("go:0.9")), audio, eos_ms=1000)[0] if h.kind == END]
    assert t1000[0] == pytest.approx(1.3 + 1.0, abs=0.09)


def test_noise_without_words_gives_no_end_and_the_model_idles_in_silence():
    rec = FakeRec([])
    out, _ = run_listener(rec, np.concatenate([quiet(1.0), tone(0.16), quiet(1.0)]))
    assert out == [] and rec.starts == 1
    assert rec.fed <= 14             # pre-roll + the click + 500 ms: not the 27 blocks of audio
    rec = FakeRec(hyps("x:0.9"))
    run_listener(rec, quiet(2.0))
    assert rec.starts == 0 and rec.fed == 0


def test_end_of_input_flushes_and_ends_an_open_utterance():
    rec = FakeRec(hyps("open:0.9", "open:0.9 notes:0.5"))
    out, _ = run_listener(rec, tone(0.6))
    assert [(h.kind, h.text, h.flushed) for h in out] == [(WORD, "open", False), (WORD, "notes", True),
                                                          (END, "", False)]


def test_pre_roll_reaches_the_recognizer():
    rec = FakeRec(hyps("a:0.9"))
    run_listener(rec, np.concatenate([quiet(1.0), tone(0.08), quiet(0.1)]), preroll_ms=320)
    assert rec.fed >= 5


def test_max_utterance_length_forces_an_end():
    rec = FakeRec(hyps("talk:0.9"))
    out, _ = run_listener(rec, talk(3.0), max_utt_s=1.0)
    assert [h.kind for h in out].count(END) == rec.starts == 4      # every 0.96 s, and the rest at the end


# ------------------------------------------------------------------ audio inputs and the source

def write_wav(path, x, sr=SR):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def test_wav_input_reads_resamples_and_paces(tmp_path):
    p = tmp_path / "a.wav"
    write_wav(p, tone(1.0)[::2], sr=8000)
    x = V.read_audio(str(p))
    assert len(x) == pytest.approx(SR, abs=2) and x.dtype == np.float32
    clock = [0.0]
    slept = []
    wi = V.WavInput(str(p), realtime=True, tail_s=0.5, sleep=lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)),
                    clock=lambda: clock[0])
    blocks = list(wi.chunks())
    assert sum(len(b) for b in blocks) == pytest.approx(1.5 * SR, abs=STEP)
    assert clock[0] == pytest.approx(len(blocks) * V.STEP_S, abs=1e-6)
    fast = V.WavInput(str(p), realtime=False, sleep=lambda s: pytest.fail("slept"))
    assert len(list(fast.chunks())) == 25                       # 1 s + the default 1 s tail


def test_voice_source_yields_word_events_and_logs_each_utterance(tmp_path):
    logs = []
    audio = np.concatenate([quiet(0.3), tone(0.8), quiet(1.0)])
    src = V.VoiceSource(V.WavInput("", audio=audio, tail_s=0), FakeRec(hyps("Open:0.9", "Open:0.9 Notes.:0.9")), log=logs.append)
    evs = list(src.events())
    assert [(e.kind, e.text) for e in evs] == [(WORD, "open"), (WORD, "notes"), (PAUSE, "open notes"), (END, "")]
    assert logs == ['voice: heard "open notes"']
    assert all(isinstance(e.t, float) for e in evs)


def test_a_microphone_that_gives_exact_zeros_gets_a_permission_hint():
    logs = []
    src = V.VoiceSource(V.WavInput("", audio=np.zeros(4 * SR, np.float32), tail_s=0), FakeRec([]), log=logs.append)
    assert list(src.events()) == []
    assert len(logs) == 1 and "Microphone" in logs[0]


def test_a_microphone_at_another_rate_is_brought_to_16_khz_without_false_tones():
    def rms(x):
        return float(np.sqrt(np.mean(x[800:-800] ** 2)))
    t = np.arange(48000) / 48000
    for hz, kept in ((1000, True), (6000, True), (12000, False), (20000, False)):          # 16 kHz holds up to 8 kHz
        y = V.to_mono_16k(np.sin(2 * np.pi * hz * t), 48000)
        assert len(y) == 16000 and (rms(y) > 0.6 if kept else rms(y) < 0.01), (hz, rms(y))
    assert len(V.to_mono_16k(np.zeros(3840, np.float32), 48000)) == STEP                    # block by block, no gaps
    assert len(V.to_mono_16k(np.zeros((4410, 2)), 44100)) == 1600


def test_a_missing_package_or_a_file_that_is_no_recording_is_said(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    with pytest.raises(V.VoiceUnavailable, match="pip install"):
        V.MicInput.check()
    (tmp_path / "x.wav").write_bytes(b"not a wav file at all")
    with pytest.raises(V.VoiceUnavailable, match="not a WAV file"):
        V.read_audio(str(tmp_path / "x.wav"))


def test_a_headset_microphone_is_passed_over_for_the_computers_own():
    """A headset's microphone takes half a second to switch on: the first word would be lost."""
    devs = [{"name": "Sam’s AirPods Pro", "max_input_channels": 1},
            {"name": "Sam’s AirPods Pro", "max_input_channels": 0},
            {"name": "MacBook Pro Microphone", "max_input_channels": 1},
            {"name": "MacBook Pro Speakers", "max_input_channels": 0}]
    i, why = V.pick_input(devs, 0)
    assert i == 2 and "AirPods Pro" in why and "MacBook Pro Microphone" in why
    assert V.pick_input(devs, 2) == (None, "")                       # the default is the Mac's own: as it is
    usb = devs + [{"name": "Shure MV7", "max_input_channels": 1}]
    assert V.pick_input(usb, 4) == (None, "")                        # a microphone the owner chose: respected
    assert V.pick_input(devs[:2], 0) == (None, "")                   # no own microphone (lid closed): the headset
    assert V.pick_input([], None) == (None, "") and V.pick_input(devs, 9) == (None, "")


def test_the_final_reading_is_said_before_the_end_when_it_differs():
    loud = np.full(V.STEP * 6, 0.1, np.float32)
    script = hyps("book:0.95 x:0.1", "book:0.95 granola:0.95 x:0.1", "open:0.95 granola:0.95 now:0.95")
    heard, _ = run_listener(FakeRec(script), loud)
    assert [h.kind for h in heard] == [WORD, WORD, WORD, REVISE, END]
    assert heard[3].text == "open granola now" and heard[-1].info["emitted"] == ["book", "granola", "now"]
    heard, _ = run_listener(FakeRec(hyps("open:0.95", "open:0.95 notes:0.95")), loud)            # the same reading: nothing more
    assert [h.kind for h in heard] == [WORD, WORD, END]


def test_words_heard_before_the_speech_model_failed_end_as_broken():
    rec = FakeRec(hyps("open:0.95 notes:0.95"))
    rec.failed = True
    heard, _ = run_listener(rec, tone(0.6))
    assert heard[-1].kind == END and heard[-1].text == BROKEN


# ------------------------------------------------------------------ the level and the start options

def test_the_level_is_told_for_every_block():
    assert V.level01(np.zeros(STEP, np.float32)) == 0.0 and V.level01(np.full(STEP, 0.5, np.float32)) == 1.0
    assert 0.49 < V.level01(np.full(STEP, 0.0178, np.float32)) < 0.51                        # -35 dBFS: the middle
    levels = []
    src = V.VoiceSource(V.WavInput("", audio=np.zeros(2 * STEP, np.float32), tail_s=0), FakeRec([]))
    src.on_level = levels.append
    assert list(src.events()) == [] and levels == [0.0, 0.0]


def test_the_voice_options(monkeypatch, capsys, tmp_path):
    from fastcu import settings as ST
    values = ST.load(None, env={"FASTCU_SETTINGS": str(tmp_path / "none.toml")}).values
    write_wav(tmp_path / "a.wav", tone(0.5))
    src = cli.make_voice_source(cli.build_parser().parse_args(["--voice-file", str(tmp_path / "a.wav"), "--eos-ms", "300"]), values)
    assert src.listener.eos_steps == 4 and src.rec.model == "scribe_v3_live"
    assert src.listener.rewrite is drop_hesitations and drop_hesitations([("um", 1.0), ("go", 0.5)]) == [("go", 0.5)]
    assert cli.main(["--voice-file", str(tmp_path / "missing.wav")]) == 2 and "no such file" in capsys.readouterr().err
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    assert cli.main(["--voice"]) == 2 and "pip install" in capsys.readouterr().err
