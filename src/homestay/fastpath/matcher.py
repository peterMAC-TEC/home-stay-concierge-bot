"""Deterministic fast path: clearly simple, date-free questions answered without a model.

Rule of thumb: if there is ANY doubt, return None and let the model path handle it. Never guess.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from homestay.fastpath.templates import CHECKIN, SUFFIX, pick

_KN = re.compile(r"[ಀ-೿]")
_HINGLISH = {
    "kya", "hai", "hain", "ho", "hoga", "kitna", "kitne", "nahi", "nahin", "mein", "main", "aap",
    "hum", "humein", "chahiye", "karo", "kar", "sakte", "sakta", "milega", "milta", "khana",
    "nashta", "naashta", "ka", "ki", "ke", "se", "par", "kab", "kaise", "kahan", "lekin", "aur",
    "bhai", "ji", "namaste", "dena", "lana", "laa", "le", "jaa", "jana", "raat", "din", "kuttu",
    "kutta", "kutte", "bataiye", "batao", "bata", "chalega", "ya", "koi", "ek", "liye", "chahenge",
    "kaunsi", "kaun", "bhi", "honge", "kijiye", "karenge", "batayein", "aapko", "aapke", "aapka",
    "hamare", "hamara", "kuch", "sab", "wapas", "jaldi", "dekh", "rahe", "rahi",
}  # fmt: skip

# Anything that needs dates, numbers, money, availability, a human, or owner judgement -> model path.
_BLOCK = re.compile(
    r"\d|\b(?:how much|rates?|price\w*|cost\w*|charg\w*|tariff|rent|fees?|kitna|kitne|paisa|rupees?|rs|"
    r"budget|discount\w*|offers?|off|deal|book\w*|reserv\w*|avail\w*|vacan\w*|free|full|rooms?|"
    r"cottages?|suites?|guests?|people|persons?|adults?|kids?|child\w*|group|families|family|"
    r"couples?|friends|weekends?|weekdays?|weeks?|today|tonight|tomorrow|"
    r"(?:jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)[a-z]*|mon(?:day)?|tue[a-z]*|wed[a-z]*|"
    r"thu[a-z]*|fri(?:day)?|sat(?:urday)?|sun(?:day)?|diwali|christmas|new year|dj|party|bonfire|"
    r"events?|wedding|music|human|owner|manager|calls?|phone|number|complain\w*|refund|cancel\w*|"
    r"early|late|extra|weather|rain\w*|temperature|whatsapp)\b|ದರ|ಬೆಲೆ|ಕೊಠಡಿ|ಲಭ್ಯ",
    re.I,
)

# topic -> (ascii word regex, kannada substrings)
_TOPICS: dict[str, tuple[str, tuple[str, ...]]] = {
    "pets": (r"pets?|dogs?|pupp(?:y|ies)|cats?|kutta|kutte|kuttu|kutta|doggo|animals?", ("ನಾಯಿ", "ಸಾಕುಪ್ರಾಣಿ")),
    "meals": (r"breakfast|lunch|dinner|meals?|food|khana|nashta|naashta|tiffin|veg|non-?veg|vegetarian|eggs?",
              ("ಊಟ", "ಉಪಾಹಾರ", "ತಿಂಡಿ")),  # fmt: skip
    "checkin": (r"check-?\s?in|check-?\s?out|checkin|checkout", ("ಚೆಕ್",)),
    "inclusions": (r"inclusions?|amenit\w*|wi-?fi|wifi|parking|facilit\w*|hot water|geyser", ()),
    "rules": (r"rules?|policy|policies|smoking|smoke|alcohol|quiet hours|id proof|photo id|"
              r"niyam|niyamavali", ("ನಿಯಮ",)),  # fmt: skip
    "location": (r"locat\w*|address|where|map|pin|direction\w*|kahan|route", ("ವಿಳಾಸ", "ಎಲ್ಲಿ")),
}
_ORDER = ["checkin", "meals", "inclusions", "pets", "rules", "location"]
_TOPIC_RX = {t: re.compile(rf"\b(?:{w})\b", re.I) for t, (w, _) in _TOPICS.items()}
_TOPIC_KEY = {"pets": "pets", "meals": "meals", "inclusions": "inclusions", "rules": "house_rules",
              "location": "location_policy"}  # fmt: skip

_GREETING_WORDS = {
    "hi", "hii", "hiii", "hello", "hey", "heyy", "hola", "namaste", "namaskara", "namaskar",
    "good", "morning", "afternoon", "evening", "greetings", "there", "dear", "sir", "madam", "ji",
    "helo", "hllo", "sup", "yo",
}  # fmt: skip


def detect_lang(text: str) -> str:
    if _KN.search(text):
        return "kn"
    words = set(re.findall(r"[a-z]+", text.lower()))
    return "hinglish" if len(words & _HINGLISH) >= 2 else "en"


@dataclass
class FastResult:
    text: str
    topics: list[str]
    lang: str


def _is_greeting(text: str) -> bool:
    t = unicodedata.normalize("NFKC", text).lower()
    if _KN.search(t):
        return "ನಮಸ್ಕಾರ" in t and len(_KN.sub("", t).strip(" !.?,")) == 0 and len(t) < 15
    words = re.findall(r"[a-z]+", t)
    return bool(words) and all(w in _GREETING_WORDS for w in words) and len(words) <= 4


def has_content(text: str) -> bool:
    """False for empty or emoji/punctuation-only messages."""
    return any(c.isalnum() for c in text)


def match(text: str, quick: dict[str, str]) -> FastResult | None:
    t = unicodedata.normalize("NFKC", text).strip()
    if not has_content(t):
        return FastResult(_pick_quick(quick, "greeting", "en"), ["greeting"], "en")
    if len(t) > 160 or "\n" in t:
        return None
    lang = detect_lang(t)
    if _is_greeting(t):
        ans = _pick_quick(quick, "greeting", lang)
        return FastResult(ans, ["greeting"], lang) if ans else None

    if _BLOCK.search(t):
        return None
    topics = [k for k in _ORDER
              if _TOPIC_RX[k].search(t) or any(s in t for s in _TOPICS[k][1])]  # fmt: skip
    if not topics and re.search(r"\binclud\w*", t, re.I):
        topics = ["inclusions"]  # bare "what is included?" (a topic word like breakfast wins instead)
    if not topics or len(topics) > 3:
        return None
    parts: list[str] = []
    for k in topics:
        if k == "checkin":
            ans = pick(CHECKIN, lang).format(**quick) if lang in CHECKIN else None
        else:
            ans = _pick_quick(quick, _TOPIC_KEY[k], lang)
        if not ans:
            return None  # a topic we cannot answer in this language: do not guess
        parts.append(ans)
    return FastResult(" ".join(parts), topics, lang)


def _pick_quick(quick: dict[str, str], key: str, lang: str) -> str | None:
    return quick.get(key + SUFFIX.get(lang, "")) if lang != "other" else quick.get(key)
