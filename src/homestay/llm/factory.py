"""Pick the model backend: StubClient for --dry-run, else the configured provider."""

from __future__ import annotations

from homestay.config import SETTINGS
from homestay.metrics import Metrics


def make_client(metrics: Metrics, dry_run: bool = False):
    if dry_run:
        from homestay.llm.stub import StubClient

        return StubClient(metrics)
    if SETTINGS.provider == "gemini":
        from homestay.llm.gemini import GeminiClient

        return GeminiClient(metrics)
    if SETTINGS.provider == "anthropic":
        from homestay.llm.client import LLMClient

        return LLMClient(metrics)
    raise RuntimeError(f"unknown HOMESTAY_PROVIDER {SETTINGS.provider!r} (use anthropic or gemini)")
