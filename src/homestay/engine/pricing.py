"""Per-night pricing. Code decides every number. No tax logic anywhere: rates are final.

Rule (documented in README):
  1. A night's DAY TYPE: holiday (inside a holiday period) > weekend (Fri/Sat night) > weekday.
  2. A night's SEASON (peak / regular / off) comes from seasons.csv.
  3. Rate = rates.csv[room, season][day type]. So "peak weekend" is simply the peak row's weekend
     column, and a holiday that falls on a weekend always uses the holiday column.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from homestay.config import SETTINGS
from homestay.engine.data import Data


class RateUnavailable(Exception):
    """A night falls outside the seasons we have rates for."""


@dataclass(frozen=True)
class NightRate:
    day: date
    season: str
    day_type: str  # weekday | weekend | holiday
    holiday: str | None
    rate: int


@dataclass(frozen=True)
class RoomQuote:
    room_id: str
    room_name: str
    capacity: int
    nights: tuple[NightRate, ...]
    total: int


def nights_between(check_in: date, check_out: date) -> list[date]:
    """Night dates: check-in day included, check-out day excluded (free for the next guest)."""
    return [check_in + timedelta(days=i) for i in range((check_out - check_in).days)]


def season_of(data: Data, d: date) -> str | None:
    for p in data.periods:
        if p.kind == "season" and p.start <= d <= p.end:
            return p.name
    return None


def holiday_of(data: Data, d: date) -> str | None:
    for p in data.periods:
        if p.kind == "holiday" and p.start <= d <= p.end:
            return p.name
    return None


def night_rate(data: Data, room_id: str, d: date) -> NightRate:
    season = season_of(data, d)
    if season is None or (room_id, season) not in data.rates:
        raise RateUnavailable(f"no season/rate for {d}")
    hol = holiday_of(data, d)
    if hol:
        day_type = "holiday"
    elif d.weekday() in SETTINGS.weekend_nights:
        day_type = "weekend"
    else:
        day_type = "weekday"
    return NightRate(d, season, day_type, hol, data.rates[(room_id, season)][day_type])


def quote_room(data: Data, room_id: str, check_in: date, check_out: date) -> RoomQuote:
    room = data.rooms[room_id]
    nights = tuple(night_rate(data, room_id, d) for d in nights_between(check_in, check_out))
    return RoomQuote(room_id, room.name, room.capacity, nights, sum(n.rate for n in nights))
