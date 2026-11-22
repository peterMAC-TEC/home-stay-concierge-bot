"""Check every amount, date and room count in a model-written reply against the FactsBundle.

Returns a list of problems; empty means the reply is safe to send. Fail-safe direction: a false
positive just causes a retry or a handoff, never a wrong price.
"""

from __future__ import annotations

import re
import unicodedata

from homestay.engine.data import Data
from homestay.fastpath.matcher import detect_lang
from homestay.models import Facts

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}  # fmt: skip
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DAY_MON = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?{_MON}\b", re.I)
_MON_DAY = re.compile(rf"\b{_MON}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CURRENCY = re.compile(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*)|(\d[\d,]*)\s*(?:₹|rs\b|rupees|/-)", re.I)
_NIGHTS = re.compile(r"(\d+)\s*-?\s*nights?\b", re.I)
_ROOMS = re.compile(r"(\d+)\s*rooms?\b", re.I)
_UNAVAILABLE = re.compile(
    r"\b(?:not|isn't|aren't|wasn't|weren't|no longer)\s+(?:currently\s+|all\s+)?(?:free|available|open|vacant)\b"
    r"|\bunavailable\b|\bfully\s+booked\b|\bsold\s+out\b|\bno\s+(?:rooms?\s+)?availability\b|\bnot\s+free\b",
    re.I,
)
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}  # fmt: skip
_WORD_NOUN = re.compile(r"\b(" + "|".join(_WORDS) + r")\s+(nights?|rooms?|guests?|people|persons|adults)\b", re.I)


def language_problem(text: str, lang: str) -> str | None:
    """Soft check that a reply follows the guest's language. Only Hinglish and Kannada are checked:
    English needs no check, and a wrong-language reply is still safe (numbers are verified separately)."""
    if lang == "kn" and not any("ಀ" <= c <= "೿" for c in text):
        return "the reply must be in Kannada, because the guest wrote in Kannada"
    if lang == "hinglish" and detect_lang(text) != "hinglish":
        return "the reply must be in Hinglish (Hindi in Roman script mixed with English)"
    return None


def _to_ascii_digits(s: str) -> str:
    """Kannada/Devanagari numerals -> ASCII so they cannot dodge the check."""
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() else c for c in s)


def verify(reply: str, facts: Facts, data: Data) -> list[str]:
    text = _to_ascii_digits(reply)
    problems: list[str] = []
    amounts = facts.amounts() | data.rules_amounts
    ints = facts.ints() | data.rules_ints

    # 1. Anything that looks like money must equal a known amount.
    for m in _CURRENCY.finditer(text):
        n = int((m.group(1) or m.group(2)).replace(",", ""))
        if n not in amounts:
            problems.append(f"amount {n} is not in the facts")

    # 2. Every other number must be a known value (years and big numbers count as money).
    money_spans = [m.span() for m in _CURRENCY.finditer(text)]
    for m in _NUM.finditer(text):
        if any(a <= m.start() < b for a, b in money_spans):
            continue
        raw = m.group(0).rstrip(",")
        if "." in raw:  # decimals only appear in times/versions we never quote
            problems.append(f"unexpected decimal {raw}")
            continue
        n = int(raw.replace(",", ""))
        is_year = 1990 <= n <= 2100
        if n >= 1000 and not is_year:
            ok = n in amounts
        else:
            ok = n in ints
        if not ok:
            problems.append(f"number {n} is not in the facts")

    # 3. Dates (day + month) must be a facts date.
    allowed = facts.dates()
    mentioned = [(int(a), _MONTHS[b[:3].lower()]) for a, b in
                 [(m.group(1), m.group(2)) for m in _DAY_MON.finditer(text)]]  # fmt: skip
    mentioned += [(int(m.group(2)), _MONTHS[m.group(1)[:3].lower()]) for m in _MON_DAY.finditer(text)]
    for d, mo in mentioned:
        if (d, mo) not in allowed:
            problems.append(f"date {d}/{mo} is not in the facts")

    # 4. Nights and room counts must match the facts.
    for m in _NIGHTS.finditer(text):
        n = int(m.group(1))
        if n != facts.nights and n not in data.rules_ints:
            problems.append(f"{n} nights does not match the facts ({facts.nights})")
    counts = facts.room_counts()
    for m in _ROOMS.finditer(text):
        n = int(m.group(1))
        if n not in counts and n not in data.rules_ints:
            problems.append(f"{n} rooms does not match the facts")
    for m in _WORD_NOUN.finditer(text):
        n, noun = _WORDS[m.group(1).lower()], m.group(2).lower()
        if noun.startswith("night") and n != facts.nights and n not in data.rules_ints:
            problems.append(f"'{m.group(0)}' does not match the facts")
        elif noun.startswith("room") and n not in counts and n not in data.rules_ints:
            problems.append(f"'{m.group(0)}' does not match the facts")
        elif noun[0] in "gpa" and n not in ints:
            problems.append(f"'{m.group(0)}' is not in the facts")

    # 4b. Availability claims must match: never tell a guest rooms are taken when the facts say they are free.
    if facts.availability == "available" and _UNAVAILABLE.search(text):
        problems.append("says the rooms are unavailable, but the facts say they are available")

    # 5. Room rates neither add nor include GST/tax: block any claim that they do. ("No GST is added" is fine.)
    t = r"(?:gst|taxes|tax)"
    gap = r"\W+(?:\w+\W+){0,2}"
    unnegated = re.sub(rf"\b(?:no|not|without|nahi|zero)\b{gap}{t}\b[^.!?\n]*", " ", text, flags=re.I)
    if re.search(rf"(?:plus|\+|extra|additional|add(?:ed)?|applicable|excluding|inclusive of|includ\w*){gap}{t}\b"
                 rf"|\b{t}{gap}(?:extra|additional|added|applicable|applies|apply|charged|inclusive|included)",
                 unnegated, re.I):
        problems.append("makes a claim about tax/GST being added or included")
    if re.search(r"\d\s*%|\bdiscount|\boff\b\s*(?:on|for)", text, re.I):
        problems.append("mentions a discount or percentage")
    return problems
