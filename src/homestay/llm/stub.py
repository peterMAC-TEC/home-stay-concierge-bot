"""Offline stand-in for the model (--dry-run and unit tests). Never used with a real API key.

Extraction: a queued fixture if one was supplied, else a small regex heuristic.
Reply: a deterministic sentence built from the FactsBundle. This checks the plumbing (workflow,
handoff, verify), NOT the real model's wording, latency or cost.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from homestay.fastpath.matcher import detect_lang
from homestay.llm.client import LLMResult
from homestay.metrics import CallRecord, Metrics
from homestay.models import Facts, inr

_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MON = "(" + "|".join(_MONTHS) + ")[a-z]*"


def _next_occurrence(day: int, month: int, today: date) -> date | None:
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d >= today:
            return d
    return None


def heuristic_extract(text: str, today: date) -> dict[str, Any]:
    t = text.lower()
    out: dict[str, Any] = {"intents": [], "language": detect_lang(text), "confidence": 0.9}
    dates: list[date] = []
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*{_MON}\b", t):
        if d := _next_occurrence(int(m.group(1)), _MONTHS.index(m.group(2)) + 1, today):
            dates.append(d)
    for m in re.finditer(rf"\b{_MON}\s+(\d{{1,2}})\b", t):
        if d := _next_occurrence(int(m.group(2)), _MONTHS.index(m.group(1)) + 1, today):
            dates.append(d)
    if "christmas week" in t:
        dates = [d for d in (_next_occurrence(24, 12, today), _next_occurrence(31, 12, today)) if d]
    dates = sorted(set(dates))
    if len(dates) >= 2:
        out["check_in"], out["check_out"] = dates[0].isoformat(), dates[-1].isoformat()
    elif len(dates) == 1:
        out["check_in"] = dates[0].isoformat()
    elif re.search(r"\b\d{1,2}\s*(?:to|-|till)\s*\d{1,2}\b", t):
        out["month_missing"] = True
    if m := re.search(r"(\d+)\s*(?:adults?|people|guests?|persons?|pax|log)", t):
        out["guests"] = int(m.group(1))
    if m := re.search(r"(\d+)\s*(?:nights?|raat)", t):
        out["nights"] = int(m.group(1))
    kw = {
        "rates": r"rate|price|cost|tariff|kitna|charge",
        "availability": r"avail|vacan|\bfree\b|any room",
        "discount": r"discount|% off|\boff\b|cheaper|best price",
        "book": r"\bbook|reserve",
        "pets": r"\bpets?\b|\bdogs?\b|kutta",
        "meals": r"breakfast|lunch|dinner|meal|khana",
        "checkin": r"check-?\s?in|check-?\s?out",
    }
    out["intents"] = [k for k, rx in kw.items() if re.search(rx, t)]
    if re.search(r"\bdj\b|bonfire|party|event|extra bed|wedding|speak to|owner|human", t):
        out["intents"].append("other")
        out["needs_human"] = True
    if not out["intents"]:
        out["intents"] = ["other"]
        out["confidence"] = 0.6
    return out


def stub_reply(facts: Facts, lang: str) -> str:
    def dm(d: date) -> str:
        return f"{d.day} {d.strftime('%b')}"

    hi = lang == "hinglish"
    asks = ""
    if facts.ask:
        a = facts.ask
        q = ("guests" if "guests" in a and "dates" not in a else "month" if "month" in a
             else "check-out" if a.startswith("check-out") else "dates" if "date" in a else a)  # fmt: skip
        asks = {"guests": ("How many guests?", "Kitne guests honge?"),
                "month": ("Which month?", "Kaun sa month?"),
                "dates": ("Which dates are you looking at?", "Aap kaun si dates dekh rahe hain?"),
                "check-out": ("What is your check-out date?", "Check-out kab hai?")}.get(
            q, ("Could you share a few more details?", "Thoda aur detail bata dijiye?"))[1 if hi else 0]  # fmt: skip
    if facts.options and facts.check_in and facts.check_out:
        o = facts.options[0]
        rooms = " + ".join(r.name for r in o.rooms)
        span = f"{dm(facts.check_in)} to {dm(facts.check_out)}"
        if hi:
            dates = f"{dm(facts.check_in)} se {dm(facts.check_out)}"
            core = f"{rooms}: {facts.nights} nights ({dates}) ka total {inr(o.total)} hai."
        else:
            core = f"{rooms} is {inr(o.total)} for {facts.nights} nights ({span})."
        if len(o.rooms) > 1:
            core += f" That is {len(o.rooms)} rooms, as no single room fits."
        return f"{core} {asks}".strip()
    if facts.alternatives and facts.check_in:
        a = facts.alternatives[0]
        return (f"Those dates are not available. {dm(a.check_in)} to {dm(a.check_out)} is open at "
                f"{inr(a.option.total)}. Shall I check that?")  # fmt: skip
    if asks:
        return asks
    return "Happy to help. What would you like to know?"


class StubClient:
    def __init__(self, metrics: Metrics) -> None:
        self.metrics = metrics
        self.extract_fixtures: list[dict[str, Any]] = []
        self.reply_overrides: list[str] = []  # tests: force specific model replies

    async def warm(self) -> None:
        return None

    async def call(self, *, purpose: str, stub: Any = None, **_: Any) -> LLMResult:
        rec = CallRecord(purpose, "stub", 0, 0, 0, 0, 0.0, 0.0, stub=True)
        self.metrics.add_call(rec)
        if purpose == "extract":
            fix = self.extract_fixtures.pop(0) if self.extract_fixtures else None
            return LLMResult(tool_input=fix or heuristic_extract(stub["text"], stub["today"]), record=rec)
        if self.reply_overrides:
            return LLMResult(text=self.reply_overrides.pop(0), stop_reason="end_turn", record=rec)
        return LLMResult(text=stub_reply(stub["facts"], stub["lang"]), stop_reason="end_turn", record=rec)
