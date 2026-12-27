"""The reasoning models (fastcu.agent): what is sent to Vercel or Fireworks, how its answers and refusals are read, and
whether it can be used. The connection is a fake."""
import json
import threading

import pytest

from fastcu import settings as ST
from fastcu.agent import Handoff, ModelError
from fastcu.agent import client as C
from fastcu.agent import handoff as HO
from fastcu.agent.fireworks import FireworksClient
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


def fireworks(*answers, key=KEY, **kw):
    net = Net(*answers)
    return FireworksClient(lambda: key, connect=net, **kw), net


def test_fireworks_is_sent_the_same_question_in_its_own_words():
    f, net = fireworks(GOOD, GOOD, thinking="low")
    v, vnet = vercel(GOOD, GOOD, thinking="low")
    for c in (f, v):
        assert c.complete("s", "u", JPEG) == '{"finished": true}'
        c.complete("s", "u", JPEG, quick=True)
    (method, path, body, heads), quick = net.sent[0], net.sent[1][2]
    assert (net.opened, method, path) == (["api.fireworks.ai"], "POST", "/inference/v1/chat/completions")
    assert heads["Authorization"] == f"Bearer {KEY}" and heads["x-session-affinity"]
    own = {"model": "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast", "max_tokens": 8000, "reasoning_effort": "low", "perf_metrics_in_response": True}
    of_vercel = ("model", "max_tokens", "reasoning", "providerOptions")
    assert body == {**{k: x for k, x in vnet.sent[0][2].items() if k not in of_vercel}, **own}
    assert (quick["reasoning_effort"], quick["max_tokens"]) == ("none", 1500)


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
    (fireworks, (401, {"error": KEY}), "Fireworks key was refused"), (fireworks, (402, {}), "no credit left"), (fireworks, (412, {}), "no credit left"),
    (fireworks, (404, {}), "not for this account"), (fireworks, (429, {}), "rate limiting"), (fireworks, (418, b"<html>"), "Fireworks answered 418"),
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


def test_fireworks_warms_two_connections_and_skips_retry_once_streaming(monkeypatch):
    opened = threading.Event()
    conns = []

    class WarmConn:
        sock = None

        def connect(self):
            conns.append(self)
            if len(conns) >= 2:
                opened.set()

        def close(self):
            pass

    f = FireworksClient(lambda: KEY, connect=lambda host, timeout: WarmConn())
    assert f.AGAIN_S == 3.0 and f.WARM == 2
    f.warm()
    assert opened.wait(2.0) and len(f.idle) == 2

    # Once an SSE stream has emitted its first token, AGAIN_S must NOT fire a duplicate request.
    monkeypatch.setattr(C, "AGAIN_S", 0.05)
    sent = []

    class SlowStreamConn:
        sock = None

        def request(self, method, path, data, headers):
            sent.append(path)

        def getresponse(self):
            lines = [
                b'data: {"choices":[{"delta":{"reasoning":"thinking"}}]}\n',
                b'data: {"choices":[{"delta":{"content":"{\\"finished\\": true}"}}]}\n',
                b"data: [DONE]\n",
            ]

            class Resp:
                status = 200

                def getheader(self, k):
                    return "text/event-stream" if k.lower() == "content-type" else ""

                def readline(self):
                    if not lines:
                        return b""
                    if len(lines) == 2:
                        threading.Event().wait(0.12)     # slower than AGAIN_S, AFTER first token already arrived
                    return lines.pop(0)

                def read(self):
                    return b""

                def isclosed(self):
                    return True
            return Resp()

        def close(self):
            pass

    c = FireworksClient(lambda: KEY, thinking="low", connect=lambda host, timeout: SlowStreamConn())
    assert c.complete("s", "u") == '{"finished": true}'
    assert len(sent) == 1 and "asked_twice" not in c.used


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
    st = h.reconfigure({"handoff.provider": "fireworks"})                    # each has its own key; the other's is never used for it
    assert (st["available"], st["why"], st["name"]) == (False, "Add your Fireworks key in Settings > Accounts.", "Fireworks")
    env["FIREWORKS_API_KEY"] = KEY
    assert h.available()[0] and h.complete("s", "u") == "fireworks" and made[-1] == ("fireworks", "high")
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


def test_the_second_look_at_a_picture_begins_as_the_first_did():
    base = "You operate a Mac."
    hear = "\n\nThis time your answer starts with heard."
    quick = "\n\nThis is a first, quick look."
    full = json.dumps({"commands": ["File: New"], "controls": [["Send #1", "button", 100, 200]], "asked": "click send", "done": ["nothing yet"], "plan": []})
    c, net = vercel(GOOD, GOOD, thinking="low")
    c.complete(base + hear + quick, full, JPEG, quick=True)
    c.complete(base + hear, full, JPEG, quick=False)
    bodies = [b for _, _, b, _ in net.sent]
    heads = [h for _, _, _, h in net.sent]
    first, second = (b["messages"][1]["content"] for b in bodies)
    assert bodies[0]["messages"][0] == bodies[1]["messages"][0] == {"role": "system", "content": base}
    assert first[:2] == second[:2] and [p["type"] for p in first] == ["text", "image_url", "text"]
    assert "click send" not in first[0]["text"] and "click send" in first[2]["text"] and "click send" in second[2]["text"]
    assert first[2]["text"].endswith(hear + quick) and second[2]["text"].endswith(hear)
    assert len({h["x-session-affinity"] for h in heads}) == 1 and heads[0]["x-session-affinity"]


