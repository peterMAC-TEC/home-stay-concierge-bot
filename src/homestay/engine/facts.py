"""Build the FactsBundle: the ONLY source of numbers for a model-written reply."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from homestay.engine.availability import Option, find_alternatives, find_options
from homestay.engine.data import Data
from homestay.engine.pricing import RoomQuote
from homestay.models import AltFact, Facts, OptionFact, RateLine, RoomFact, State


@dataclass
class FactsResult:
    facts: Facts
    handoff: str | None = None  # reason code if the bot must stop


def _room_fact(q: RoomQuote) -> RoomFact:
    lines: list[RateLine] = []
    for n in q.nights:
        if lines and (lines[-1].day_type, lines[-1].rate, lines[-1].holiday) == (n.day_type, n.rate, n.holiday):
            lines[-1].nights += 1
        else:
            lines.append(RateLine(nights=1, day_type=n.day_type, rate=n.rate, holiday=n.holiday))
    return RoomFact(name=q.room_name, capacity=q.capacity, total=q.total, lines=lines)


def _opt_fact(o: Option) -> OptionFact:
    return OptionFact(rooms=[_room_fact(q) for q in o.rooms], total=o.total)


def build_facts(
    data: Data, state: State, intents: list[str], today: date, *, month_missing: bool = False
) -> FactsResult:
    f = Facts(guests=state.guests)
    wants_quote = bool({"rates", "availability"} & set(intents))
    if not wants_quote:
        return FactsResult(f)

    ci, co = state.check_in, state.check_out
    if month_missing and not (ci and co):
        f.ask = "which month the stay is in (they gave only day numbers)"
        return FactsResult(f)
    if not ci:
        f.ask = "check-in and check-out dates" + ("" if state.guests else " and number of guests")
        f.notes.append("no price can be quoted until dates are known")
        return FactsResult(f)
    if not co:
        f.ask = "check-out date or number of nights"
        return FactsResult(f)
    if co <= ci:
        f.ask = "valid dates"
        f.notes.append("check-out must be after check-in")
        return FactsResult(f)
    if ci < today:
        f.ask = "dates (the ones given are in the past)"
        return FactsResult(f)

    f.check_in, f.check_out, f.nights = ci, co, (co - ci).days
    status, options = find_options(data, state.guests, ci, co, state.room_pref)
    if status == "over_capacity":
        return FactsResult(f, handoff="over_capacity")
    if status == "unknown_dates":
        return FactsResult(f, handoff="dates_outside_data")
    if status == "unavailable":
        alts = find_alternatives(data, state.guests, ci, co, today, state.room_pref)
        if not alts:
            return FactsResult(f, handoff="unavailable_no_alternative")
        f.availability = "unavailable"
        f.alternatives = [AltFact(check_in=a, check_out=b, option=_opt_fact(o)) for a, b, o in alts]
        return FactsResult(f)

    f.availability = "available"
    f.options = [_opt_fact(o) for o in options[:2]]
    if state.guests is None:
        f.ask = "number of guests"
    elif len(options[0].rooms) > 1:
        f.notes.append(f"no single room sleeps {state.guests}; the quote uses {len(options[0].rooms)} rooms")
    return FactsResult(f)
