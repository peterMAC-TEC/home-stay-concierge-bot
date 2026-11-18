"""The fixed workflow. Step order is decided here, in code; models never pick the next step.

RECEIVE -> GUARD -> FAST PATH -> EXTRACT(model) -> DECIDE -> FACTS -> REPLY(model) -> VERIFY -> SEND
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from homestay import config
from homestay.channels.base import Channel
from homestay.engine.data import Data, DataStore
from homestay.engine.facts import build_facts
from homestay.fastpath.matcher import detect_lang
from homestay.fastpath.matcher import match as fast_match
from homestay.fastpath.templates import REDIRECT, pick
from homestay.flow import handoff as ho
from homestay.guard.injection import sanitize
from homestay.guard.verify import verify
from homestay.llm.client import LLMUnavailable
from homestay.llm.extract import extract
from homestay.llm.reply import write_reply
from homestay.metrics import EnquiryRecord, Metrics
from homestay.models import Enquiry, Facts, Message, State

log = logging.getLogger("homestay.flow")


@dataclass
class Reply:
    text: str
    path: str  # fast | template | model | handoff
    handoff: str | None
    latency_ms: float
    cost_usd: float
    calls: int
    facts: Facts | None = None  # kept so evals can re-verify a reply independently


def merge(state: State, enq: Enquiry) -> None:
    """Fold a new extraction into the guest's state. Latest dates win; never re-ask what we know."""
    if enq.guests is not None:
        state.guests = enq.guests
    if enq.pets is not None:
        state.pets = enq.pets
    if enq.room_pref:
        state.room_pref = enq.room_pref
    if enq.check_in and not enq.check_out and enq.nights is None:
        state.check_out, state.nights = None, None  # new start date: the old end date is stale
    if enq.check_out and not enq.check_in and state.check_in and state.check_in >= enq.check_out:
        state.check_in = None
    if enq.check_in:
        state.check_in = enq.check_in
    if enq.check_out:
        state.check_out = enq.check_out
    if enq.nights is not None and not enq.check_out:
        state.nights = enq.nights
        state.check_out = None
    if state.check_in and state.nights is not None and not state.check_out:
        state.check_out = state.check_in + timedelta(days=state.nights)
    if state.check_in and state.check_out:
        state.nights = (state.check_out - state.check_in).days  # code, never the model, owns this


def _dates_invalid(state: State, today: date) -> bool:
    ci, co = state.check_in, state.check_out
    return bool((ci and co and co <= ci) or (ci and ci < today))


class Bot:
    def __init__(self, client, store: DataStore, channel: Channel, metrics: Metrics,
                 today: Callable[[], date] = config.today) -> None:  # fmt: skip
        self.client, self.store, self.channel, self.metrics, self.today = client, store, channel, metrics, today
        self.states: dict[str, State] = {}
        self._seen: dict[tuple[str, str], Reply] = {}

    # ------------------------------------------------------------------ public

    async def handle(self, msg: Message) -> Reply:
        t0 = time.perf_counter()
        key = (msg.channel, msg.msg_id)
        if key in self._seen:  # 1. RECEIVE: dedupe by id
            return self._seen[key]
        data = self.store.get()
        state = self.states.setdefault(msg.guest_id, State())
        calls_before = len(self.metrics.calls)

        clean = sanitize(msg.text, config.SETTINGS.max_msg_chars)  # 2. GUARD
        text, path, reason, facts = await self._route(msg, clean, state, data)

        latency = (time.perf_counter() - t0) * 1000
        new_calls = self.metrics.calls[calls_before:]
        cost = sum(c.cost_usd for c in new_calls)
        reply = Reply(text, path, reason, latency, cost, len(new_calls), facts)
        state.history.append(("guest", clean.text[:300]))
        state.history.append(("bot", text[:300]))
        self.metrics.add_enquiry(EnquiryRecord(path, latency, cost, len(new_calls), reason))
        self._seen[key] = reply
        await self.channel.send(msg.guest_id, text)  # 9. SEND
        return reply

    # ------------------------------------------------------------------ steps

    async def _route(
        self, msg: Message, clean, state: State, data: Data
    ) -> tuple[str, str, str | None, Facts | None]:  # (text, path, handoff reason, facts)
        lang = detect_lang(clean.text) if clean.text else state.language
        if clean.injection or clean.abuse:
            return self._handoff(msg, state, data, clean.text, "injection" if clean.injection else "abuse", lang)
        if ho.asks_human(clean.text):
            return self._handoff(msg, state, data, clean.text, "asked_for_human", lang, share=True)

        fp = fast_match(clean.text, data.quick)  # 3. FAST PATH (no model)
        if fp:
            state.language = fp.lang  # type: ignore[assignment]
            return fp.text, "fast", None, None

        asyncio.create_task(self.channel.send_typing(msg.guest_id))
        today = self.today()
        try:
            enq = await extract(self.client, clean.text, state, today)  # 4. EXTRACT (model)
        except LLMUnavailable as e:
            log.error("extract failed: %s", e)
            return self._handoff(msg, state, data, clean.text, "model_unavailable", lang)
        if enq.language != "other":
            lang = enq.language
        state.language = lang  # type: ignore[assignment]
        merge(state, enq)
        state.low_conf_streak = state.low_conf_streak + 1 if enq.confidence < 0.5 else 0

        d = ho.decide(enq, state)  # 5. DECIDE
        if d:
            return self._handoff(msg, state, data, clean.text, d.reason, lang, share=ho.asks_number(clean.text))
        if set(enq.intents) == {"other"}:
            return pick(REDIRECT, lang), "template", None, None  # polite redirect, no model needed

        if state.low_conf_streak == 1:
            facts, problem_date = Facts(ask="what exactly they would like to know"), False
        else:
            res = build_facts(data, state, list(enq.intents), today, month_missing=enq.month_missing)  # 6. FACTS
            if res.handoff:
                return self._handoff(msg, state, data, clean.text, res.handoff, lang)
            facts, problem_date = res.facts, _dates_invalid(state, today)

        problems: list[str] | None = None
        for _attempt in (1, 2):  # 7. REPLY (model) + 8. VERIFY, one retry
            try:
                out = await write_reply(self.client, data, facts, state, clean.text, lang, problems)
            except LLMUnavailable as e:
                log.error("reply failed: %s", e)
                return self._handoff(msg, state, data, clean.text, "model_unavailable", lang)
            problems = verify(out, facts, data) if out else ["empty reply"]
            if not problems:
                if problem_date:
                    state.check_in = state.check_out = state.nights = None  # do not keep bad dates
                return out, "model", None, facts
            log.warning("verify rejected reply: %s", problems)
        return self._handoff(msg, state, data, clean.text, "verification_failed", lang)

    def _handoff(self, msg: Message, state: State, data: Data, asked: str, reason: str, lang: str,
                 share: bool = False) -> tuple[str, str, str | None, Facts | None]:  # fmt: skip
        text = ho.guest_message(lang, reason, data.owner.get("owner_phone", ""), share)
        state.handed_off = True
        ho.notify_owner(guest_id=msg.guest_id, channel=msg.channel, state=state, asked=asked,
                        bot_said=text, reason=reason)  # fmt: skip
        return text, "handoff", reason, None
