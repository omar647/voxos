"""The Ollama up-check under memory pressure: a slow server isn't a down server, and a planner that is really down is
said to the user once instead of the turns silently falling back to the rules."""

import http.server
import json
import threading
import time

import httpx
import pytest

from voxos import cli
from voxos.agent.loop import LLM_DOWN_NOTE, Agent
from voxos.agent.ollama import OllamaPlanner
from voxos.agent.rules import RulePlanner
from voxos.executors.sim import SimBackend

TAGS = {"models": [{"name": "qwen2.5:7b"}]}


def planner(handler) -> tuple[OllamaPlanner, list]:
    slept: list[float] = []
    p = OllamaPlanner(client=httpx.Client(transport=httpx.MockTransport(handler)))
    p._sleep = slept.append
    return p, slept


def test_a_slow_check_is_retried_with_more_time():
    seen: list[float] = []

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        if len(seen) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json=TAGS)
    p, slept = planner(handler)
    assert p.available() is True
    assert seen == [3.0, 6.0] and slept == [0.5]


def test_a_refused_connection_is_down_at_once():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("refused", request=request)
    p, slept = planner(handler)
    assert p.available() is False and len(calls) == 1 and slept == []


def test_up_then_one_slow_check_stays_up():
    state = {"slow": False}

    def handler(request):
        if state["slow"]:
            raise httpx.ReadTimeout("swapping", request=request)
        return httpx.Response(200, json=TAGS)
    p, _ = planner(handler)
    now = [100.0]
    p._clock = lambda: now[0]
    assert p.available() is True
    state["slow"] = True
    now[0] += 60                     # past the cache: checked again, and every try is slow
    assert p.available() is True     # it was up: slow isn't down


def test_while_loaded_the_checks_allow_longer():
    seen: list[float] = []

    def handler(request):
        if request.url.path == "/api/tags":
            seen.append(request.extensions["timeout"]["read"])
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={})
    p, slept = planner(handler)
    p.note_answer()
    p._available = None              # forget the cached answer, keep "the model answered a minute ago"
    assert p.available() is True     # slow, but the model is loaded and was answering
    assert seen == [5.0, 10.0, 15.0] and slept == [0.5, 1.5]


def test_never_up_and_always_slow_is_down():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    p, _ = planner(handler)
    assert p.available() is False


def test_down_is_checked_again_sooner_than_up():
    n = []

    def handler(request):
        n.append(1)
        raise httpx.ConnectError("refused", request=request)
    p, _ = planner(handler)
    now = [0.0]
    p._clock = lambda: now[0]
    assert not p.available()
    now[0] += 5
    assert not p.available() and len(n) == 1
    now[0] += 6
    assert not p.available() and len(n) == 2


class _SlowTags(http.server.BaseHTTPRequestHandler):
    delay = 0.0

    def do_GET(self):  # noqa: N802
        time.sleep(type(self).delay)
        body = json.dumps(TAGS).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def slow_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowTags)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_a_real_server_slower_than_the_first_try(slow_server):
    _SlowTags.delay = 0.4
    p = OllamaPlanner(host=f"http://127.0.0.1:{slow_server.server_address[1]}")
    p.UP_TRIES = (0.1, 2.0)          # scaled down: the first try is shorter than the server takes
    p.UP_BACKOFF = (0.05,)
    assert p.available() is True


class _Down:
    name = "ollama"

    def available(self):
        return False

    def plan(self, *a, **k):
        raise AssertionError("not called while down")

    replan = plan


def test_the_user_hears_once_that_the_llm_is_down():
    b = SimBackend()
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[]), "ollama": _Down()},
                  registry=cli.make_registry(b, "normal"), mode="auto")
    first = agent.handle("could you sort out my desktop so it looks less messy")
    assert first.spoken_reply.endswith(LLM_DOWN_NOTE) and getattr(first, "llm_down", False)
    second = agent.handle("could you tidy the rest of my files in some sensible way")
    assert LLM_DOWN_NOTE not in second.spoken_reply and getattr(second, "llm_down", False)


def test_a_rules_turn_doesnt_mention_it():
    b = SimBackend()
    agent = Agent(router=cli.make_router(), planners={"rules": RulePlanner(folders=[]), "ollama": _Down()},
                  registry=cli.make_registry(b, "normal"), mode="auto")
    r = agent.handle("open safari")
    assert LLM_DOWN_NOTE not in r.spoken_reply
