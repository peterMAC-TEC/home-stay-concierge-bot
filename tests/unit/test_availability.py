from __future__ import annotations

from datetime import date

from homestay.engine.availability import find_alternatives, find_options, room_status
from homestay.engine.facts import build_facts
from homestay.models import State


def test_checkout_day_is_free_for_next_guest(data):
    # D1 is booked nights Nov 20, 21, 22. A stay ENDING on the 20th does not touch them.
    assert room_status(data, "D1", date(2026, 11, 18), date(2026, 11, 20)) == "free"
    assert room_status(data, "D1", date(2026, 11, 22), date(2026, 11, 24)) == "booked"  # night of 22nd
    assert room_status(data, "D1", date(2026, 11, 23), date(2026, 11, 25)) == "free"  # starts day after


def test_first_free_night_after_a_booking(data):
    assert room_status(data, "D2", date(2026, 12, 4), date(2026, 12, 5)) == "free"
    assert room_status(data, "D2", date(2026, 12, 5), date(2026, 12, 6)) == "booked"
    assert room_status(data, "D2", date(2026, 12, 6), date(2026, 12, 7)) == "booked"
    assert room_status(data, "D2", date(2026, 12, 7), date(2026, 12, 8)) == "free"


def test_dates_outside_data_are_unknown_not_free(data):
    assert room_status(data, "D1", date(2026, 11, 10), date(2026, 11, 12)) == "unknown"
    assert room_status(data, "D1", date(2027, 6, 1), date(2027, 6, 3)) == "unknown"
    status, opts = find_options(data, 2, date(2027, 6, 1), date(2027, 6, 3))
    assert status == "unknown_dates" and not opts


def test_cheapest_single_room_that_fits(data):
    status, opts = find_options(data, 2, date(2026, 12, 1), date(2026, 12, 3))
    assert status == "ok"
    assert len(opts[0].rooms) == 1 and opts[0].rooms[0].capacity == 2


def test_eight_guests_need_two_rooms_at_holiday_rates(data):
    status, opts = find_options(data, 8, date(2026, 12, 24), date(2026, 12, 31))
    assert status == "ok"
    best = opts[0]
    assert len(best.rooms) == 2 and best.capacity >= 8
    assert best.total == sum(r.total for r in best.rooms)
    assert all(n.day_type == "holiday" for r in best.rooms for n in r.nights)


def test_over_total_capacity(data):
    status, _ = find_options(data, 15, date(2026, 12, 1), date(2026, 12, 3))
    assert status == "over_capacity"


def test_room_pref_is_honoured_when_it_fits(data):
    status, opts = find_options(data, 3, date(2026, 12, 1), date(2026, 12, 3), "family")
    assert status == "ok" and data.rooms[opts[0].rooms[0].room_id].type == "family"


def test_family_room_booked_gives_alternative_dates(data):
    # F1 booked Nov 27-28. 6 guests need F1 (or combos). Ask for those nights.
    status, opts = find_options(data, 6, date(2026, 11, 27), date(2026, 11, 29))
    assert status == "ok"  # a 4 + 2 combination still works
    assert all(r.room_id != "F1" for r in opts[0].rooms)


def test_unavailable_with_alternatives(data):
    state = State(check_in=date(2027, 2, 12), check_out=date(2027, 2, 14), guests=14)
    res = build_facts(data, state, ["availability"], date(2026, 11, 18))
    assert res.handoff is None
    assert res.facts.availability == "unavailable" and res.facts.alternatives
    alt = res.facts.alternatives[0]
    assert (alt.check_out - alt.check_in).days == 2


def test_find_alternatives_respects_earliest_date(data):
    alts = find_alternatives(data, 14, date(2027, 2, 12), date(2027, 2, 14), date(2027, 2, 13))
    assert all(a >= date(2027, 2, 13) for a, _, _ in alts)


def test_facts_ask_for_dates_and_quote_nothing(data):
    res = build_facts(data, State(guests=4), ["rates"], date(2026, 11, 18))
    assert res.facts.ask and not res.facts.options and not res.facts.amounts()


def test_facts_month_missing(data):
    res = build_facts(data, State(), ["availability"], date(2026, 11, 18), month_missing=True)
    assert "month" in (res.facts.ask or "")


def test_facts_past_and_zero_night_dates(data):
    today = date(2026, 11, 18)
    past = build_facts(data, State(check_in=date(2026, 11, 1), check_out=date(2026, 11, 3)), ["rates"], today)
    assert "past" in (past.facts.ask or "") and not past.facts.options
    zero = build_facts(data, State(check_in=date(2026, 12, 1), check_out=date(2026, 12, 1)), ["rates"], today)
    assert not zero.facts.options and zero.facts.ask


def test_facts_amounts_come_only_from_engine(data):
    res = build_facts(data, State(check_in=date(2026, 12, 1), check_out=date(2026, 12, 3), guests=2), ["rates"], date(2026, 11, 18))
    opt = res.facts.options[0]
    assert opt.total in res.facts.amounts() and "₹" in res.facts.render()
