"""Groq backend and the fallback chain, against mocked HTTP (no network, no keys)."""

from __future__ import annotations

import dataclasses
import json
import time
from datetime import date

import httpx
import pytest

from homestay import config
from homestay.config import SETTINGS, ModelSpec, spec_for
from homestay.llm.client import LLMResult, LLMUnavailable, cached
from homestay.llm.extract import extract
from homestay.llm.factory import FallbackClient, describe, make_client
from homestay.llm.groq import GroqClient
from homestay.llm.reply import write_reply
from homestay.metrics import Metrics
from homestay.models import Facts, State

OSS = spec_for("groq", "openai/gpt-oss-120b")


def completion(content=None, tool_args=None, finish="stop", usage=None):
    msg: dict = {"role": "assistant", "content": content}
    if tool_args is not None:
        fn = {"name": "record_enquiry", "arguments": json.dumps(tool_args)}
        msg["tool_calls"] = [{"id": "c1", "type": "function", "function": fn}]
    default_usage = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 600}}
    return {"choices": [{"message": msg, "finish_reason": finish}], "usage": usage or default_usage}


def make(handler, monkeypatch, spec=OSS, **settings):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    metrics = Metrics()
    c = GroqClient(metrics, dataclasses.replace(SETTINGS, retry_backoff_s=0.0, **settings), spec)
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=c._http.headers)
    return c, metrics


async def call(c, **kw):
    return await c.call(
        purpose="reply", system=[cached("static rules")], messages=[{"role": "user", "content": "hi"}],
        max_tokens=120, temperature=0.3, **kw,
    )  # fmt: skip


