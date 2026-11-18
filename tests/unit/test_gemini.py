"""Gemini backend against a mocked HTTP transport (no network, no key)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import date

import httpx
import pytest

from homestay.config import SETTINGS, ModelSpec
from homestay.llm.client import LLMUnavailable, cached
from homestay.llm.extract import extract
from homestay.llm.gemini import GeminiClient
from homestay.llm.reply import static_prefix, write_reply
from homestay.metrics import Metrics
from homestay.models import Facts, State

URL_MARK = ":generateContent"


def reply_json(parts, finish="STOP", usage=None):
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
        "usageMetadata": usage or {"promptTokenCount": 1000, "candidatesTokenCount": 20, "cachedContentTokenCount": 400},
    }  # fmt: skip


def make(handler, monkeypatch, **settings):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    metrics = Metrics()
    spec = ModelSpec("gemini", "gemini-2.5-flash-lite", 0.10, 0.40, 0.01, 0.0)
    c = GeminiClient(metrics, dataclasses.replace(SETTINGS, retry_backoff_s=0.0, **settings), spec)
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=c._http.headers)
    return c, metrics


async def call(c, **kw):
    return await c.call(purpose="reply", model="gemini-2.5-flash-lite", system=[cached("static rules")],
                        messages=[{"role": "user", "content": "hi"}], max_tokens=50, temperature=0.3, **kw)  # fmt: skip


async def test_text_reply_usage_cost_and_request_shape(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"], seen["key"], seen["body"] = str(request.url), request.headers["x-goog-api-key"], json.loads(request.content)
        return httpx.Response(200, json=reply_json([{"text": "Hello"}]))

    c, metrics = make(handler, monkeypatch)
    res = await call(c)
    assert res.text == "Hello" and res.stop_reason == "end_turn"
    assert seen["url"].endswith("/models/gemini-2.5-flash-lite" + URL_MARK) and seen["key"] == "test-key"
    b = seen["body"]
    assert b["systemInstruction"]["parts"][0]["text"] == "static rules"
    assert b["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert b["generationConfig"] == {"maxOutputTokens": 50, "temperature": 0.3, "thinkingConfig": {"thinkingBudget": 0}}
    r = metrics.calls[0]
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens) == (600, 20, 400)  # cached tokens split out
    assert r.cost_usd == pytest.approx((600 * 0.10 + 20 * 0.40 + 400 * 0.01) / 1e6)


async def test_forced_function_call_extract(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        args = {"intents": ["rates"], "language": "hinglish", "confidence": 0.9, "guests": 4}
        return httpx.Response(200, json=reply_json([{"functionCall": {"name": "record_enquiry", "args": args}}]))

    c, _ = make(handler, monkeypatch)
    enq = await extract(c, "rate kya hai 4 log", State(), date(2026, 11, 18))
    assert enq.guests == 4 and enq.language == "hinglish"
    b = seen["body"]
    assert b["toolConfig"]["functionCallingConfig"] == {"mode": "ANY", "allowedFunctionNames": ["record_enquiry"]}
    decl = b["tools"][0]["functionDeclarations"][0]
    assert decl["name"] == "record_enquiry" and decl["parameters"]["required"] == ["intents", "language", "confidence"]
    assert b["generationConfig"]["temperature"] == 0.0


async def test_reply_prompt_has_static_first_and_never_leaks_private_data(monkeypatch, data):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=reply_json([{"text": "Which dates?"}]))

    c, _ = make(handler, monkeypatch)
    assert await write_reply(c, data, Facts(ask="dates"), State(), "rates?", "en") == "Which dates?"
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == static_prefix(data)
    blob = json.dumps(seen["body"], ensure_ascii=False).lower()
    assert "floor_price" not in blob and "max_total_discount" not in blob and "98450" not in blob


async def test_thought_parts_are_ignored_and_max_tokens_is_trimmed(monkeypatch, data):
    def handler(request):
        parts = [{"text": "secret reasoning", "thought": True},
                 {"text": "Jasmine Room is ₹7,000 for 2 nights. Shall I also tell you about"}]  # fmt: skip
        return httpx.Response(200, json=reply_json(parts, finish="MAX_TOKENS"))

    c, _ = make(handler, monkeypatch)
    assert await write_reply(c, data, Facts(), State(), "hi", "en") == "Jasmine Room is ₹7,000 for 2 nights."


async def test_blocked_or_empty_response_gives_empty_text_not_a_crash(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    c, _ = make(handler, monkeypatch)
    res = await call(c)
    assert res.text == "" and res.tool_input is None


async def test_one_retry_after_timeout_then_success(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        if n["calls"] == 1:
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, json=reply_json([{"text": "ok"}]))

    c, metrics = make(handler, monkeypatch)
    assert (await call(c)).text == "ok" and n["calls"] == 2 and metrics.calls[0].attempts == 2


@pytest.mark.parametrize("status", [500, 503])
async def test_retryable_status_then_unavailable(monkeypatch, status):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        return httpx.Response(status, json={"error": {"message": "busy"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)
    assert n["calls"] == 2


async def test_429_fails_over_immediately_and_is_flagged_rate_limited(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        return httpx.Response(429, json={"error": {"message": "quota"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable) as e:
        await call(c)
    assert e.value.rate_limited and n["calls"] == 1  # no pointless retry on an exhausted quota


async def test_missing_model_is_fatal_not_retried(monkeypatch):
    def handler(request):
        return httpx.Response(404, json={"error": {"message": "no longer available to new users"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable) as e:
        await call(c)
    assert e.value.fatal


async def test_bad_key_fails_fast_without_retry(monkeypatch):
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        return httpx.Response(403, json={"error": {"message": "API key not valid"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable, match="key rejected"):
        await call(c)
    assert n["calls"] == 1


async def test_hard_timeout_per_call(monkeypatch):
    async def handler(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=reply_json([{"text": "late"}]))

    c, _ = make(handler, monkeypatch, call_timeout_s=0.05)
    started = asyncio.get_running_loop().time()
    with pytest.raises(LLMUnavailable):
        await call(c)
    assert asyncio.get_running_loop().time() - started < 0.5


@pytest.mark.parametrize("param,field", [("thinking", "thinkingConfig"), ("temperature", "temperature")])
async def test_rejected_optional_param_is_dropped_and_remembered(monkeypatch, param, field):
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body["generationConfig"])
        if field in body["generationConfig"]:
            return httpx.Response(400, json={"error": {"message": f"Unknown field {param} not supported"}})
        return httpx.Response(200, json=reply_json([{"text": "fine"}]))

    c, metrics = make(handler, monkeypatch)
    assert (await call(c)).text == "fine" and field not in bodies[1]
    assert metrics.calls[0].attempts == 1  # dropping a param is not a network retry
    other = "temperature" if field == "thinkingConfig" else "thinkingConfig"
    assert other in bodies[1]
    await call(c)
    assert field not in bodies[2]


async def test_other_bad_requests_fail_safe(monkeypatch):
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "model not found"}})

    c, _ = make(handler, monkeypatch)
    with pytest.raises(LLMUnavailable):
        await call(c)


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        GeminiClient(Metrics())
