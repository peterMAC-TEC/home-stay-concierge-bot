from __future__ import annotations

from datetime import date

from homestay.engine.facts import build_facts
from homestay.guard.verify import verify
from homestay.models import State


def facts_for(data, ci=date(2026, 11, 27), co=date(2026, 11, 29), guests=4):
    state = State(check_in=ci, check_out=co, guests=guests)
    return build_facts(data, state, ["rates"], date(2026, 11, 18)).facts  # cottage: 7000 + 7000


def test_correct_reply_passes(data):
    f = facts_for(data)
    assert verify("Coffee Cottage is ₹14,000 for 2 nights (27 Nov to 29 Nov). Shall I check anything else?", f, data) == []


def test_wrong_total_is_caught(data):
    f = facts_for(data)
    problems = verify("Coffee Cottage is ₹13,000 for 2 nights.", f, data)
    assert any("13000" in p for p in problems)


def test_invented_per_night_rate_is_caught(data):
    assert verify("It is ₹6,500 per night, ₹14,000 total.", facts_for(data), data)


def test_amount_without_rupee_sign_is_caught(data):
    assert verify("Total 15000 for the stay.", facts_for(data), data)


def test_wrong_date_is_caught(data):
    problems = verify("Coffee Cottage is free from 28 Nov to 29 Nov for ₹14,000.", facts_for(data), data)
    assert any("date 28/11" in p for p in problems)


def test_month_first_date_format_is_checked(data):
    assert verify("We have Dec 5 open at ₹14,000.", facts_for(data), data)
    assert verify("Nov 27 works, ₹14,000.", facts_for(data), data) == []


def test_wrong_night_count_is_caught(data):
    assert verify("That's 3 nights for ₹14,000.", facts_for(data), data)
    assert verify("That's three nights for ₹14,000.", facts_for(data), data)


def test_wrong_room_count_is_caught(data):
    assert verify("You'd need 3 rooms, ₹14,000.", facts_for(data), data)


def test_no_price_allowed_when_facts_have_none(data):
    f = build_facts(data, State(guests=4), ["rates"], date(2026, 11, 18)).facts
    assert verify("Which dates are you looking at?", f, data) == []
    assert verify("Weekend rates start at ₹7,000 per night. Which dates?", f, data)


def test_rules_amounts_are_allowed(data):
    f = build_facts(data, State(), ["meals"], date(2026, 11, 18)).facts
    assert verify("Lunch is ₹400 per person and dinner is ₹500.", f, data) == []
    assert verify("Lunch is ₹450 per person.", f, data)


def test_tax_and_discount_talk_is_blocked(data):
    f = facts_for(data)
    assert verify("₹14,000 plus GST.", f, data)
    assert verify("₹14,000, and I can give 10% off.", f, data)


def test_tax_claims_blocked_but_denials_allowed(data):
    f = facts_for(data)
    assert verify("₹14,000 + GST.", f, data)
    assert verify("GST extra on ₹14,000.", f, data)
    assert verify("₹14,000 including taxes.", f, data)
    assert verify("₹14,000. No GST is added on the room rate.", f, data) == []
    assert verify("That is ₹14,000, nothing is added on top.", f, data) == []


def test_kannada_digits_cannot_dodge_the_check(data):
    assert verify("ಒಟ್ಟು ₹೧೩,೦೦೦", facts_for(data), data)  # Kannada numerals for 13,000


def test_indian_grouping_matches(data):
    f = build_facts(data, State(check_in=date(2026, 12, 24), check_out=date(2026, 12, 31), guests=8), ["rates"], date(2026, 11, 18)).facts
    total = f.options[0].total
    from homestay.models import inr

    assert verify(f"For 8 guests it is {inr(total)} for 7 nights, 2 rooms.", f, data) == []


def test_language_problem_checks_hinglish_and_kannada_only():
    from homestay.guard.verify import language_problem

    assert language_problem("₹7,000 total for 2 nights for 2 guests.", "hinglish")
    assert language_problem("Aapke 2 nights ka total ₹7,000 hai. Kaun sa room chahiye?", "hinglish") is None
    assert language_problem("₹7,000 for 2 nights.", "kn")
    assert language_problem("₹7,000 ಒಟ್ಟು 2 ರಾತ್ರಿ", "kn") is None
    assert language_problem("₹7,000 for 2 nights.", "en") is None  # English needs no check


def test_availability_claims_must_match_the_facts(data):
    f = build_facts(data, State(check_in=date(2026, 12, 24), check_out=date(2026, 12, 31), guests=8), ["availability"], date(2026, 11, 18)).facts
    assert f.availability == "available"
    total = f.options[0].total
    from homestay.models import inr

    assert verify(f"The rooms are not free; the total for 2 rooms for 7 nights is {inr(total)}.", f, data)
    assert verify(f"Sorry, fully booked, but {inr(total)} for 2 rooms.", f, data)
    assert verify(f"Those rooms are unavailable. {inr(total)}.", f, data)
    assert verify(f"Yes, 2 rooms are free for 7 nights at {inr(total)} in total.", f, data) == []
    assert verify(f"Available: 2 rooms, {inr(total)} for 7 nights.", f, data) == []
