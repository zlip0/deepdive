"""The reasoning models (fastcu.agent): what is sent to Vercel, how its answers and refusals are read, and
whether it can be used. The connection is a fake."""
import json
import threading

import pytest

from fastcu import settings as ST
from fastcu.agent import Handoff, ModelError
from fastcu.agent import client as C
from fastcu.agent.vercel import VercelClient

KEY = "sk-proj-0123456789abcdef0123"
JPEG, PNG = b"\xff\xd8picture", b"\x89PNGpicture"


class Net:
    """Connections that give the answers in turn: (status, JSON or bytes) or an exception."""

    def __init__(self, *answers):
        self.answers, self.sent, self.opened, self.closed = list(answers), [], [], 0

    def __call__(self, host, timeout):
        self.opened.append(host)
        net = self

        class Conn:
            sock = None

            def request(self, method, path, data, headers):
                net.sent.append((method, path, json.loads(data) if data else None, headers))

            def getresponse(self):
                a = net.answers.pop(0)
                a = a() if callable(a) else a
                if isinstance(a, Exception):
                    raise a
                self.status, self.raw = a[0], a[1] if isinstance(a[1], bytes) else json.dumps(a[1]).encode()
                return self

            def read(self):
                return self.raw

            def close(self):
                net.closed += 1
        return Conn()


GOOD = 200, {"choices": [{"message": {"content": ' {"finished": true} '}}]}


def vercel(*answers, key=KEY, **kw):
    net = Net(*answers)
    return VercelClient(lambda: key, connect=net, **kw), net


def test_what_vercel_is_sent():
    host, path, model = "ai-gateway.vercel.sh", "/v1/chat/completions", "deepseek/deepseek-v4.1-flash-1214-ultrafast"
    own = {"max_tokens": 8000, "providerOptions": {"gateway": {"zeroDataRetention": True}}}
    c, net = vercel(GOOD, GOOD, GOOD, thinking="low")
    assert c.complete("Answer in JSON.", "play a song", JPEG) == '{"finished": true}'
    method, at, b, head = net.sent[0]
    assert (method, at, net.opened, b["model"]) == ("POST", path, [host], model) and head["Authorization"] == f"Bearer {KEY}"
    assert b["reasoning"] == {"effort": "low"} and own.items() <= b.items() and b["response_format"] == {"type": "json_object"}
    system, user = b["messages"]
    assert system == {"role": "system", "content": "Answer in JSON."} and [p["type"] for p in user["content"]] == ["text", "image_url"]
    assert user["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    c.complete("s", "u", (PNG, JPEG))                                     # how it was, and how it is now
    got = net.sent[1][2]["messages"][1]["content"]
    assert [p["type"] for p in got] == ["text", "text", "image_url", "text", "image_url"] and "before" in got[1]["text"] and "now" in got[3]["text"]
    assert "image/png" in got[2]["image_url"]["url"] and "image/jpeg" in got[4]["image_url"]["url"]
    assert vercel(GOOD)[0].body("s", "u", None, "off")["reasoning"] == {"effort": "none"}


@pytest.mark.parametrize("make,answer,why", [
    (vercel, (401, {"error": {"message": KEY}}), "Vercel key was refused"), (vercel, (402, {}), "no paid AI Gateway credit"),
    (vercel, (403, {}), "no paid AI Gateway credit"), (vercel, (429, {}), "rate limiting"), (vercel, (418, b"<html>"), "Vercel answered 418"),
    (vercel, (200, {"choices": []}), "could not be read"), (vercel, (200, b"<html>"), "could not be read"),
    (vercel, TimeoutError(), "did not answer in time"), (vercel, ConnectionRefusedError(), "no connection to Vercel")])
def test_a_provider_says_no(make, answer, why):
    with pytest.raises(ModelError, match=why) as e:
        make(answer)[0].complete("s", "u")
    assert KEY not in str(e.value)


def test_what_an_answer_took_is_kept_for_the_log():
    took = 200, {**GOOD[1], "usage": {"prompt_tokens": 2100, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 900},
                                      "completion_tokens_details": {"reasoning_tokens": 210}}}
    c, _ = vercel(took, GOOD, GOOD, thinking="low")
    c.complete("s", "u")
    assert c.used == {"model": c.MODEL, "thinking": "low", "sent": 2100, "seen": 900, "answered": 300, "thought": 210}
    c.complete("s", "u")
    assert c.used["answered"] is None


def test_without_a_key_nothing_is_sent():
    c, net = vercel(key="")
    with pytest.raises(ModelError, match="no Vercel API key"):
        c.complete("s", "u")
    c.warm()
    assert net.opened == []


def test_the_connection_stays_open_and_one_that_was_closed_meanwhile_is_replaced():
    c, net = vercel(GOOD, GOOD, ConnectionResetError(), GOOD)
    for _ in range(3):
        assert c.complete("s", "u")
    assert len(net.opened) == 2 and len(net.sent) == 4


