from __future__ import annotations

from datetime import date

import pytest

from homestay.engine.pricing import RateUnavailable, night_rate, nights_between, quote_room


def rate(data, room, d):
    return night_rate(data, room, d)


def test_weekday_peak(data):
    n = rate(data, "D1", date(2026, 11, 30))  # Monday, peak
    assert (n.season, n.day_type, n.rate) == ("peak", "weekday", 3500)


def test_peak_weekend_is_friday_and_saturday_night(data):
    assert rate(data, "D1", date(2026, 12, 4)).rate == 4500  # Fri
    assert rate(data, "D1", date(2026, 12, 5)).rate == 4500  # Sat
    assert rate(data, "D1", date(2026, 12, 6)).rate == 3500  # Sun night is a weekday


def test_holiday_beats_weekend(data):
    n = rate(data, "D1", date(2026, 12, 25))  # Friday AND inside Christmas-New Year
    assert (n.day_type, n.holiday, n.rate) == ("holiday", "Christmas-New Year", 6000)


def test_holiday_beats_weekday(data):
    assert rate(data, "F1", date(2026, 12, 24)).rate == 12500  # Thursday, holiday, family room


def test_season_boundary_peak_to_regular(data):
    assert rate(data, "D1", date(2027, 1, 31)).rate == 3500  # last peak day (Sunday = weekday)
    n = rate(data, "D1", date(2027, 2, 1))  # first regular day (Monday)
    assert (n.season, n.rate) == ("regular", 2800)


def test_season_boundary_regular_to_off(data):
    assert rate(data, "D1", date(2027, 5, 31)).rate == 2800
    assert rate(data, "D1", date(2027, 6, 1)).rate == 2200


def test_holiday_period_edges(data):
    assert rate(data, "D1", date(2027, 1, 1)).day_type == "holiday"  # last day of holiday
    assert rate(data, "D1", date(2027, 1, 2)).day_type == "weekend"  # Saturday after
    assert rate(data, "D1", date(2026, 12, 23)).day_type == "weekday"  # day before


def test_total_is_plain_sum_with_no_tax(data):
    q = quote_room(data, "C1", date(2026, 11, 27), date(2026, 11, 29))  # Fri + Sat nights
    assert [n.rate for n in q.nights] == [7000, 7000]
    assert q.total == 14000  # exactly the sum: no GST or other addition anywhere


def test_checkout_day_is_not_charged(data):
    assert len(nights_between(date(2026, 12, 1), date(2026, 12, 4))) == 3
    q = quote_room(data, "D1", date(2026, 12, 1), date(2026, 12, 4))
    assert q.nights[-1].day == date(2026, 12, 3)


def test_no_rate_outside_known_seasons(data):
    with pytest.raises(RateUnavailable):
        night_rate(data, "D1", date(2025, 6, 1))
