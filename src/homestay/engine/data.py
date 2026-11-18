"""Load and validate everything under data/. Fail fast with ALL errors listed.

DataStore keeps the parsed data in memory and reloads when a file's mtime changes.
"""

from __future__ import annotations

import csv
import re
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

FILES = ("rooms.csv", "rates.csv", "seasons.csv", "availability.csv",
         "discounts.csv", "owner.yaml", "rules.md")  # fmt: skip
REQUIRED_QUICK = ("property_name", "checkin_time", "checkout_time", "greeting", "meals",
                  "pets", "inclusions", "house_rules", "location_policy")  # fmt: skip
STATUSES = {"open", "booked", "blocked"}


class DataError(Exception):
    pass


@dataclass(frozen=True)
class Room:
    room_id: str
    name: str
    type: str
    capacity: int


@dataclass(frozen=True)
class Period:
    kind: str  # season | holiday
    name: str
    start: date
    end: date  # inclusive (night dates)


@dataclass(frozen=True)
class Discount:
    rule_id: str
    condition: str
    percent: float
    max_total_percent: float
    stackable: bool


@dataclass
class Data:
    rooms: dict[str, Room]
    rates: dict[tuple[str, str], dict[str, int]]  # (room, season) -> weekday/weekend/holiday
    periods: list[Period]
    avail: dict[tuple[str, date], str]
    discounts: list[Discount]
    owner: dict
    rules_text: str
    quick: dict[str, str]
    rules_ints: set[int] = field(default_factory=set)
    rules_amounts: set[int] = field(default_factory=set)
    avail_min: date | None = None
    avail_max: date | None = None

    @property
    def total_capacity(self) -> int:
        return sum(r.capacity for r in self.rooms.values())


def _rows(path: Path, cols: list[str], errs: list[str]) -> list[dict[str, str]]:
    if not path.exists():
        errs.append(f"{path.name}: file missing")
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        missing = [c for c in cols if c not in (rd.fieldnames or [])]
        if missing:
            errs.append(f"{path.name}: missing columns {missing}")
            return []
        return [{k: (v or "").strip() for k, v in row.items() if k} for row in rd]


def _date(s: str, where: str, errs: list[str]) -> date | None:
    try:
        return date.fromisoformat(s)
    except ValueError:
        errs.append(f"{where}: bad date {s!r} (use YYYY-MM-DD)")
        return None


def _int(s: str, where: str, errs: list[str], *, positive: bool = True) -> int | None:
    try:
        n = int(s)
    except ValueError:
        errs.append(f"{where}: {s!r} is not a whole number")
        return None
    if positive and n <= 0:
        errs.append(f"{where}: must be positive, got {n}")
        return None
    return n


def parse_quick_facts(text: str) -> dict[str, str]:
    quick: dict[str, str] = {}
    in_section = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_section = line.lower().startswith("## quick facts")
            continue
        m = re.match(r"-\s*([a-z_]+):\s*(.+)$", line.strip())
        if in_section and m:
            quick[m.group(1)] = m.group(2).strip()
    return quick


