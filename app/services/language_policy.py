"""IN SIMPLE WORDS:
Decides which language the bot replies in. Supported: English, Hindi, Hinglish, Marathi, Tamil and Bengali.
The user can ask for a language at any time ("reply in Tamil", "मराठीत बोला"); that choice is then kept until they
ask for another one. Without a choice the bot follows the language the user writes in, but one-word answers, isolated
English words and pasted scam messages do not change it.
FLOW: message -> switch_request()? yes -> that language, marked as the user's own choice
              -> no -> detected_language() -> next_language(current language, detected) -> reply language
WHAT'S INSIDE (technical, in easy words):
- parse_language("ta" | "Tamil" ...) -> Language | None: the API / test-chat language picker value.
- switch_request(text) -> (Language | None, only): the language asked for in this message; only=True when the message
  contains nothing else, so no agent has to look at it.
- detected_language(message, triage_language) -> Language: language of THIS message (Agent 1's answer when it ran;
  for mixed text the Indian language in it).
- next_language(state, message, detected) -> str: the reply language. `conversations.language` stores it and
  facts["language_explicit"] says whether the user chose it, so no extra table or column is needed.
Used by app/graph/nodes.py and services/conversation_controller.py."""

from __future__ import annotations

import re

from app.schemas.agent3 import ConversationState
from app.schemas.triage import Language
from app.utils.input_normalizer import detect_language, devanagari_is_clear, main_language, normalize
from app.utils.reply_words import END, START

_F = re.IGNORECASE | re.UNICODE

SUPPORTED = (Language.ENGLISH, Language.HINDI, Language.HINGLISH, Language.MARATHI, Language.TAMIL, Language.BENGALI)
_CODES = {"en": Language.ENGLISH, "hi": Language.HINDI, "hinglish": Language.HINGLISH,
          "mr": Language.MARATHI, "ta": Language.TAMIL, "bn": Language.BENGALI}

# How each language is called in the supported languages. Hinglish before Hindi ("roman hindi").
_NAMES: list[tuple[Language, str]] = [
    (Language.HINGLISH, r"hinglish|roman hindi|हिंग्लिश"),
    (Language.ENGLISH, r"english|angrezi|angreji|अंग्रेजी|अंग्रेज़ी|अँग्रेजी|इंग्लिश|इंग्रजी|ஆங்கில\w*|இங்கிலீஷ்|ইংরেজি|ইংলিশ"),
    (Language.HINDI, r"hindi|हिंदी|हिन्दी|हिंदि|இந்தி|ஹிந்தி|হিন্দি"),
    (Language.MARATHI, r"marathi|मराठी|மராத்தி|মারাঠি"),
    (Language.TAMIL, r"tamil|tamizh|तमिल|तमिळ|तामिळ|தமிழ்?|তামিল"),
    (Language.BENGALI, r"bengali|bangla|बंगाली|बांग्ला|बंगला|வங்காள\w*|பெங்காலி|বাংলা|বাঙলা"),
]
_NAME = "(?:" + "|".join(f"(?P<l{i}>{p})" for i, (_, p) in enumerate(_NAMES)) + ")"
_GAP = r"[^.!?।\n]"
_SWITCH_PATTERNS = [
    # "reply in Tamil", "can you speak Marathi", "switch to English"
    re.compile(
        rf"\b(?:reply|respond|answer|speak|talk|write|chat|switch|change|continue|explain|use|prefer|want|tell me|say it)\b"
        rf"{_GAP}{{0,25}}?\b{_NAME}(?![a-z])", _F),
    # "hindi me baat karo", "हिंदी में बताइए", "मराठीत बोला", "தமிழில் பேசுங்கள்", "বাংলায় বলুন"
    re.compile(
        rf"{START}{_NAME}{_GAP}{{0,16}}?(?:baat|bolo|boliye|bolna|batao|bataiye|bataye|jawab|likho|likhiye|samjhao|reply|"
        rf"बात|बोल|बता|जवाब|लिख|समझा|रिप्लाई|सांग|उत्तर|लिह|समजाव|பேச|பேசு|சொல்|பதில்|எழுது|விளக்க|"
        rf"কথা|বল|উত্তর|লিখ|জবাব|বোঝা)[^\s.!?।,]*", _F),
    # the whole message is just the language: "Tamil", "in hindi please", "தமிழ்"
    re.compile(
        rf"^\W*(?:in |only |please |pls |ab |अब |आता )*{_NAME}[^\s.!?।,]*"
        rf"(?:\s+(?:please|pls|only|me|mein|में|मध्ये|language|bhasha|भाषा|மொழி|ভাষা))*\W*$", _F),
]
# "the caller was speaking in Hindi", "he told me to talk in English": about somebody else, not a request to us.
_SOMEBODY_ELSE = re.compile(
    r"\b(?:he|she|they|caller|scammer|person|someone|somebody|officer|asked|told|was|were|woh|wo|usne|unhone|bol raha|bola tha)\b"
    r"|रहा था|रहे थे|रही थी|उसने|उन्होंने|त्याने|त्यांनी|बोलत होत|அவர்|அவன்|அவள்|ஒருவர்|তিনি|তারা|লোকটা|বলছিল",
    _F,
)
_NOT_BEFORE = re.compile(r"(?:\bdon'?t|\bdo not|\bnot|\bnever|\bnahi|\bmat|नहीं|मत|नको)\W+(?:\w+\W+){0,3}$", _F)
_FILLER = re.compile(
    r"^(?:please|pls|plz|kindly|can|could|will|would|you|u|i|me|my|to|now|from|on|only|with|instead|hi|hello|ok|okay|and|"
    r"karo|karein|kijiye|kariye|mujhse|mujhe|se|ab|"
    r"प्लीज|कृपया|अब|मुझसे|मुझे|करो|करें|करिए|कीजिए|दो|दीजिए|में|से|माझ्याशी|मला|आता|करा|द्या|"
    r"தயவுசெய்து|தயவு|செய்து|என்னிடம்|எனக்கு|இனி|இப்போது|"
    r"দয়া|করে|আমার|আমাকে|সাথে|এখন|থেকে|দিন|করুন|একটু)$", _F)
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|i've|my|me|we|our|mera|meri|mere|mujhe|maine|main)\b"
    r"|मैं|मेर|मुझे|हमार|माझ|मला|आम्ह|நான்|என்|எனக்கு|আমি|আমার|আমাকে|আমরা", _F)
