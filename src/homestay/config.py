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


@dataclass(frozen=True)
class Settings:
    model_extract: str = os.environ.get("HOMESTAY_MODEL_EXTRACT", "claude-haiku-5-5")
    model_reply: str = os.environ.get("HOMESTAY_MODEL_REPLY", "claude-haiku-5-5")
    data_dir: Path = Path(os.environ.get("HOMESTAY_DATA_DIR", ROOT / "data"))
    log_dir: Path = Path(os.environ.get("HOMESTAY_LOG_DIR", ROOT / "logs"))

    call_timeout_s: float = 4.0
    retry_backoff_s: float = 0.25
    extract_max_tokens: int = 160
    reply_max_tokens: int = 120
    reply_temperature: float = 0.3

    max_msg_chars: int = 600
    history_len: int = 6

    # USD per million tokens. ASSUMED (Haiku-class list prices) - verify against your price list.
    price_in: float = _env_float("HOMESTAY_PRICE_IN", 1.00)
    price_out: float = _env_float("HOMESTAY_PRICE_OUT", 5.00)
    price_cache_read: float = _env_float("HOMESTAY_PRICE_CACHE_READ", 0.10)
    price_cache_write: float = _env_float("HOMESTAY_PRICE_CACHE_WRITE", 1.25)

    # Weekday numbers (Mon=0) whose NIGHT is priced as a weekend night: Friday and Saturday.
    weekend_nights: frozenset[int] = frozenset({4, 5})


SETTINGS = Settings()


def today() -> date:
    """Today in Asia/Kolkata. HOMESTAY_TODAY pins it for repeatable evals."""
    pinned = os.environ.get("HOMESTAY_TODAY")
    if pinned:
        return date.fromisoformat(pinned)
    return datetime.now(TZ).date()
