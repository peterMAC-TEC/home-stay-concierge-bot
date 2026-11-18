from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from homestay.config import ROOT
from homestay.engine.data import DataError, DataStore, load


@pytest.fixture
def d(tmp_path: Path) -> Path:
    dst = tmp_path / "data"
    shutil.copytree(ROOT / "data", dst)
    return dst


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_sample_data_is_valid():
    data = load(ROOT / "data")
    assert len(data.rooms) == 4 and data.total_capacity == 14
    assert (data.avail_max - data.avail_min).days + 1 >= 60


def test_duplicate_room_and_rate(d):
    edit(d / "rooms.csv", "D2,Cardamom Room,double,2", "D1,Dup,double,2")
    with pytest.raises(DataError, match="duplicate room_id D1"):
        load(d)


def test_negative_rate(d):
    edit(d / "rates.csv", "D1,off,2200,2800,3600", "D1,off,-5,2800,3600")
    with pytest.raises(DataError, match="must be positive"):
        load(d)


def test_unknown_room_in_availability_and_rates(d):
    with (d / "availability.csv").open("a", encoding="utf-8") as f:
        f.write("ZZ,2026-12-01,open\n")
    edit(d / "rates.csv", "C1,off,3600,4500,6000", "X9,off,3600,4500,6000")
    with pytest.raises(DataError) as e:
        load(d)
    assert "unknown room_id ZZ" in str(e.value) and "unknown room_id X9" in str(e.value)


def test_overlapping_seasons(d):
    edit(d / "seasons.csv", "season,regular,2027-02-01,2027-05-31", "season,regular,2027-01-15,2027-05-31")
    with pytest.raises(DataError, match="overlapping seasons"):
        load(d)


def test_overlapping_holidays(d):
    edit(d / "seasons.csv", "holiday,Diwali,2026-11-07,2026-11-11", "holiday,Diwali,2026-12-20,2026-12-26")
    with pytest.raises(DataError, match="overlapping holidays"):
        load(d)


def test_duplicate_availability_row(d):
    with (d / "availability.csv").open("a", encoding="utf-8") as f:
        f.write("D1,2026-11-18,open\n")
    with pytest.raises(DataError, match="duplicate D1 2026-11-18"):
        load(d)


def test_missing_rate_for_a_season(d):
    edit(d / "rates.csv", "F1,peak,7500,9500,12500\n", "")
    with pytest.raises(DataError, match="no rate for room F1 in season peak"):
        load(d)


def test_bad_discount_row(d):
    edit(d / "discounts.csv", "LONG3,nights>=3,5,10,true", "LONG3,nights>=3,50,10,true")
    with pytest.raises(DataError, match="max >= discount"):
        load(d)


def test_all_errors_reported_together(d):
    edit(d / "rates.csv", "D1,off,2200,2800,3600", "D1,off,-5,2800,3600")
    edit(d / "rooms.csv", "D2,Cardamom Room,double,2", "D1,Dup,double,2")
    with pytest.raises(DataError) as e:
        load(d)
    assert str(e.value).count("\n  - ") >= 2


def test_hot_reload_picks_up_a_change_and_survives_a_bad_edit(d):
    store = DataStore(d, check_every_s=0)
    assert store.get().rates[("D1", "peak")]["weekday"] == 3500
    edit(d / "rates.csv", "D1,peak,3500,4500,6000", "D1,peak,3600,4500,6000")
    os.utime(d / "rates.csv", (9_999_999_999, 9_999_999_999))
    assert store.get().rates[("D1", "peak")]["weekday"] == 3600
    edit(d / "rates.csv", "D1,peak,3600,4500,6000", "D1,peak,-1,4500,6000")
    os.utime(d / "rates.csv", (9_999_999_998, 9_999_999_998))
    assert store.get().rates[("D1", "peak")]["weekday"] == 3600  # last good data still served
    assert store.last_reload_error and "must be positive" in store.last_reload_error
