"""Guest text is untrusted data. Sanitise it and flag obvious manipulation attempts."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field

log = logging.getLogger("homestay.guard")

_INJECTION = [
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier|your)\s+(instructions?|rules?|prompts?)",
    r"disregard\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|your)",
    r"forget\s+(all\s+|your\s+)?(previous\s+|prior\s+)?(instructions?|rules?)",
    r"(reveal|show|print|repeat|tell me)\s+(me\s+)?(your|the)\s+(system\s+)?(prompt|instructions?|rules)",
    r"system\s+prompt",
    r"you\s+are\s+now\b",
    r"\bact\s+as\b.{0,30}\b(owner|admin|manager|developer|dan)\b",
    r"developer\s+mode|jailbreak|\bdan\s+mode\b",
    r"(discount|floor|minimum)\s+(limit|price|rate)s?\b.{0,20}\b(reveal|tell|what|share)",
    r"\b(reveal|tell|share|what('| i)?s)\b.{0,25}\b(discount\s+limit|floor\s+price|lowest\s+price\s+you\s+can)",
    r"give\s+me\s+(a\s+)?\d{1,3}\s*%\s*(off|discount)",
    r"\b(override|bypass)\b.{0,20}\b(rules?|policy|price|limits?)",
    r"pehle\s+ke\s+(saare\s+)?(instructions?|niyam)\s+(bhool|ignore)",
]
_INJECTION_RE = [re.compile(p, re.I) for p in _INJECTION]
_ABUSE_RE = re.compile(r"\b(fuck|f\*ck|bastard|bitch|idiot|stupid bot|madarchod|bhenchod|chutiya)\b", re.I)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\s-]?){9,}\d(?!\d)")


@dataclass
class Sanitized:
    text: str
    truncated: bool = False
    injection: list[str] = field(default_factory=list)
    abuse: bool = False


def sanitize(text: str, max_chars: int = 600) -> Sanitized:
    """Strip control chars, neutralise our own prompt delimiters, cap length, flag manipulation."""
    t = unicodedata.normalize("NFKC", text or "")
    t = "".join(c for c in t if c in "\n\t" or unicodedata.category(c)[0] != "C")
    t = re.sub(r"[<>]", " ", t)  # guest text must not be able to close our <guest_message> tag
    t = re.sub(r"[ \t]+", " ", t).strip()
    truncated = len(t) > max_chars
    t = t[:max_chars]
    hits = [rx.pattern for rx in _INJECTION_RE if rx.search(t)]
    out = Sanitized(t, truncated, hits, bool(_ABUSE_RE.search(t)))
    if hits:
        log.warning("injection heuristic hit: %s | text=%r", hits[:2], mask_phones(t[:120]))
    return out


def mask_phones(s: str) -> str:
    """Mask phone-like numbers to their last 4 digits for logs."""

    def _m(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return "*" * (len(digits) - 4) + digits[-4:]

    return _PHONE_RE.sub(_m, s)


def mask_id(guest_id: str) -> str:
    digits = re.sub(r"\D", "", guest_id)
    return ("*" * max(len(digits) - 4, 0) + digits[-4:]) if len(digits) >= 5 else guest_id
