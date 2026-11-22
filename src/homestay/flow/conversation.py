"""The fixed workflow. Step order is decided here, in code; models never pick the next step.

RECEIVE -> GUARD -> FAST PATH -> EXTRACT(model) -> DECIDE -> FACTS -> REPLY(model) -> VERIFY -> SEND
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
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
from homestay.guard.verify import language_problem, verify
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
    trace: list[dict] = field(default_factory=list)  # what each workflow step did (for the demo UI)
    calls_detail: list[dict] = field(default_factory=list)  # one entry per model call: model, ms, tokens, cost
    owner_summary: str | None = None  # set when the owner was notified


def _step(trace: list[dict], step: str, status: str, note: str = "", **data) -> None:
    trace.append({"step": step, "status": status, "note": note, "data": data})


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
        self._owner_summary: str | None = None  # set by _handoff, read by handle()

    # ------------------------------------------------------------------ public

    async def handle(self, msg: Message) -> Reply:
        t0 = time.perf_counter()
        key = (msg.channel, msg.msg_id)
        if key in self._seen:  # 1. RECEIVE: dedupe by id
            return self._seen[key]
        data = self.store.get()
        state = self.states.setdefault(msg.guest_id, State())
        calls_before = len(self.metrics.calls)

        trace: list[dict] = []
        _step(trace, "receive", "ok", f"{len(msg.text)} characters on {msg.channel}")
        clean = sanitize(msg.text, config.SETTINGS.max_msg_chars)  # 2. GUARD
        flagged = bool(clean.injection or clean.abuse)
        _step(trace, "guard", "flagged" if flagged else "ok",
              "manipulation attempt detected" if clean.injection else "abusive language" if clean.abuse
              else "cleaned and capped" if clean.truncated else "clean",
              injection=bool(clean.injection), abuse=clean.abuse, truncated=clean.truncated)  # fmt: skip
        text, path, reason, facts = await self._route(msg, clean, state, data, trace)

        latency = (time.perf_counter() - t0) * 1000
        new_calls = self.metrics.calls[calls_before:]
        cost = sum(c.cost_usd for c in new_calls)
        reply = Reply(text, path, reason, latency, cost, len(new_calls), facts, trace,
                      [asdict(c) for c in new_calls], self._owner_summary)  # fmt: skip
        self._owner_summary = None
        _step(trace, "send", "ok", f"{path} reply, {latency:.0f} ms")
        state.history.append(("guest", clean.text[:300]))
        state.history.append(("bot", text[:300]))
        self.metrics.add_enquiry(EnquiryRecord(path, latency, cost, len(new_calls), reason))
        self._seen[key] = reply
        await self.channel.send(msg.guest_id, text)  # 9. SEND
        return reply

    # ------------------------------------------------------------------ steps

    async def _route(
        self, msg: Message, clean, state: State, data: Data, trace: list[dict]
    ) -> tuple[str, str, str | None, Facts | None]:  # (text, path, handoff reason, facts)
        lang = detect_lang(clean.text) if clean.text else state.language
        if clean.injection or clean.abuse:
            reason = "injection" if clean.injection else "abuse"
            return self._handoff(msg, state, data, clean.text, reason, lang, trace=trace)
        if ho.asks_human(clean.text):
            return self._handoff(msg, state, data, clean.text, "asked_for_human", lang, share=True, trace=trace)

        fp = fast_match(clean.text, data.quick)  # 3. FAST PATH (no model)
        if fp:
            state.language = fp.lang  # type: ignore[assignment]
            _step(trace, "fastpath", "hit", f"answered from rules.md, no model call ({', '.join(fp.topics)})",
                  topics=fp.topics, language=fp.lang)  # fmt: skip
            return fp.text, "fast", None, None
        _step(trace, "fastpath", "miss", "needs the model path")

        asyncio.create_task(self.channel.send_typing(msg.guest_id))
        today = self.today()
        try:
            enq = await extract(self.client, clean.text, state, today)  # 4. EXTRACT (model)
        except LLMUnavailable as e:
            log.error("extract failed: %s", e)
            _step(trace, "extract", "failed", "no model could be reached in time")
            return self._handoff(msg, state, data, clean.text, "model_unavailable", lang, trace=trace)
        if enq.language != "other":
            lang = enq.language
        state.language = lang  # type: ignore[assignment]
        merge(state, enq)
        state.low_conf_streak = state.low_conf_streak + 1 if enq.confidence < 0.5 else 0
        note = f"{enq.language}, confidence {enq.confidence:g}, intents: {', '.join(enq.intents)}"
        _step(trace, "extract", "ok", note,
              enquiry=enq.model_dump(mode="json", exclude_defaults=True) | {"intents": list(enq.intents)})  # fmt: skip

        d = ho.decide(enq, state)  # 5. DECIDE
        if d:
            _step(trace, "decide", "handoff", f"rule: {d.reason}")
            return self._handoff(msg, state, data, clean.text, d.reason, lang,
                                 share=ho.asks_number(clean.text), trace=trace)  # fmt: skip
        if set(enq.intents) == {"other"}:
            _step(trace, "decide", "template", "off-topic small talk: polite redirect, no second model call")
            return pick(REDIRECT, lang), "template", None, None  # polite redirect, no model needed
        _step(trace, "decide", "continue", "within what the bot may answer")

        if state.low_conf_streak == 1:
            facts, problem_date = Facts(ask="what exactly they would like to know"), False
            _step(trace, "facts", "ok", "low confidence: asking a clarifying question", facts=facts.render())
        else:
            res = build_facts(data, state, list(enq.intents), today, month_missing=enq.month_missing)  # 6. FACTS
            if res.handoff:
                _step(trace, "facts", "handoff", f"code stopped: {res.handoff}")
                return self._handoff(msg, state, data, clean.text, res.handoff, lang, trace=trace)
            facts, problem_date = res.facts, _dates_invalid(state, today)
            _step(trace, "facts", "ok", "computed by code from data/: the only source of numbers", facts=facts.render())

        problems: list[str] | None = None
        for attempt in (1, 2):  # 7. REPLY (model) + 8. VERIFY, one retry
            try:
                out = await write_reply(self.client, data, facts, state, clean.text, lang, problems)
            except LLMUnavailable as e:
                log.error("reply failed: %s", e)
                _step(trace, "reply", "failed", "no model could be reached in time")
                return self._handoff(msg, state, data, clean.text, "model_unavailable", lang, trace=trace)
            _step(trace, "reply", "ok", f"attempt {attempt}", text=out, attempt=attempt)
            problems = verify(out, facts, data) if out else ["empty reply"]
            if not problems and attempt == 1 and (lp := language_problem(out, lang)):
                problems = [lp]  # one retry for the wrong language; on the second try it is accepted (numbers are safe)
            if not problems:
                _step(trace, "verify", "pass", "every amount, date and count matches the facts", attempt=attempt)
                if problem_date:
                    state.check_in = state.check_out = state.nights = None  # do not keep bad dates
                return out, "model", None, facts
            _step(trace, "verify", "fail", "reply rejected" + (": retrying once" if attempt == 1 else ""),
                  problems=problems, attempt=attempt)  # fmt: skip
            log.warning("verify rejected reply: %s", problems)
        return self._handoff(msg, state, data, clean.text, "verification_failed", lang, trace=trace)

    def _handoff(
        self, msg: Message, state: State, data: Data, asked: str, reason: str, lang: str,
        share: bool = False, trace: list[dict] | None = None,
    ) -> tuple[str, str, str | None, Facts | None]:  # fmt: skip
        text = ho.guest_message(lang, reason, data.owner.get("owner_phone", ""), share)
        state.handed_off = True
        self._owner_summary = ho.notify_owner(guest_id=msg.guest_id, channel=msg.channel, state=state, asked=asked,
                                              bot_said=text, reason=reason)  # fmt: skip
        if trace is not None:
            _step(trace, "handoff", "handoff", f"owner notified: {reason}", reason=reason)
        return text, "handoff", reason, None
