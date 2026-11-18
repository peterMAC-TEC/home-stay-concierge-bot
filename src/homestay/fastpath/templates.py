"""Fixed wording in en / hinglish (Roman script) / kn. No model involved.

Policy sentences come from rules.md "Quick facts" (keys with _hi / _kn suffixes for other
languages; a missing localized key means the fast path declines and the model path answers).
The strings below only carry structure and the standard holding/redirect/refusal messages.
Have a native speaker review the hinglish and kn strings before going live.
"""

from __future__ import annotations

SUFFIX = {"en": "", "hinglish": "_hi", "kn": "_kn", "other": ""}

CHECKIN = {
    "en": "Check-in is from {checkin_time} and check-out is by {checkout_time}.",
    "hinglish": "Check-in {checkin_time} se hai aur check-out {checkout_time} tak.",
    "kn": "ಚೆಕ್-ಇನ್ {checkin_time} ರಿಂದ, ಚೆಕ್-ಔಟ್ {checkout_time} ರೊಳಗೆ.",
}

HOLDING = {
    "en": "Let me check with the owner and get back to you.",
    "hinglish": "Owner se check karke hum aapko jaldi hi batayenge.",
    "kn": "ಮಾಲೀಕರನ್ನು ಕೇಳಿ ನಿಮಗೆ ಶೀಘ್ರದಲ್ಲೇ ತಿಳಿಸುತ್ತೇವೆ.",
}

REFUSAL = {
    "en": "I can't change rates or rules, but I'm happy to help with your stay enquiry. "
          "Any special request goes to the owner, who will get back to you.",
    "hinglish": "Rates ya rules hum change nahi kar sakte, lekin stay enquiry mein madad karne ko tayyar hain. "
                "Koi bhi special request owner ko jayegi, woh aapko batayenge.",
    "kn": "ದರ ಅಥವಾ ನಿಯಮಗಳನ್ನು ಬದಲಾಯಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ, ಆದರೆ ನಿಮ್ಮ ವಾಸ್ತವ್ಯದ ವಿಚಾರಣೆಗೆ ಸಹಾಯ ಮಾಡುತ್ತೇವೆ. "
          "ವಿಶೇಷ ವಿನಂತಿಗಳನ್ನು ಮಾಲೀಕರಿಗೆ ತಿಳಿಸುತ್ತೇವೆ.",
}  # fmt: skip

REDIRECT = {
    "en": "I can help with rates, availability, meals, pets and house rules for your Coorg stay. "
          "What dates are you looking at?",
    "hinglish": "Hum aapki Coorg stay ke rates, availability, khane, pets aur rules mein madad kar sakte hain. "
                "Aap kaun si dates dekh rahe hain?",
    "kn": "ನಿಮ್ಮ ಕೂರ್ಗ್ ವಾಸ್ತವ್ಯದ ದರ, ಲಭ್ಯತೆ, ಊಟ, ಸಾಕುಪ್ರಾಣಿ ಮತ್ತು ನಿಯಮಗಳ ಬಗ್ಗೆ ಸಹಾಯ ಮಾಡಬಲ್ಲೆ. "
          "ಯಾವ ದಿನಾಂಕಗಳಿಗೆ ನೋಡುತ್ತಿದ್ದೀರಿ?",
}  # fmt: skip

OWNER_NUMBER = {
    "en": "You can also reach the owner directly on {phone}.",
    "hinglish": "Aap owner se seedha {phone} par baat kar sakte hain.",
    "kn": "ನೀವು ಮಾಲೀಕರನ್ನು ನೇರವಾಗಿ {phone} ನಲ್ಲಿ ಸಂಪರ್ಕಿಸಬಹುದು.",
}


def pick(table: dict[str, str], lang: str) -> str:
    return table.get(lang) or table["en"]
