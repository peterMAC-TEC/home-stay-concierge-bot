"""When unsure, hand off to the owner. Pure rules, no model."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from homestay.fastpath.templates import HOLDING, OWNER_NUMBER, REFUSAL, pick
from homestay.guard.injection import mask_id, mask_phones
from homestay.models import Enquiry, State

log = logging.getLogger("homestay.handoff")

_HUMAN = re.compile(
    r"\b(speak|talk|connect|call)\b.{0,15}\b(owner|human|person|manager|someone|agent)\b|"
    r"\b(real|human)\s+(person|agent|being)\b|owner\s+se\s+baat|manager\s+se\s+baat",
    re.I,
)
_NUMBER = re.compile(
    r"\b(owner|your|his|her)\b.{0,12}\b(phone|number|contact|whatsapp)\b|\bphone\s+number\b|"
    r"\bcontact\s+number\b|\bnumber\s+do\b|\bcall\s+you\b",
    re.I,
)


@dataclass
class Handoff:
    reason: str
    share_number: bool = False


def asks_human(text: str) -> bool:
    return bool(_HUMAN.search(text))


def asks_number(text: str) -> bool:
    return bool(_NUMBER.search(text))


def decide(enq: Enquiry, state: State) -> Handoff | None:
    """Enquiry-level handoff rules. Facts-level ones (capacity, availability) live in build_facts."""
    intents = set(enq.intents)
    if enq.needs_human:
        return Handoff("needs_owner_decision")
    if "discount" in intents:
        return Handoff("discount_request")  # phase B: code-picked counter-offer
    if "book" in intents:
        return Handoff("booking_request")  # phase B: holds and payment
    if "other" in intents and len(intents) > 1:
        return Handoff("partly_outside_rules")
    if state.low_conf_streak >= 2:
        return Handoff("low_confidence_twice")
    return None


def guest_message(lang: str, reason: str, owner_phone: str, share_number: bool) -> str:
    text = pick(REFUSAL if reason == "injection" else HOLDING, lang)
    if share_number:
        text += " " + pick(OWNER_NUMBER, lang).format(phone=owner_phone)
    return text


def notify_owner(*, guest_id: str, channel: str, state: State, asked: str, bot_said: str, reason: str) -> str:
    """Print and log a summary the owner can act on. Phone numbers are masked in logs."""
    party = f"{state.guests} guests" if state.guests else "party size unknown"
    dates = f"{state.check_in} to {state.check_out}" if state.check_in and state.check_out else "dates unknown"
    summary = (
        f"[OWNER HANDOFF] guest={mask_id(guest_id)} channel={channel} | {dates} | {party}\n"
        f"  asked : {mask_phones(asked[:200])}\n"
        f"  bot   : {bot_said[:200]}\n"
        f"  why   : {reason}"
    )
    log.info(summary.replace("\n", " | "))
    print(summary)
    return summary
