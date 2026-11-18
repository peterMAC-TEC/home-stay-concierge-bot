"""Gemini backend: same call() interface as the others, plain REST over one pooled httpx client.

Differences handled here: system prompt -> systemInstruction, forced tool call -> function calling
mode ANY, thinking switched off via thinkingBudget=0, implicit caching reported by
cachedContentTokenCount (there is no cache_control to set).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

import httpx

from homestay.config import SETTINGS, ModelSpec, Settings
from homestay.llm.client import LLMResult, LLMUnavailable, cost_of
from homestay.metrics import CallRecord, Metrics

log = logging.getLogger("homestay.llm")
BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiClient:
    def __init__(self, metrics: Metrics, settings: Settings = SETTINGS, spec: ModelSpec | None = None) -> None:
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self.s, self.metrics = settings, metrics
        self.spec = spec or ModelSpec("gemini", "gemini-3.1-flash-lite")
        self.max_attempts = 2
        # One AsyncClient == one pooled connection set, reused for every call. Key is a header, never logged.
        self._http = httpx.AsyncClient(
            headers={"x-goog-api-key": key, "content-type": "application/json"},
            timeout=settings.call_timeout_s,
            limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=300),
        )
        self._optional = {"temperature", "thinking"}  # dropped for the process if the API rejects them

    async def warm(self) -> None:
        """Open the TLS connection before the first guest message (free GET, no tokens)."""
        try:
            await asyncio.wait_for(self._http.get(f"{BASE}/models", params={"pageSize": 1}), timeout=3)
        except Exception:  # noqa: BLE001 - best effort only
            pass

    def _body(self, system, messages, max_tokens, temperature, tools, tool_choice) -> dict[str, Any]:
        gen: dict[str, Any] = {"maxOutputTokens": max_tokens}
        if "temperature" in self._optional:
            gen["temperature"] = temperature
        if "thinking" in self._optional:
            gen["thinkingConfig"] = {"thinkingBudget": 0}  # no thinking: it costs latency
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": "\n\n".join(b["text"] for b in system)}]},
            "contents": [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                         for m in messages],
            "generationConfig": gen,
        }  # fmt: skip
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]} for t in tools
            ]}]  # fmt: skip
            if tool_choice and tool_choice.get("type") == "tool":
                forced = {"mode": "ANY", "allowedFunctionNames": [tool_choice["name"]]}
                body["toolConfig"] = {"functionCallingConfig": forced}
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
        attempt = 0  # network attempts
        for _ in range(4):  # extra loops only to drop a parameter the API rejected
            body = self._body(system, messages, max_tokens, temperature, tools, tool_choice)
            attempt += 1
            try:
                resp = await asyncio.wait_for(
                    self._http.post(f"{BASE}/models/{model}:generateContent", json=body), self.s.call_timeout_s
                )
            except (TimeoutError, httpx.TransportError) as e:
                last_err = e
                log.warning("%s attempt %d failed: %s", purpose, attempt, type(e).__name__)
                if attempt >= self.max_attempts:
                    break
                await asyncio.sleep(self.s.retry_backoff_s)
                continue
            sc = resp.status_code
            if sc == 429:  # quota: retrying the same model right away cannot help
                raise LLMUnavailable(f"{purpose}: rate limited", rate_limited=True)
            if sc == 400:
                msg = resp.text.lower()
                rejected = {p for p in self._optional if p in msg}
                if rejected:
                    self._optional -= rejected
                    attempt -= 1
                    log.warning("model rejected %s; sending requests without it from now on", sorted(rejected))
                    continue
                raise LLMUnavailable(f"{purpose}: bad request: {resp.text[:200]}", fatal=True)
            if sc in (401, 403, 404):
                raise LLMUnavailable(f"{purpose}: HTTP {sc} (key rejected or model unavailable)", fatal=True)
            if sc >= 400:  # 5xx "high demand"
                last_err = RuntimeError(f"HTTP {sc}")
                log.warning("%s attempt %d failed: HTTP %s", purpose, attempt, sc)
                if attempt >= self.max_attempts:
                    break
                await asyncio.sleep(self.s.retry_backoff_s)
                continue
            return self._parse(purpose, model, resp.json(), started, attempt)
        raise LLMUnavailable(f"{purpose}: {type(last_err).__name__ if last_err else 'failed'}")

    def _parse(self, purpose: str, model: str, data: dict[str, Any], started: float, attempt: int) -> LLMResult:
        u = data.get("usageMetadata", {})
        cached = u.get("cachedContentTokenCount", 0) or 0
        i = max((u.get("promptTokenCount", 0) or 0) - cached, 0)
        o = (u.get("candidatesTokenCount", 0) or 0) + (u.get("thoughtsTokenCount", 0) or 0)
        rec = CallRecord(purpose, model, i, o, cached, 0, (time.perf_counter() - started) * 1000,
                         cost_of(self.spec, i, o, cached), attempts=attempt)  # fmt: skip
        self.metrics.add_call(rec)
        cand = (data.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        tool = next((p["functionCall"].get("args") or {} for p in parts if "functionCall" in p), None)
        stop = "max_tokens" if cand.get("finishReason") == "MAX_TOKENS" else "end_turn"
        return LLMResult(text=text, tool_input=tool, stop_reason=stop, record=rec)
