"""MODEL step (b): word the reply around values handed to it. Static prefix first, dynamic last."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from homestay.config import SETTINGS
from homestay.engine.data import Data
from homestay.llm.client import LLMClient, cached
from homestay.models import Facts, State

_PROMPT = Path(__file__).parent / "prompts" / "reply_system.md"
_LANG = {"en": "English", "hinglish": "Hinglish (Hindi in Roman script mixed with English)",
         "kn": "Kannada", "other": "the guest's language"}  # fmt: skip


@cache
def _template() -> str:
    return _PROMPT.read_text(encoding="utf-8")


def static_prefix(data: Data) -> str:
    """Role + tone + rules.md. Identical across guests so a provider cache can hit on it."""
    return _template().format(property_name=data.quick["property_name"], rules=data.rules_text.strip())


def build_user_message(facts: Facts, state: State, text: str, lang: str, problems: list[str] | None) -> str:
    history = "\n".join(f"{role}: {t}" for role, t in state.history) or "(none)"
    fix = ""
    if problems:
        fix = (
            "\nYOUR PREVIOUS REPLY WAS REJECTED: " + "; ".join(problems[:4])
            + ". Rewrite it fixing this: use ONLY values that appear in FACTS or RULES, and write in reply_language."
        )
    return (
        f"<facts>\n{facts.render()}\n</facts>\n"
        f"known_state: {state.brief()}\n"
        f"recent_messages:\n{history}\n"
        f"<guest_message>\n{text}\n</guest_message>\n"
        f"reply_language: {_LANG.get(lang, _LANG['other'])}{fix}"
    )


def trim_to_sentence(text: str) -> str:
    """If max_tokens cut the reply mid-sentence, drop the dangling fragment."""
    text = text.strip()
    if text and text[-1] in ".!?।…)" or not re.search(r"[.!?।]", text):
        return text
    return re.sub(r"[^.!?।]*$", "", text).strip() or text


async def write_reply(
    client: LLMClient, data: Data, facts: Facts, state: State, text: str, lang: str,
    problems: list[str] | None = None,
) -> str:  # fmt: skip
    res = await client.call(
        purpose="reply",
        system=[cached(static_prefix(data))],
        messages=[{"role": "user", "content": build_user_message(facts, state, text, lang, problems)}],
        max_tokens=SETTINGS.reply_max_tokens,
        temperature=SETTINGS.reply_temperature,
        stub={"facts": facts, "lang": lang},
    )
    reply = res.text.strip()
    return trim_to_sentence(reply) if res.stop_reason == "max_tokens" else reply