def test_streaming_sse_assembles_content_usage_and_ttft():
    import io

    chunks = [
        b'data: {"choices":[{"delta":{"reasoning":"think"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"{\\"finished\\": "}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"true}"}}]}\n\n',
        b'data: {"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":50,"prompt_tokens_details":{"cached_tokens":900},"completion_tokens_details":{"reasoning_tokens":10}}}\n\n',
        b'data: [DONE]\n\n',
    ]
    opened, closed = [], []

    def make_conn(host, timeout):
        opened.append(host)

        class SSEConn:
            sock = None

            def request(self, method, path, data, headers):
                self.body = json.loads(data)

            def getresponse(self):
                buf = io.BytesIO(b"".join(chunks))

                class Resp:
                    status = 200
                    def getheader(self, k): return "text/event-stream; charset=utf-8" if k.lower() == "content-type" else None
                    def readline(self): return buf.readline()
                    def read(self): return buf.read()
                    def isclosed(self): return True
                return Resp()

            def close(self):
                closed.append(1)
        return SSEConn()

    c = VercelClient(lambda: KEY, thinking="low", connect=make_conn)
    assert c.complete("s", "u") == '{"finished": true}'
    assert c.used["sent"] == 1000 and c.used["seen"] == 900 and c.used["answered"] == 50 and c.used["thought"] == 10
    assert isinstance(c.used["ttft_ms"], float) and isinstance(c.used["content_ms"], float)
    assert len(opened) == 1 and closed == [] and len(c.idle) == 1


def test_what_vercel_tells_of_the_way_is_logged_and_never_needed():
    import io

    def told(about, sent_at=1000.0):
        lines = [{"choices": [{"delta": {"content": "{}"}}]}, {"choices": [{"delta": {"provider_metadata": about}, "finish_reason": "stop"}]}, {"choices": [], "usage": {}}]
        out, _ = C._read_sse(io.BytesIO(b"".join(b"data: " + json.dumps(x).encode() + b"\n\n" for x in lines) + b"data: [DONE]\n\n"), 0.0, sent_at, "Vercel")
        assert out["choices"][0]["message"]["content"] == "{}"
        return {k: v for k, v in vercel()[0].usage(out, "low").items() if "host" in k}

    def way(*tries):
        return {"gateway": {"routing": {"modelAttempts": [{"providerAttempts": list(tries)}]}}}
    one = {"provider": "fireworks", "startTime": 1_000_080, "endTime": 1_000_780}
    assert told(way(one)) == {"host": "fireworks", "host_tries": 1, "host_ms": 700, "to_host_ms": 80}
    assert told(way({"provider": "other", "startTime": 1_000_010, "endTime": 1_000_080}, one))["host_tries"] == 2
    for odd in (None, "x", {}, {"gateway": None}, way(), way({"provider": "fireworks"}), way({**one, "endTime": None})):
        assert told(odd) == {}


def test_each_provider_gets_its_own_key_and_no_other():
    env = {"AI_GATEWAY_API_KEY": "v" * 30, "FIREWORKS_API_KEY": "f" * 30}
    assert [HO.make_client(p, env).key_fn() for p in ST.PROVIDERS] == ["v" * 30, "f" * 30]
    assert set(HO.CLIENTS) == set(HO.KEYS) == set(ST.PROVIDERS)


def test_fireworks_key_is_checked_with_a_free_question():
    c, net = fireworks((200, {"data": []}))
    assert c.check() is None and net.sent[0][:3] == ("GET", "/inference/v1/models", None)
    with pytest.raises(ModelError, match="key was refused"):
        fireworks((401, {}))[0].check()


def test_what_fireworks_tells_of_its_time_is_logged_and_never_needed():
    import io

    def told(perf):
        lines = [{"choices": [{"delta": {"content": "{}"}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 7}, "perf_metrics": perf}]
        out, _ = C._read_sse(io.BytesIO(b"".join(b"data: " + json.dumps(x).encode() + b"\n\n" for x in lines) + b"data: [DONE]\n\n"), 0.0, 1000.0, "Fireworks")
        used = fireworks()[0].usage(out, "low")
        assert out["choices"][0]["message"]["content"] == "{}" and used["sent"] == 7
        return {k: v for k, v in used.items() if "host" in k}
    assert told({"server-processing-time": 0.4321, "server-time-to-first-token": "0.3"}) == {"host": "fireworks", "host_ms": 432.1, "host_first_ms": 300.0}
    for odd in (None, "x", [], {}, {"server-processing-time": None}, {"server-processing-time": "soon"}):
        assert told(odd) == {}
