"""Build the model backend: StubClient for --dry-run, else the configured fallback chain."""

from __future__ import annotations

import logging
import time
from typing import Any

from homestay.config import SETTINGS, ModelSpec, Settings, chain_specs
from homestay.llm.client import LLMResult, LLMUnavailable
from homestay.metrics import Metrics

log = logging.getLogger("homestay.llm")


class FallbackClient:
    """Try backends in order. One that fails or rate-limits is skipped for a cooldown, so following
    messages go straight to the next one instead of waiting on it again. Non-last backends get a single
    attempt (fail over fast); the last one keeps the normal retry."""

    def __init__(self, backends: list[Any], settings: Settings = SETTINGS) -> None:
        self.backends, self.s = backends, settings
        self._until: dict[int, float] = {}
        for b in backends[:-1]:
            b.max_attempts = 1

    @property
    def specs(self) -> list[ModelSpec]:
        return [b.spec for b in self.backends]

    async def warm(self) -> None:
        await self.backends[0].warm()

    def _order(self) -> list[Any]:
        now = time.monotonic()
        ready = [b for b in self.backends if self._until.get(id(b), 0) <= now]
        if ready:
            return ready
        return [min(self.backends, key=lambda b: self._until.get(id(b), 0))]  # all cooling: try the soonest

    def _cool(self, b: Any, e: LLMUnavailable) -> None:
        if e.fatal:
            secs = self.s.cooldown_fatal_s
        elif e.rate_limited:
            secs = self.s.cooldown_rate_limit_s  # provider gave no retry-after
            if e.retry_after:  # honour it: a daily-quota 429 can ask for hours, so do not poll it every 30 s
                secs = min(max(e.retry_after, 1.0), 3600.0)
        else:
            secs = self.s.cooldown_error_s
        self._until[id(b)] = time.monotonic() + secs
        log.warning("backend %s unavailable (%s); skipping it for %.0fs", b.spec.label, e, secs)

    async def call(self, **kw: Any) -> LLMResult:
        last: LLMUnavailable | None = None
        for b in self._order():
            try:
                res = await b.call(**kw)
            except LLMUnavailable as e:
                self._cool(b, e)
                last = e
                continue
            if res.record and b is not self.backends[0]:
                log.info("answered by fallback %s", b.spec.label)
            return res
        raise last or LLMUnavailable("no backend available")


def make_client(metrics: Metrics, dry_run: bool = False):
    if dry_run:
        from homestay.llm.stub import StubClient

        return StubClient(metrics)
    backends: list[Any] = []
    for spec in chain_specs():
        if spec.provider == "groq":
            from homestay.llm.groq import GroqClient

            backends.append(GroqClient(metrics, spec=spec))
        elif spec.provider == "gemini":
            from homestay.llm.gemini import GeminiClient

            backends.append(GeminiClient(metrics, spec=spec))
        elif spec.provider == "anthropic":
            from homestay.llm.client import LLMClient

            backends.append(LLMClient(metrics, spec=spec))
    if not backends:
        raise RuntimeError("no API key found: set GROQ_API_KEY, GEMINI_API_KEY or ANTHROPIC_API_KEY in .env")
    return backends[0] if len(backends) == 1 else FallbackClient(backends)


def describe(client: Any) -> str:
    specs = client.specs if hasattr(client, "specs") else [client.spec] if hasattr(client, "spec") else []
    return " -> ".join(s.label for s in specs) or "stub"
