"""One async Anthropic client for the whole process. 4 s timeout, one retry, cost accounting."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

from homestay.config import SETTINGS, Settings
from homestay.metrics import CallRecord, Metrics

log = logging.getLogger("homestay.llm")


class LLMUnavailable(Exception):
    """The model could not be reached in time. The caller sends the safe holding message."""


@dataclass
class LLMResult:
    text: str = ""
    tool_input: dict[str, Any] | None = None
    stop_reason: str | None = None
    record: CallRecord | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def cached(text: str) -> dict[str, Any]:
    """A system block marked cacheable. Static content must come first in the prompt."""
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}


class LLMClient:
    def __init__(self, metrics: Metrics, settings: Settings = SETTINGS) -> None:
        import anthropic

        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set (put it in .env), or run with --dry-run")
        self._anthropic = anthropic
        # One AsyncAnthropic == one pooled httpx client, reused for every call.
        self._c = anthropic.AsyncAnthropic(api_key=key, timeout=settings.call_timeout_s, max_retries=0)
        self.s = settings
        self.metrics = metrics
        # Optional request params. The 2.x SDK's create() has no `temperature` argument, so it goes in
        # extra_body; if the API rejects either one we drop it for the rest of the process (and log it).
        self._optional = {"temperature", "thinking"}

    async def warm(self) -> None:
        """Open the TLS connection before the first guest message (free GET, no tokens)."""
        try:
            await asyncio.wait_for(self._c.models.list(limit=1), timeout=3)
        except Exception:  # noqa: BLE001 - best effort only
            pass

    def _cost(self, i: int, o: int, cr: int, cw: int) -> float:
        s = self.s
        return (i * s.price_in + o * s.price_out + cr * s.price_cache_read + cw * s.price_cache_write) / 1e6

    async def call(
        self, *, purpose: str, model: str, system: list[dict[str, Any]], messages: list[dict[str, Any]],
        max_tokens: int, temperature: float, tools: list[dict[str, Any]] | None = None,
        tool_choice: dict[str, Any] | None = None, stub: Any = None,
    ) -> LLMResult:  # fmt: skip
        del stub  # only the dry-run client uses it
        started = time.perf_counter()
        last_err: Exception | None = None
        attempt = 0  # network attempts: the first try plus ONE retry
        for _ in range(4):  # extra loops only to drop a parameter the API rejected
            kwargs: dict[str, Any] = dict(model=model, system=system, messages=messages, max_tokens=max_tokens)
            if "temperature" in self._optional:
                kwargs["extra_body"] = {"temperature": temperature}
            if "thinking" in self._optional:
                kwargs["thinking"] = {"type": "disabled"}  # no extended thinking: it costs latency
            if tools:
                kwargs.update(tools=tools, tool_choice=tool_choice)
            attempt += 1
            try:
                resp = await asyncio.wait_for(self._c.messages.create(**kwargs), self.s.call_timeout_s)
            except self._anthropic.BadRequestError as e:
                rejected = {p for p in self._optional if p in str(e).lower()}
                if rejected:
                    self._optional -= rejected
                    attempt -= 1
                    log.warning("model rejected %s; sending requests without it from now on", sorted(rejected))
                    continue
                raise LLMUnavailable(f"{purpose}: bad request: {e}") from e
            except (TimeoutError, self._anthropic.APIError) as e:
                last_err = e
                log.warning("%s attempt %d failed: %s", purpose, attempt, type(e).__name__)
                if attempt >= 2:
                    break
                await asyncio.sleep(self.s.retry_backoff_s)
                continue
            u = resp.usage
            i, o = u.input_tokens, u.output_tokens
            cr = getattr(u, "cache_read_input_tokens", 0) or 0
            cw = getattr(u, "cache_creation_input_tokens", 0) or 0
            rec = CallRecord(purpose, model, i, o, cr, cw, (time.perf_counter() - started) * 1000,
                             self._cost(i, o, cr, cw), attempts=attempt)  # fmt: skip
            self.metrics.add_call(rec)
            text = "".join(b.text for b in resp.content if b.type == "text")
            tool = next((b.input for b in resp.content if b.type == "tool_use"), None)
            return LLMResult(text=text, tool_input=tool, stop_reason=resp.stop_reason, record=rec)
        raise LLMUnavailable(f"{purpose}: {type(last_err).__name__ if last_err else 'failed'}")