def test_a_provider_that_takes_no_json_setting_is_asked_without_it_from_then_on():
    c, net = vercel((400, {"error": "response_format"}), GOOD, GOOD)
    assert all(c.complete("s", "u") for _ in "ab") and ["response_format" in b for _, _, b, _ in net.sent] == [True, False, False]
    c, net = vercel((400, {"error": "x"}), (400, {"error": "x"}))
    with pytest.raises(ModelError, match="did not accept"):
        c.complete("s", "u")


@pytest.mark.parametrize("level", ["low", "high"])
def test_a_quick_question_is_asked_without_thinking_and_only_that_one(level):
    c, net = vercel(GOOD, GOOD, thinking=level)
    c.complete("s", "u", JPEG, True)
    assert c.used["thinking"] == "off" and net.sent[0][2]["reasoning"] == {"effort": "none"} and net.sent[0][2]["max_tokens"] == 1500
    c.complete("s", "u", JPEG)
    assert c.used["thinking"] == level and net.sent[1][2]["reasoning"] == {"effort": level} and net.sent[1][2]["max_tokens"] == 8000


def test_checking_a_key_asks_something_that_needs_one():
    c, net = vercel((200, {"balance": "4.50", "total_used": "0"}))
    assert c.check() is None and net.sent[0][:3] == ("GET", "/v1/credits", None)
    for answer, why in (((200, {"balance": "0"}), "no paid"), ((401, {}), "refused")):
        with pytest.raises(ModelError, match=why):
            vercel(answer)[0].check()
    assert vercel((200, {}))[0].check() is None


def test_whether_the_model_can_be_used():
    made = []

    class Fake:
        def __init__(self, provider, env, thinking):
            made.append((provider, thinking))

        def complete(self, system, user, image, quick):
            return made[-1][0]
    values = {k: d for k, (d, *_) in ST.SCHEMA.items()}
    env = {"AI_GATEWAY_API_KEY": KEY}
    h = Handoff(values, env=env, factory=Fake)
    assert h.on and h.available() == (True, "") and h.name() == "Vercel" and h.complete("s", "u") == "vercel"
    del env["AI_GATEWAY_API_KEY"]
    st = h.reconfigure({**values, "handoff.thinking": "high"})
    assert st == {"on": True, "available": False, "why": "Add your Vercel key in Settings > Accounts.", "name": "Vercel",
                  "model": "deepseek/deepseek-v4.1-flash-1214-ultrafast"}
    env["AI_GATEWAY_API_KEY"] = KEY
    assert h.available()[0] and h.complete("s", "u") == h.complete("s", "u") == "vercel" and made == [("vercel", "low"), ("vercel", "high")]
    h.reconfigure({"handoff.mode": "local"})
    assert not h.on and "It is off" in h.available()[1]


def says(word):
    return 200, {"choices": [{"message": {"content": word}}]}


def test_when_no_answer_comes_the_same_is_asked_once_more_and_the_first_answer_counts(monkeypatch):
    """Two answers took 12 and 13 seconds (25 December)."""
    monkeypatch.setattr(C, "AGAIN_S", 0.05)
    late = threading.Event()

    def hangs():
        late.wait(5)
        return says("late")
    c, net = vercel(hangs, says("second"), says("next"), thinking="low")
    assert c.complete("s", "u") == "second" and c.used["asked_twice"] == "answer 2 came first"
    assert len(net.sent) == 2 and net.sent[0][2] == net.sent[1][2]
    late.set()
    assert c.complete("s", "u") == "next" and "asked_twice" not in c.used and len(net.sent) == 3        # the late one is not taken for it


@pytest.mark.parametrize("second,gets", [((429, {}), "late"), (TimeoutError(), "late")])
def test_a_second_request_that_fails_does_not_matter(monkeypatch, second, gets):
    monkeypatch.setattr(C, "AGAIN_S", 0.05)
    done = threading.Event()

    def fails():
        done.set()
        if isinstance(second, Exception):
            raise second
        return second
    c, _ = vercel(lambda: (done.wait(5), says("late"))[1], fails)
    assert c.complete("s", "u") == gets and c.used["asked_twice"] == "answer 1 came first"
    done.clear()
    c, _ = vercel(lambda: (done.wait(5), (503, {}))[1], fails)
    with pytest.raises(ModelError, match="overloaded"):                      # neither came: why the first one did not
        c.complete("s", "u")


def test_an_early_no_or_a_lot_of_thinking_is_not_asked_twice(monkeypatch):
    monkeypatch.setattr(C, "AGAIN_S", 0.05)
    c, net = vercel((429, {}), GOOD)
    with pytest.raises(ModelError, match="rate limiting"):
        c.complete("s", "u")
    assert len(net.sent) == 1
    c, net = vercel(lambda: (threading.Event().wait(0.2), GOOD)[1], GOOD, thinking="high")
    assert c.complete("s", "u") and len(net.sent) == 1
