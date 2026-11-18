"""All tunables. Model IDs live ONLY here (env-overridable via HOMESTAY_CHAIN)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("Asia/Kolkata")


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Tiny .env loader (no extra dependency). Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()


# ---- model chain: tried in order; a failing or rate-limited entry is skipped for a cooldown -------
# Free-tier quotas are per model, so two Groq models give two token pools before Gemini is needed.
# Format: provider:model,provider:model  (providers whose API key is missing are skipped)
DEFAULT_CHAIN = (
    "groq:openai/gpt-oss-120b,"
    "groq:openai/gpt-oss-20b,"
    "groq:qwen/qwen3.8-27b,"
    "gemini:gemini-3.5-flash,"
    "gemini:gemini-3.1-flash-lite,"
    "anthropic:claude-haiku-5-5"
)

KEY_ENV = {
    "groq": ("GROQ_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
}

# USD per million tokens: (input, output, cached input, cache write). ASSUMED list prices used only
# for the cost estimate (the free tiers cost nothing). Verify and edit; unknown models use DEFAULT_PRICE.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "openai/gpt-oss-120b": (0.15, 0.60, 0.075, 0.0),
    "openai/gpt-oss-20b": (0.075, 0.30, 0.0375, 0.0),
    "qwen/qwen3.8-27b": (0.30, 0.60, 0.15, 0.0),
    "gemini-3.5-flash": (0.30, 2.50, 0.03, 0.0),
    "gemini-3.1-flash-lite": (0.10, 0.40, 0.01, 0.0),
    "claude-haiku-5-5": (1.00, 5.00, 0.10, 1.25),
}
DEFAULT_PRICE = (1.00, 5.00, 0.10, 0.0)


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    price_in: float = 1.0
    price_out: float = 5.0
    price_cache_read: float = 0.1
    price_cache_write: float = 0.0
    reasoning_effort: str | None = None  # Groq reasoning models: lowest setting that is allowed
    reasoning_headroom: int = 0  # reasoning tokens count against max tokens; add room for them

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


def spec_for(provider: str, model: str) -> ModelSpec:
    p = PRICES.get(model, DEFAULT_PRICE)
    effort, headroom = None, 0
    if provider == "groq" and model.startswith("openai/gpt-oss"):
        effort, headroom = "low", 320
    elif provider == "groq" and "qwen" in model:
        effort = "none"
    return ModelSpec(provider, model, p[0], p[1], p[2], p[3], effort, headroom)


def has_key(provider: str) -> bool:
    return any(os.environ.get(k) for k in KEY_ENV.get(provider, ()))


def chain_specs() -> list[ModelSpec]:
    raw = os.environ.get("HOMESTAY_CHAIN") or DEFAULT_CHAIN
    out: list[ModelSpec] = []
    for item in raw.split(","):
        provider, _, model = item.strip().partition(":")
        if provider in KEY_ENV and model and has_key(provider):
            out.append(spec_for(provider, model))
    return out


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path(os.environ.get("HOMESTAY_DATA_DIR", ROOT / "data"))
    log_dir: Path = Path(os.environ.get("HOMESTAY_LOG_DIR", ROOT / "logs"))

    call_timeout_s: float = 4.0
    retry_backoff_s: float = 0.25
    extract_max_tokens: int = 160
    reply_max_tokens: int = 120
    reply_temperature: float = 0.3

    max_msg_chars: int = 600
    history_len: int = 6

    # Cooldowns after a backend fails, so following messages skip it instead of waiting on it again.
    cooldown_error_s: float = 20.0
    cooldown_rate_limit_s: float = 30.0  # used when the provider gives no retry-after
    cooldown_fatal_s: float = 600.0  # bad request / bad key: not going to fix itself

    # Weekday numbers (Mon=0) whose NIGHT is priced as a weekend night: Friday and Saturday.
    weekend_nights: frozenset[int] = frozenset({4, 5})


SETTINGS = Settings()


def today() -> date:
    """Today in Asia/Kolkata. HOMESTAY_TODAY pins it for repeatable evals."""
    pinned = os.environ.get("HOMESTAY_TODAY")
    if pinned:
        return date.fromisoformat(pinned)
    return datetime.now(TZ).date()