def load(data_dir: Path) -> Data:
    errs: list[str] = []
    d = Path(data_dir)

    rooms: dict[str, Room] = {}
    for i, r in enumerate(_rows(d / "rooms.csv", ["room_id", "name", "type", "capacity"], errs), 2):
        cap = _int(r["capacity"], f"rooms.csv line {i} capacity", errs)
        if r["room_id"] in rooms:
            errs.append(f"rooms.csv line {i}: duplicate room_id {r['room_id']}")
        elif cap:
            rooms[r["room_id"]] = Room(r["room_id"], r["name"], r["type"], cap)

    rates: dict[tuple[str, str], dict[str, int]] = {}
    rate_rows = _rows(d / "rates.csv", ["room_id", "season", "weekday", "weekend", "holiday"], errs)
    for i, r in enumerate(rate_rows, 2):
        key = (r["room_id"], r["season"])
        if r["room_id"] not in rooms:
            errs.append(f"rates.csv line {i}: unknown room_id {r['room_id']}")
        if key in rates:
            errs.append(f"rates.csv line {i}: duplicate rate for {key}")
        vals = {c: _int(r[c], f"rates.csv line {i} {c}", errs) for c in ("weekday", "weekend", "holiday")}
        if all(v is not None for v in vals.values()):
            rates[key] = vals  # type: ignore[assignment]

    periods: list[Period] = []
    for i, r in enumerate(_rows(d / "seasons.csv", ["kind", "name", "start", "end"], errs), 2):
        if r["kind"] not in ("season", "holiday"):
            errs.append(f"seasons.csv line {i}: kind must be season or holiday")
            continue
        s, e = (_date(r["start"], f"seasons.csv line {i}", errs),
                _date(r["end"], f"seasons.csv line {i}", errs))  # fmt: skip
        if s and e:
            if e < s:
                errs.append(f"seasons.csv line {i}: end before start")
            periods.append(Period(r["kind"], r["name"], s, e))
    for kind in ("season", "holiday"):
        ps = sorted((p for p in periods if p.kind == kind), key=lambda p: p.start)
        for a, b in zip(ps, ps[1:], strict=False):
            if b.start <= a.end:
                errs.append(f"seasons.csv: overlapping {kind}s {a.name} ({a.start}..{a.end}) "
                            f"and {b.name} ({b.start}..{b.end})")  # fmt: skip
    season_names = {p.name for p in periods if p.kind == "season"}
    for room in rooms:
        for sn in sorted(season_names):
            if (room, sn) not in rates:
                errs.append(f"rates.csv: no rate for room {room} in season {sn}")

    avail: dict[tuple[str, date], str] = {}
    for i, r in enumerate(_rows(d / "availability.csv", ["room_id", "date", "status"], errs), 2):
        day = _date(r["date"], f"availability.csv line {i}", errs)
        if r["room_id"] not in rooms:
            errs.append(f"availability.csv line {i}: unknown room_id {r['room_id']}")
        if r["status"] not in STATUSES:
            errs.append(f"availability.csv line {i}: status must be one of {sorted(STATUSES)}")
        if day and (r["room_id"], day) in avail:
            errs.append(f"availability.csv line {i}: duplicate {r['room_id']} {day}")
        elif day:
            avail[(r["room_id"], day)] = r["status"]

    discounts: list[Discount] = []
    seen: set[str] = set()
    cols = ["rule_id", "condition", "discount_percent", "max_total_discount_percent", "stackable"]
    for i, r in enumerate(_rows(d / "discounts.csv", cols, errs), 2):
        try:
            pct, mx = float(r["discount_percent"]), float(r["max_total_discount_percent"])
        except ValueError:
            errs.append(f"discounts.csv line {i}: percent columns must be numbers")
            continue
        if not (0 <= pct <= 100 and 0 <= mx <= 100) or mx < pct:
            errs.append(f"discounts.csv line {i}: percents must be 0-100 and max >= discount")
        if r["rule_id"] in seen:
            errs.append(f"discounts.csv line {i}: duplicate rule_id {r['rule_id']}")
        seen.add(r["rule_id"])
        if r["stackable"].lower() not in ("true", "false"):
            errs.append(f"discounts.csv line {i}: stackable must be true or false")
        discounts.append(Discount(r["rule_id"], r["condition"], pct, mx, r["stackable"].lower() == "true"))

    owner: dict = {}
    try:
        owner = yaml.safe_load((d / "owner.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as ex:
        errs.append(f"owner.yaml: {ex}")
    for k in ("owner_phone", "property_name"):
        if owner and k not in owner:
            errs.append(f"owner.yaml: missing {k}")

    rules_text, quick = "", {}
    try:
        rules_text = (d / "rules.md").read_text(encoding="utf-8")
        quick = parse_quick_facts(rules_text)
    except OSError as ex:
        errs.append(f"rules.md: {ex}")
    for k in REQUIRED_QUICK:
        if rules_text and k not in quick:
            errs.append(f"rules.md: Quick facts is missing '{k}'")

    if errs:
        raise DataError("Data validation failed:\n  - " + "\n  - ".join(errs))

    dates = [k[1] for k in avail]
    return Data(
        rooms=rooms, rates=rates, periods=periods, avail=avail, discounts=discounts,
        owner=owner, rules_text=rules_text, quick=quick,
        rules_ints={int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", rules_text) if x.strip(",")},
        rules_amounts={int(x.replace(",", "")) for x in re.findall(r"(?:₹|Rs\.?|INR)\s*(\d[\d,]*)", rules_text)},
        avail_min=min(dates) if dates else None, avail_max=max(dates) if dates else None,
    )  # fmt: skip


class DataStore:
    """In-memory data, reloaded when any file changes. A bad edit keeps the last good data."""

    def __init__(self, data_dir: Path, check_every_s: float = 1.0) -> None:
        self.dir = Path(data_dir)
        self._every = check_every_s
        self._data = load(self.dir)  # fail fast at startup
        self._sig = self._signature()
        self._checked = time.monotonic()
        self.last_reload_error: str | None = None

    def _signature(self) -> tuple[float, ...]:
        return tuple((self.dir / f).stat().st_mtime for f in FILES if (self.dir / f).exists())

    def get(self) -> Data:
        now = time.monotonic()
        if now - self._checked >= self._every:
            self._checked = now
            sig = self._signature()
            if sig != self._sig:
                self._sig = sig
                try:
                    self._data = load(self.dir)
                    self.last_reload_error = None
                except DataError as ex:
                    self.last_reload_error = str(ex)  # keep serving last good data
        return self._data
