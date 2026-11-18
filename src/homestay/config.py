"""All tunables. Model IDs live ONLY here (env-overridable)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("Asia/Kolkata")


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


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


def _pick_provider() -> str:
    """HOMESTAY_PROVIDER wins; otherwise whichever API key is present (Anthropic first)."""
    if p := os.environ.get("HOMESTAY_PROVIDER"):
        return p.lower()
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    return "anthropic"


PROVIDER = _pick_provider()

# Per-provider defaults. Model IDs live ONLY here; prices are USD per million tokens and ASSUMED
# (verify against the provider's price list, or override with the HOMESTAY_PRICE_* env vars).
_DEFAULTS = {
    "anthropic": {"model": "claude-haiku-5-5", "in": 1.00, "out": 5.00, "cr": 0.10, "cw": 1.25},
    "gemini": {"model": "gemini-2.5-flash-lite", "in": 0.10, "out": 0.40, "cr": 0.01, "cw": 0.0},
}
_D = _DEFAULTS.get(PROVIDER, _DEFAULTS["anthropic"])


@dataclass(frozen=True)
class Settings:
    provider: str = PROVIDER
    model_extract: str = os.environ.get("HOMESTAY_MODEL_EXTRACT", _D["model"])
    model_reply: str = os.environ.get("HOMESTAY_MODEL_REPLY", _D["model"])
    data_dir: Path = Path(os.environ.get("HOMESTAY_DATA_DIR", ROOT / "data"))
    log_dir: Path = Path(os.environ.get("HOMESTAY_LOG_DIR", ROOT / "logs"))

    call_timeout_s: float = 4.0
    retry_backoff_s: float = 0.25
    extract_max_tokens: int = 160
    reply_max_tokens: int = 120
    reply_temperature: float = 0.3

    max_msg_chars: int = 600
    history_len: int = 6

    price_in: float = _env_float("HOMESTAY_PRICE_IN", _D["in"])
    price_out: float = _env_float("HOMESTAY_PRICE_OUT", _D["out"])
    price_cache_read: float = _env_float("HOMESTAY_PRICE_CACHE_READ", _D["cr"])
    price_cache_write: float = _env_float("HOMESTAY_PRICE_CACHE_WRITE", _D["cw"])

    # Weekday numbers (Mon=0) whose NIGHT is priced as a weekend night: Friday and Saturday.
    weekend_nights: frozenset[int] = frozenset({4, 5})


SETTINGS = Settings()


def today() -> date:
    """Today in Asia/Kolkata. HOMESTAY_TODAY pins it for repeatable evals."""
    pinned = os.environ.get("HOMESTAY_TODAY")
    if pinned:
        return date.fromisoformat(pinned)
    return datetime.now(TZ).date()