async def test_request_shape_for_reasoning_model_and_usage_with_cache(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"], seen["auth"] = json.loads(request.content), request.headers["authorization"]
        return httpx.Response(200, json=completion("Hello"))

    c, metrics = make(handler, monkeypatch)
    assert (await call(c)).text == "Hello"
    b = seen["body"]
    assert seen["auth"] == "Bearer gsk_test" and b["model"] == "openai/gpt-oss-120b"
    assert b["reasoning_effort"] == "low" and b["include_reasoning"] is False and b["temperature"] == 0.3
    assert b["max_completion_tokens"] == 120 + 320  # headroom: reasoning tokens count against the limit
    assert b["messages"][0] == {"role": "system", "content": "static rules"}
    r = metrics.calls[0]
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (400, 100, 600)  # cached tokens split out
    assert r.cost_usd == pytest.approx((400 * 0.15 + 100 * 0.60 + 600 * 0.075) / 1e6)


async def test_forced_tool_call_extract(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        args = {"intents": ["rates"], "language": "en", "confidence": 0.9, "guests": 4}
        return httpx.Response(200, json=completion(tool_args=args))

    c, _ = make(handler, monkeypatch)
    enq = await extract(c, "rates for 4?", State(), date(2026, 11, 18))
    assert enq.guests == 4
    b = seen["body"]
    assert b["tool_choice"] == {"type": "function", "function": {"name": "record_enquiry"}}
    assert b["tools"][0]["function"]["name"] == "record_enquiry" and b["temperature"] == 0.0


async def test_qwen_gets_reasoning_none_and_no_include_reasoning(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=completion("ok"))

    c, _ = make(handler, monkeypatch, spec=spec_for("groq", "qwen/qwen3.8-27b"))
    await call(c)
    assert seen["body"]["reasoning_effort"] == "none" and "include_reasoning" not in seen["body"]
    assert seen["body"]["max_completion_tokens"] == 120


async def test_reply_prompt_never_leaks_private_data(monkeypatch, data):
    seen = {}

    def handler(request):
        seen["raw"] = request.content.decode()
        return httpx.Response(200, json=completion("Which dates?"))

    c, _ = make(handler, monkeypatch)
    assert await write_reply(c, data, Facts(ask="dates"), State(), "rates?", "en") == "Which dates?"
    low = seen["raw"].lower()
    assert "floor_price" not in low and "max_total_discount" not in low and "98450" not in low


async def test_length_finish_is_trimmed_to_a_sentence(monkeypatch, data):
    def handler(request):
        text = "Jasmine Room is ₹7,000. Shall I also tell you about"
        return httpx.Response(200, json=completion(text, finish="length"))

    c, _ = make(handler, monkeypatch)
    assert await write_reply(c, data, Facts(), State(), "hi", "en") == "Jasmine Room is ₹7,000."


async def test_429_is_flagged_with_retry_after(monkeypatch):
    def handler(request):
        return httpx.Response(429, headers={"retry-after": "12"}, json={"error": {"message": "limit"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable) as e:
        await call(c)
    assert e.value.rate_limited and e.value.retry_after == 12


async def test_malformed_tool_call_is_retried_once(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        if n["calls"] == 1:
            err = {"message": "tool call validation failed", "code": "tool_use_failed"}
            return httpx.Response(400, json={"error": err})
        return httpx.Response(200, json=completion("fine"))

    c, metrics = make(handler, monkeypatch)
    assert (await call(c)).text == "fine" and n["calls"] == 2 and metrics.calls[0].attempts == 2


async def test_rejected_param_is_dropped_and_remembered(monkeypatch):
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "reasoning_effort is not supported"}})
        return httpx.Response(200, json=completion("fine"))

    c, _ = make(handler, monkeypatch)
    assert (await call(c)).text == "fine" and "reasoning_effort" not in bodies[1]
    assert bodies[1]["max_completion_tokens"] == 120  # headroom dropped together with reasoning
    await call(c)
    assert "reasoning_effort" not in bodies[2]


@pytest.mark.parametrize("status", [401, 400])
async def test_bad_key_and_bad_request_are_fatal(monkeypatch, status):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": "nope"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable) as e:
        await call(c)
    assert e.value.fatal


async def test_timeout_retries_once_then_unavailable(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        raise httpx.ConnectTimeout("slow")

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)
    assert n["calls"] == 2


# ---- fallback chain -----------------------------------------------------------------------------


class Fake:
    """A backend whose behaviour a test controls."""

    def __init__(self, label, outcome):
        self.spec = ModelSpec("fake", label)
        self.outcome, self.calls, self.max_attempts = outcome, 0, 2

    async def warm(self):
        return None

    async def call(self, **kw):
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return LLMResult(text=self.outcome)


async def test_chain_uses_first_backend_when_healthy():
    a, b = Fake("a", "from a"), Fake("b", "from b")
    assert (await FallbackClient([a, b]).call()).text == "from a" and b.calls == 0


async def test_chain_fails_over_and_skips_a_rate_limited_backend_afterwards():
    a, b = Fake("a", LLMUnavailable("limit", rate_limited=True, retry_after=5)), Fake("b", "from b")
    chain = FallbackClient([a, b])
    assert (await chain.call()).text == "from b"
    assert (await chain.call()).text == "from b"
    assert a.calls == 1  # second message went straight to b: no time wasted on the limited backend


async def test_chain_retries_a_backend_after_its_cooldown_ends():
    a, b = Fake("a", LLMUnavailable("blip")), Fake("b", "from b")
    chain = FallbackClient([a, b], dataclasses.replace(SETTINGS, cooldown_error_s=0.05))
    await chain.call()
    a.outcome = "from a"
    time.sleep(0.08)
    assert (await chain.call()).text == "from a"


async def test_chain_raises_only_when_every_backend_fails():
    chain = FallbackClient([Fake("a", LLMUnavailable("x")), Fake("b", LLMUnavailable("y", fatal=True))])
    with pytest.raises(LLMUnavailable):
        await chain.call()
    with pytest.raises(LLMUnavailable):  # all cooling down: still tries the soonest, does not hang or crash
        await chain.call()


def test_non_last_backends_fail_over_fast():
    a, b, c = Fake("a", "x"), Fake("b", "x"), Fake("c", "x")
    FallbackClient([a, b, c])
    assert (a.max_attempts, b.max_attempts, c.max_attempts) == (1, 1, 2)


def test_chain_is_built_from_available_keys(monkeypatch):
    for k in ("GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("HOMESTAY_CHAIN", raising=False)
    with pytest.raises(RuntimeError, match="no API key"):
        make_client(Metrics())
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert [s.label for s in config.chain_specs()] == ["gemini:gemini-3.5-flash", "gemini:gemini-3.1-flash-lite"]
    monkeypatch.setenv("GROQ_API_KEY", "k")
    labels = [s.label for s in config.chain_specs()]
    assert labels[:2] == ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b"] and len(labels) == 5
    client = make_client(Metrics())
    assert isinstance(client, FallbackClient) and describe(client).startswith("groq:openai/gpt-oss-120b -> ")


def test_chain_can_be_overridden_by_env(monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("HOMESTAY_CHAIN", "groq:openai/gpt-oss-20b,bogus:x,gemini:gemini-3.5-flash")
    assert [s.label for s in config.chain_specs()] == ["groq:openai/gpt-oss-20b"]  # no gemini key, bogus ignored
