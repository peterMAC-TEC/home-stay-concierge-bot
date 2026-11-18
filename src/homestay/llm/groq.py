"""Groq backend (OpenAI-compatible chat completions) over one pooled httpx client.

Reasoning models (gpt-oss, qwen): reasoning is set to its lowest allowed level and hidden from the
output; reasoning tokens still count against max tokens, so `reasoning_headroom` is added.
Prompt caching is automatic on gpt-oss: keep static content first (it is) and read cached_tokens.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

import httpx

from homestay.config import SETTINGS, ModelSpec, Settings
from homestay.llm.client import LLMResult, LLMUnavailable, cost_of
from homestay.metrics import CallRecord, Metrics

log = logging.getLogger("homestay.llm")
URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqClient:
    def __init__(self, metrics: Metrics, settings: Settings = SETTINGS, spec: ModelSpec | None = None) -> None:
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise RuntimeError("GROQ_API_KEY is not set")
        self.s, self.metrics = settings, metrics
        self.spec = spec or ModelSpec("groq", "openai/gpt-oss-120b", reasoning_effort="low", reasoning_headroom=320)
        self.max_attempts = 2
        self._http = httpx.AsyncClient(
            headers={"authorization": f"Bearer {key}", "content-type": "application/json"},
            timeout=settings.call_timeout_s,
            limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=300),
        )  # one pooled client, reused; the key is a header and is never logged
        self._optional = {"temperature", "reasoning"}  # dropped for the process if the API rejects them

    async def warm(self) -> None:
        try:
            await asyncio.wait_for(self._http.get("https://api.groq.com/openai/v1/models"), timeout=3)
        except Exception:  # noqa: BLE001 - best effort only
            pass

    def _body(self, model, system, messages, max_tokens, temperature, tools, tool_choice) -> dict[str, Any]:
        msgs = [{"role": "system", "content": "\n\n".join(b["text"] for b in system)}]
        msgs += [{"role": m["role"], "content": m["content"]} for m in messages]
        headroom = self.spec.reasoning_headroom if "reasoning" in self._optional else 0
        body: dict[str, Any] = {"model": model, "messages": msgs, "max_completion_tokens": max_tokens + headroom}
        if "temperature" in self._optional:
            body["temperature"] = temperature
        if self.spec.reasoning_effort and "reasoning" in self._optional:
            body["reasoning_effort"] = self.spec.reasoning_effort
            if model.startswith("openai/gpt-oss"):
                body["include_reasoning"] = False
        if tools:
            body["tools"] = [
                {"type": "function",
                 "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
                for t in tools
            ]  # fmt: skip
            if tool_choice and tool_choice.get("type") == "tool":
                body["tool_choice"] = {"type": "function", "function": {"name": tool_choice["name"]}}
        return body

    async def call(
        self, *, purpose: str, system: list[dict[str, Any]], messages: list[dict[str, Any]],
        max_tokens: int, temperature: float, model: str | None = None, tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | None = None, stub: Any = None,
    ) -> LLMResult:  # fmt: skip
        del stub
        model = model or self.spec.model
        started = time.perf_counter()
        last_err: Exception | None = None
        attempt = 0
        for _ in range(4):  # extra loops only to drop a parameter the API rejected
            body = self._body(model, system, messages, max_tokens, temperature, tools, tool_choice)
            attempt += 1
            try:
                resp = await asyncio.wait_for(self._http.post(URL, json=body), self.s.call_timeout_s)
            except (TimeoutError, httpx.TransportError) as e:
                last_err = e
                log.warning("%s attempt %d failed: %s", purpose, attempt, type(e).__name__)
                if attempt >= self.max_attempts:
                    break
                await asyncio.sleep(self.s.retry_backoff_s)
                continue
            sc = resp.status_code
            if sc == 429:
                retry = float(resp.headers.get("retry-after", 0) or 0)
                raise LLMUnavailable(f"{purpose}: rate limited", rate_limited=True, retry_after=retry)
            if sc in (401, 403):
                raise LLMUnavailable(f"{purpose}: API key rejected (HTTP {sc})", fatal=True)
            if sc == 400:
                msg = resp.text.lower()
                if "tool_use_failed" in msg or "failed to call a function" in msg:
                    last_err = RuntimeError("tool_use_failed")  # the model garbled the call: worth a retry
                    log.warning("%s attempt %d: model produced a malformed tool call", purpose, attempt)
                    if attempt >= self.max_attempts:
                        break
                    continue
                rejected = {p for p in self._optional if p in msg}
                if rejected:
                    self._optional -= rejected
                    attempt -= 1
                    log.warning("model rejected %s; sending requests without it from now on", sorted(rejected))
                    continue
                raise LLMUnavailable(f"{purpose}: bad request: {resp.text[:200]}", fatal=True)
            if sc >= 400:  # 5xx
                last_err = RuntimeError(f"HTTP {sc}")
                log.warning("%s attempt %d failed: HTTP %s", purpose, attempt, sc)
                if attempt >= self.max_attempts:
                    break
                await asyncio.sleep(self.s.retry_backoff_s)
                continue
            return self._parse(purpose, model, resp.json(), started, attempt)
        raise LLMUnavailable(f"{purpose}: {type(last_err).__name__ if last_err else 'failed'}")

    def _parse(self, purpose: str, model: str, data: dict[str, Any], started: float, attempt: int) -> LLMResult:
        u = data.get("usage", {})
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
        i = max((u.get("prompt_tokens", 0) or 0) - cached, 0)
        o = u.get("completion_tokens", 0) or 0
        rec = CallRecord(purpose, model, i, o, cached, 0, (time.perf_counter() - started) * 1000,
                         cost_of(self.spec, i, o, cached), attempts=attempt)  # fmt: skip
        self.metrics.add_call(rec)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool = None
        for tc in msg.get("tool_calls") or []:
            try:
                tool = json.loads(tc["function"]["arguments"] or "{}")
            except (KeyError, ValueError):
                tool = None
            break
        stop = "max_tokens" if choice.get("finish_reason") == "length" else "end_turn"
        return LLMResult(text=(msg.get("content") or "").strip(), tool_input=tool, stop_reason=stop, record=rec)
