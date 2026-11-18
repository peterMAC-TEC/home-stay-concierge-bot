"""Plain data types shared across modules."""

from __future__ import annotations

import re
import uuid
from collections import deque
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Intent = Literal[
    "rates", "availability", "pets", "meals", "inclusions",
    "rules", "checkin", "discount", "book", "other",
]  # fmt: skip
Lang = Literal["en", "hinglish", "kn", "other"]
RoomPref = Literal["double", "family", "cottage"]


class Message(BaseModel):
    channel: str
    guest_id: str
    text: str
    ts: datetime = Field(default_factory=datetime.now)
    msg_id: str = Field(default_factory=lambda: uuid.uuid4().hex)


class Enquiry(BaseModel):
    """What the extractor returns. Nulls are omitted by the model; missing means unknown."""

    check_in: date | None = None
    check_out: date | None = None
    nights: int | None = None
    guests: int | None = None
    pets: bool | None = None
    room_pref: RoomPref | None = None
    intents: list[Intent] = Field(default_factory=list)
    language: Lang = "en"
    confidence: float = 0.8
    needs_human: bool = False
    month_missing: bool = False  # guest gave day numbers without a month ("21 to 24")

    @field_validator("check_in", "check_out", mode="before")
    @classmethod
    def _bad_date_is_none(cls, v: object) -> object:
        if isinstance(v, str):
            try:
                return date.fromisoformat(v[:10])
            except ValueError:
                return None
        return v

    @field_validator("nights", "guests", mode="before")
    @classmethod
    def _positive_int(cls, v: object) -> object:
        if v is None:
            return None
        try:
            n = int(v)  # type: ignore[call-overload]
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp(cls, v: object) -> float:
        try:
            return min(1.0, max(0.0, float(v)))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.5

    @field_validator("intents", mode="before")
    @classmethod
    def _known_intents(cls, v: object) -> list[str]:
        allowed = set(Intent.__args__)  # type: ignore[attr-defined]
        return [i for i in (v or []) if i in allowed] or ["other"]  # type: ignore[union-attr]

    @model_validator(mode="after")
    def _booking_details_mean_a_quote(self) -> Enquiry:
        """A bare "21 to 24" or "27-29 Dec" follows a rates question: it is not off-topic."""
        quote = {"rates", "availability"}
        if self.month_missing:
            self.intents = [i for i in self.intents if i != "other"]
            if not quote & set(self.intents):
                self.intents.append("availability")
        elif (set(self.intents) == {"other"} and not self.needs_human
              and (self.check_in or self.check_out or self.nights or self.guests)):  # fmt: skip
            self.intents = ["rates"]
        return self


class State(BaseModel):
    """Per-guest structured memory. Only this plus the last 6 messages is ever sent to a model."""

    check_in: date | None = None
    check_out: date | None = None
    nights: int | None = None
    guests: int | None = None
    pets: bool | None = None
    room_pref: RoomPref | None = None
    language: Lang = "en"
    low_conf_streak: int = 0
    handed_off: bool = False
    history: deque[tuple[str, str]] = Field(default_factory=lambda: deque(maxlen=6))

    def brief(self) -> str:
        parts = {
            "check_in": self.check_in, "check_out": self.check_out, "nights": self.nights,
            "guests": self.guests, "pets": self.pets, "room_pref": self.room_pref,
        }  # fmt: skip
        return ", ".join(f"{k}={v}" for k, v in parts.items() if v is not None) or "nothing yet"


# ---- Facts: the ONLY source of numbers a model-written reply may use ----------------------


class RateLine(BaseModel):
    nights: int
    day_type: str  # weekday | weekend | holiday
    rate: int
    holiday: str | None = None


class RoomFact(BaseModel):
    name: str
    capacity: int
    total: int
    lines: list[RateLine]


class OptionFact(BaseModel):
    rooms: list[RoomFact]
    total: int


class AltFact(BaseModel):
    check_in: date
    check_out: date
    option: OptionFact


class Facts(BaseModel):
    ask: str | None = None  # what the guest must still tell us (chosen by code)
    check_in: date | None = None
    check_out: date | None = None
    nights: int | None = None
    guests: int | None = None
    availability: Literal["available", "unavailable"] | None = None
    options: list[OptionFact] = Field(default_factory=list)
    alternatives: list[AltFact] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    # -- rendering (this exact text is shown to the model) ---------------------------------

    def render(self) -> str:
        out: list[str] = []
        if self.check_in and self.check_out:
            out.append(f"check_in: {fmt_date(self.check_in)}")
            out.append(f"check_out: {fmt_date(self.check_out)}")
            out.append(f"nights: {self.nights}")
        if self.guests is not None:
            out.append(f"guests: {self.guests}")
        if self.availability:
            out.append(f"availability: {self.availability}")
        for i, opt in enumerate(self.options, 1):
            out.extend(_render_option(f"option_{i}", opt))
        for i, alt in enumerate(self.alternatives, 1):
            out.append(f"alternative_{i}_dates: {fmt_date(alt.check_in)} to {fmt_date(alt.check_out)}")
            out.extend(_render_option(f"alternative_{i}", alt.option))
        out.extend(f"note: {n}" for n in self.notes)
        if self.ask:
            out.append(f"ask_guest: {self.ask}")
        return "\n".join(out) or "(no numbers; answer from RULES only)"

    # -- allowed values for verify.py ------------------------------------------------------

    def amounts(self) -> set[int]:
        s: set[int] = set()
        opts = list(self.options) + [a.option for a in self.alternatives]
        for o in opts:
            s.add(o.total)
            for r in o.rooms:
                s.add(r.total)
                s.update(line.rate for line in r.lines)
        return s

    def dates(self) -> set[tuple[int, int]]:
        ds = [self.check_in, self.check_out]
        for a in self.alternatives:
            ds += [a.check_in, a.check_out]
        return {(d.day, d.month) for d in ds if d}

    def room_counts(self) -> set[int]:
        return {len(o.rooms) for o in list(self.options) + [a.option for a in self.alternatives]}

    def ints(self) -> set[int]:
        text = self.render()
        found = {int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", text) if x.strip(",")}
        return found | self.amounts()


def _render_option(label: str, o: OptionFact) -> list[str]:
    lines = [f"{label}_rooms: {len(o.rooms)}", f"{label}_total: {inr(o.total)}"]
    for r in o.rooms:
        lines.append(f"{label}_room: {r.name} (sleeps {r.capacity}), room total {inr(r.total)}")
        for ln in r.lines:
            tag = f"{ln.day_type}" + (f", {ln.holiday}" if ln.holiday else "")
            lines.append(f"  - {ln.nights} night(s) at {inr(ln.rate)} per night ({tag})")
    return lines


def inr(n: int) -> str:
    """Indian digit grouping: 123000 -> ₹1,23,000."""
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join([*groups, tail])
    return f"₹{s}"


def fmt_date(d: date) -> str:
    return d.strftime("%a %d %b %Y")
