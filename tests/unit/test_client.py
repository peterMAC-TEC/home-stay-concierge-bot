"""The live LLM client, exercised against a mocked HTTP transport (no network, no API key)."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import anthropic
import httpx2 as httpx  # the installed Anthropic SDK (2.x) is built on httpx2, not httpx
import pytest

from homestay.config import SETTINGS
from homestay.llm.client import LLMClient, LLMUnavailable, cached
from homestay.llm.extract import TOOL, extract
from homestay.llm.reply import static_prefix, write_reply
from homestay.metrics import Metrics
from homestay.models import Facts, State


def message(content, usage=None, stop="end_turn"):
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
        "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": usage or {"input_tokens": 100, "output_tokens": 20,
                           "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0},
    }  # fmt: skip


def make(handler, monkeypatch, **settings):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    metrics = Metrics()
    prices = dict(price_in=1.0, price_out=5.0, price_cache_read=0.10, price_cache_write=1.25)
    c = LLMClient(metrics, dataclasses.replace(SETTINGS, retry_backoff_s=0.0, **prices, **settings))
    c._c = anthropic.AsyncAnthropic(
        api_key="t", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return c, metrics


async def call(c, **kw):
    return await c.call(purpose="reply", model="claude-haiku-5-5", system=[cached("static")],
                        messages=[{"role": "user", "content": "hi"}], max_tokens=50, temperature=0.3, **kw)  # fmt: skip


async def test_success_parses_text_usage_cost_and_cache_tokens(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=message([{"type": "text", "text": "Hello"}]))

    c, metrics = make(handler, monkeypatch)
    res = await call(c)
    assert res.text == "Hello"
    r = metrics.calls[0]
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (100, 20, 50, 0)
    assert r.cost_usd == pytest.approx((100 * 1.0 + 20 * 5.0 + 50 * 0.10) / 1e6)
    b = seen["body"]
    assert b["model"] == "claude-haiku-5-5" and b["temperature"] == 0.3 and b["max_tokens"] == 50
    assert b["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert b["thinking"] == {"type": "disabled"}  # no extended thinking


async def test_forced_tool_call_is_parsed(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        block = {"type": "tool_use", "id": "t1", "name": "record_enquiry",
                 "input": {"intents": ["rates"], "language": "en", "confidence": 0.9, "guests": 4}}  # fmt: skip
        return httpx.Response(200, json=message([block], stop="tool_use"))

    from datetime import date

    c, _ = make(handler, monkeypatch)
    enq = await extract(c, "rates for 4?", State(), date(2026, 11, 18))
    assert enq.guests == 4 and enq.intents == ["rates"]
    b = seen["body"]
    assert b["tool_choice"] == {"type": "tool", "name": "record_enquiry"} and b["temperature"] == 0.0
    assert b["tools"][0]["name"] == TOOL["name"] and b["max_tokens"] == SETTINGS.extract_max_tokens
    assert "<guest_message>" in b["messages"][0]["content"] and "2026-11-18" in b["messages"][0]["content"]


async def test_reply_prompt_puts_static_first_and_dynamic_last(monkeypatch, data):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=message([{"type": "text", "text": "Which dates?"}]))

    c, _ = make(handler, monkeypatch)
    out = await write_reply(c, data, Facts(ask="dates"), State(guests=4), "rates?", "en")
    assert out == "Which dates?"
    system = seen["body"]["system"][0]
    assert system["text"] == static_prefix(data) and "cache_control" in system
    assert "Lunch is ₹400" in system["text"]  # rules.md is in the cacheable prefix
    user = seen["body"]["messages"][0]["content"]
    assert user.index("<facts>") < user.index("<guest_message>")
    # The owner's discount limits and floor price must never reach a prompt.
    blob = json.dumps(seen["body"], ensure_ascii=False).lower()
    assert "floor_price" not in blob and "max_total_discount" not in blob and "98450" not in blob


async def test_one_retry_after_a_timeout_then_success(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        if n["calls"] == 1:
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, json=message([{"type": "text", "text": "ok"}]))

    c, metrics = make(handler, monkeypatch)
    res = await call(c)
    assert res.text == "ok" and n["calls"] == 2 and metrics.calls[0].attempts == 2


async def test_two_failures_raise_llm_unavailable(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("down")

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)


async def test_hard_timeout_per_call(monkeypatch):
    async def handler(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=message([{"type": "text", "text": "late"}]))

    c, _ = make(handler, monkeypatch, call_timeout_s=0.05)
    started = asyncio.get_running_loop().time()
    with pytest.raises(LLMUnavailable):
        await call(c)
    assert asyncio.get_running_loop().time() - started < 0.5  # two 50 ms attempts, not 2 s


async def test_server_error_is_retried_then_unavailable(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        return httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)
    assert n["calls"] == 2


async def test_model_that_rejects_temperature_is_retried_without_it(monkeypatch):
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "temperature" in body:
            err = {"type": "invalid_request_error", "message": "`temperature` is not supported for this model"}
            return httpx.Response(400, json={"type": "error", "error": err})
        return httpx.Response(200, json=message([{"type": "text", "text": "fine"}]))

    c, _ = make(handler, monkeypatch)
    assert (await call(c)).text == "fine"
    assert "temperature" in bodies[0] and "temperature" not in bodies[1]
    assert (await call(c)).text == "fine" and "temperature" not in bodies[2]  # remembered
    assert bodies[1]["thinking"] == {"type": "disabled"}  # only the rejected param was dropped


async def test_model_that_rejects_thinking_param_is_retried_without_it(monkeypatch):
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "thinking" in body:
            err = {"type": "invalid_request_error", "message": "thinking.type: disabled is not allowed"}
            return httpx.Response(400, json={"type": "error", "error": err})
        return httpx.Response(200, json=message([{"type": "text", "text": "fine"}]))

    c, metrics = make(handler, monkeypatch)
    assert (await call(c)).text == "fine" and "thinking" not in bodies[1] and "temperature" in bodies[1]
    assert metrics.calls[0].attempts == 1  # dropping a param is not a network retry


async def test_other_bad_requests_fail_safe(monkeypatch):
    def handler(request):
        err = {"type": "invalid_request_error", "message": "model: not found"}
        return httpx.Response(400, json={"type": "error", "error": err})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)


async def test_max_tokens_cut_is_trimmed_to_a_whole_sentence(monkeypatch, data):
    def handler(request):
        text = "Jasmine Room is ₹7,000 for 2 nights. Shall I also tell you about"
        return httpx.Response(200, json=message([{"type": "text", "text": text}], stop="max_tokens"))

    c, _ = make(handler, monkeypatch)
    out = await write_reply(c, data, Facts(), State(), "hi", "en")
    assert out == "Jasmine Room is ₹7,000 for 2 nights."


def test_missing_api_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        LLMClient(Metrics())