_MIN_WORDS = 3  # shorter messages are too ambiguous to change the language of a running conversation


def parse_language(value: str | None) -> Language | None:
    v = (value or "").strip().lower()
    return _CODES.get(v) or next((lang for lang in SUPPORTED if lang.value.lower() == v), None)


def switch_request(text: str) -> tuple[Language | None, bool]:
    for pattern in _SWITCH_PATTERNS:
        for m in pattern.finditer(text):
            before = re.split(r"[.!?।\n,]", text[: m.start()])[-1]
            if _NOT_BEFORE.search(before) or _SOMEBODY_ELSE.search(before + m.group(0)):
                continue
            language = next(lang for i, (lang, _) in enumerate(_NAMES) if m.group(f"l{i}"))
            tail = re.match(r"[^\s.!?।,]*", text[m.end():]).end()  # the rest of an inflected word
            rest = re.findall(r"[^\s.!?।,;:]+", text[: m.start()] + " " + text[m.end() + tail:])
            return language, not [w for w in rest if not _FILLER.match(w)]
    return None, False


def detected_language(message: str, triage_language: Language | None = None) -> Language:
    language = triage_language
    if language in (None, Language.UNKNOWN, Language.OTHER, Language.MIXED):
        language = detect_language(message)
    if language == Language.MIXED:
        language = main_language(message)
    if language == Language.HINDI and not re.search(r"[\u0900-\u097F]", message):
        language = Language.HINGLISH  # Hindi written in Latin letters
    return language


def _forwarded(message: str) -> bool:
    """A pasted scam message ("Dear customer, your KYC ...") says nothing about the language the user prefers."""
    return normalize(message).features["suspicious_content"] and not _FIRST_PERSON.search(message)


def next_language(state: ConversationState, message: str, detected: Language) -> str:
    current = state.language
    if current and state.facts.get("language_explicit"):
        return current
    if detected in (Language.UNKNOWN, Language.OTHER, Language.MIXED):
        return current or Language.ENGLISH.value
    if not current or current == detected.value:
        return detected.value
    if len(message.split()) < _MIN_WORDS or _forwarded(message):
        return current
    if detected == Language.ENGLISH and (state.workflow_active or len(message.strip()) < 40):
        return current
    if {current, detected.value} == {Language.HINDI.value, Language.MARATHI.value} and not devanagari_is_clear(message):
        return current
    return detected.value
