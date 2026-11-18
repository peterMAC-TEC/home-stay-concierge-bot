"""Availability and room selection. Check-out day is free for the next guest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations
from typing import Literal

from homestay.engine.data import Data
from homestay.engine.pricing import RateUnavailable, RoomQuote, nights_between, quote_room

RoomStatus = Literal["free", "booked", "unknown"]
Status = Literal["ok", "unavailable", "over_capacity", "unknown_dates"]


@dataclass(frozen=True)
class Option:
    rooms: tuple[RoomQuote, ...]
    total: int
    capacity: int


def room_status(data: Data, room_id: str, check_in: date, check_out: date) -> RoomStatus:
    status: RoomStatus = "free"
    for d in nights_between(check_in, check_out):
        s = data.avail.get((room_id, d))
        if s is None:
            return "unknown"  # outside the data we hold: never assume it is open
        if s != "open":
            status = "booked"
    return status


def find_options(
    data: Data, guests: int | None, check_in: date, check_out: date, room_pref: str | None = None
) -> tuple[Status, list[Option]]:
    """Cheapest sufficient room set first (fewest rooms, then lowest total).

    guests=None: list single rooms cheapest-first (a 'from' price; caller asks for guests).
    """
    if guests is not None and guests > data.total_capacity:
        return "over_capacity", []
    statuses = {r: room_status(data, r, check_in, check_out) for r in data.rooms}
    if all(s == "unknown" for s in statuses.values()):
        return "unknown_dates", []
    try:
        quotes = {r: quote_room(data, r, check_in, check_out) for r, s in statuses.items() if s == "free"}
    except RateUnavailable:
        return "unknown_dates", []

    if guests is None:
        singles = sorted(quotes.values(), key=lambda q: q.total)
        if room_pref:
            singles = [q for q in singles if data.rooms[q.room_id].type == room_pref] or singles
        opts = [Option((q,), q.total, q.capacity) for q in singles]
        return ("ok", opts) if opts else ("unavailable", [])

    options: list[Option] = []
    ids = list(quotes)
    for n in range(1, len(ids) + 1):
        for combo in combinations(ids, n):
            cap = sum(quotes[r].capacity for r in combo)
            if cap < guests:
                continue
            if any(cap - quotes[r].capacity >= guests for r in combo):
                continue  # a room could be dropped: not minimal
            options.append(Option(tuple(quotes[r] for r in combo), sum(quotes[r].total for r in combo), cap))
    options.sort(key=lambda o: (len(o.rooms), o.total))
    if room_pref:
        pref = [o for o in options if len(o.rooms) == 1 and data.rooms[o.rooms[0].room_id].type == room_pref]
        options = pref + [o for o in options if o not in pref]
    return ("ok", options) if options else ("unavailable", [])


def find_alternatives(
    data: Data, guests: int | None, check_in: date, check_out: date, earliest: date,
    room_pref: str | None = None, limit: int = 2,
) -> list[tuple[date, date, Option]]:  # fmt: skip
    """Same-length stays shifted by up to a week either side; nearest first."""
    n = (check_out - check_in).days
    found: list[tuple[date, date, Option]] = []
    for shift in (1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7):
        ci = check_in + timedelta(days=shift)
        if ci < earliest:
            continue
        co = ci + timedelta(days=n)
        status, opts = find_options(data, guests, ci, co, room_pref)
        if status == "ok" and opts:
            found.append((ci, co, opts[0]))
            if len(found) == limit:
                break
    return found
