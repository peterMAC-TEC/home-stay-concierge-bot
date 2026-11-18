"""MODEL step (a): extract structured details. Forced tool call, temperature 0, no thinking."""

from __future__ import annotations

from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from homestay.config import SETTINGS
from homestay.llm.client import LLMClient, LLMUnavailable, cached
from homestay.models import Enquiry, Intent, State

_PROMPT = Path(__file__).parent / "prompts" / "extract_system.md"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "check_in": {"type": "string", "description": "YYYY-MM-DD"},
        "check_out": {"type": "string", "description": "YYYY-MM-DD"},
        "nights": {"type": "integer"},
        "guests": {"type": "integer", "description": "total people"},
        "pets": {"type": "boolean"},
        "room_pref": {"type": "string", "enum": ["double", "family", "cottage"]},
        "intents": {"type": "array", "items": {"type": "string", "enum": list(Intent.__args__)}},
        "language": {"type": "string", "enum": ["en", "hinglish", "kn", "other"]},
        "confidence": {"type": "number"},
        "needs_human": {"type": "boolean"},
        "month_missing": {"type": "boolean"},
    },
    "required": ["intents", "language", "confidence"],
}
TOOL = {"name": "record_enquiry", "description": "Record the extracted enquiry details.", "input_schema": SCHEMA}


@cache
def _system_text() -> str:
    return _PROMPT.read_text(encoding="utf-8")


def calendar_hint(today: date) -> str:
    """Pre-computed weekend dates so the model never does date arithmetic."""
    fri = today + timedelta(days=(4 - today.weekday()) % 7)
    out = []
    for k in (0, 1):
        f = fri + timedelta(days=7 * k)
        out.append(f"Fri {f}, Sat {f + timedelta(days=1)}, Sun {f + timedelta(days=2)}")
    return "; then ".join(out)


def christmas_week(today: date) -> str:
    """Next Christmas week (24-31 Dec), computed by code so the model never does date arithmetic."""
    y = today.year if today <= date(today.year, 12, 31) else today.year + 1
    return f"check_in {date(y, 12, 24)}, check_out {date(y, 12, 31)}"


def build_user_message(text: str, state: State, today: date) -> str:
    history = "\n".join(f"{role}: {t}" for role, t in state.history) or "(none)"
    return (
        f"TODAY: {today} ({today.strftime('%A')})\n"
        f"UPCOMING WEEKENDS: {calendar_hint(today)}\n"
        f"CHRISTMAS WEEK: {christmas_week(today)}\n"
        f"KNOWN STATE: {state.brief()}\n"
        f"RECENT MESSAGES:\n{history}\n"
        f"<guest_message>\n{text}\n</guest_message>"
    )


async def extract(client: LLMClient, text: str, state: State, today: date) -> Enquiry:
    res = await client.call(
        purpose="extract",
        system=[cached(_system_text())],
        messages=[{"role": "user", "content": build_user_message(text, state, today)}],
        max_tokens=SETTINGS.extract_max_tokens,
        temperature=0.0,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": "record_enquiry"},
        stub={"text": text, "today": today},
    )
    if not res.tool_input:
        raise LLMUnavailable("extract: no tool call returned")
    try:
        return Enquiry.model_validate(res.tool_input)
    except ValidationError as e:
        raise LLMUnavailable(f"extract: invalid output: {e.error_count()} errors") from e
