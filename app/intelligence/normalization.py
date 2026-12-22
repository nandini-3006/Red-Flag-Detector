"""IN SIMPLE WORDS:
Text cleaning helpers: makes a standard copy of text, creates fingerprints to spot exact and
near-identical copies, picks out important keywords, detects language, and hides personal details
(OTPs, card numbers, Aadhaar, e-mails) before anything is stored.
FLOW: text -> clean copy -> fingerprint / template / keywords / language / redacted copy
WHAT'S INSIDE (technical, in easy words):
- clean_text, canonical(text) -> str: normalized text for comparison.
- fingerprint(text) / content_fingerprint(...) -> str: hash used to detect duplicates.
- template_text / template_hash: same hash for messages that differ only in numbers / names.
- keywords(text) -> list[str]: important words (stop-words removed) for keyword search.
- build_search_text(...) -> str, language_of(text) -> Language.
- redact_personal(text) -> str: removes Aadhaar, PAN, card / long numbers, OTP codes, names, emails
  before a user report is stored.

Text normalization for intelligence: canonical forms, fingerprints, template keys, redaction and
search text. Original text is always kept separately for evidence; these forms are for matching.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from app.intelligence.indicators import EMAIL_OR_UPI_RE, IN_MOBILE_RE, URL_RE, refang
from app.schemas.triage import Language
from app.utils.input_normalizer import _HINGLISH_MARKERS, detect_language, normalize

# Letters/digits of Latin and the Indic blocks (Devanagari .. Malayalam), including combining vowel signs.
WORD_RE = re.compile(r"[\wऀ-ൿ]+")
_FORWARD_MARKERS = re.compile(r"^\s*(forwarded( many times)?|fwd:?|fw:?)\s*", re.IGNORECASE)
_STOPWORDS = frozenset(
    """a an the is are was were be been to of in on at for from by with and or not no this that these those it its your you
    our we they he she his her them i me my as if then than so do does did have has had will would can could should may
    please dear sir madam hai hain ka ki ke ko se me mein par aur ya bhi nahi kya ho kar karo karein yeh ye woh wo
    aap aapka aapke aapki tum tumhara hum""".split()
)


def clean_text(text: str) -> str:
    """NFKC, invisible/control characters removed, whitespace collapsed (reuses Agent 1's normalizer)."""
    return normalize(text or "", max_llm_chars=100_000, max_detection_chars=100_000).clean


def canonical(text: str) -> str:
    """Lower-cased, punctuation-free form used for exact-duplicate detection of forwards."""
    text = _FORWARD_MARKERS.sub("", clean_text(text))
    return " ".join(WORD_RE.findall(text.lower()))


def fingerprint(text: str) -> str:
    return hashlib.sha256(canonical(text).encode("utf-8")).hexdigest()


def template_text(text: str) -> str:
    """Same message template with different numbers/links collapses to the same string."""
    t = refang(clean_text(text))
    t = URL_RE.sub(" urltoken ", t)
    t = EMAIL_OR_UPI_RE.sub(" idtoken ", t)
    t = IN_MOBILE_RE.sub(" phonetoken ", t)
    t = re.sub(r"\d+", "0", t)
    return canonical(t)


def template_hash(text: str) -> str:
    return hashlib.sha256(template_text(text).encode("utf-8")).hexdigest()


def content_fingerprint(*parts: str | None) -> str:
    return fingerprint(" ".join(p for p in parts if p))


def keywords(text: str, *, limit: int = 12) -> list[str]:
    """Distinct informative tokens, longest first. Safe for SQL full-text (only word characters)."""
    seen: dict[str, None] = {}
    for token in WORD_RE.findall(canonical(text)):
        if len(token) < 3 or token in _STOPWORDS or token.isdigit():
            continue
        seen.setdefault(token, None)
    return sorted(seen, key=len, reverse=True)[:limit]


def build_search_text(*parts: str | None, max_chars: int = 6000) -> str:
    joined = " \n".join(clean_text(p) for p in parts if p)
    return joined[:max_chars]


def language_of(text: str) -> Language:
    """Agent 1's detector, plus a density check for long texts: two Hinglish marker words in a long English
    article (e.g. "hai", "to") do not make it Hinglish."""
    sample = clean_text(text)[:4000]
    language = detect_language(sample)
    if language == Language.HINGLISH:
        words = len(re.findall(r"[A-Za-z]+", sample))
        if words > 40 and len(_HINGLISH_MARKERS.findall(sample)) / words < 0.05:
            return Language.ENGLISH
    return language


# ---- redaction of user-submitted messages --------------------------------------------------------

_AADHAAR = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_CARD = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")
_LONG_NUMBER = re.compile(r"(?<!\d)\d{9,18}(?!\d)")
_CODE_NEAR_KEYWORD = re.compile(
    r"((?:otp|code|pin|password|passcode|cvv|ओटीपी|पिन|ஓடிபி|ওটিপি|পিন)\D{0,20})(\d{4,8})(?!\d)|(?<!\d)(\d{4,8})(?!\d)(\D{0,25}(?:otp|is your|code|pin|ओटीपी|ஓடிபி|ওটিপি))",
    re.IGNORECASE,
)
_SALUTATION_NAME = re.compile(
    r"\b((?i:dear|hi|hello|hey|namaste|priya)|प्रिय|नमस्ते)\s+(?:(?i:mr|mrs|ms|shri|smt)\.?\s*)?([A-Z][A-Za-z]{1,20}(?:\s+[A-Z][A-Za-z]{1,20})?)\b",
)
_NOT_NAMES = {"customer", "user", "sir", "madam", "valued", "valued customer", "member", "friend", "all", "team", "subscriber"}
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def redact_personal(text: str) -> str:
    """Remove personal data that is not needed to recognize a scam: OTP/PIN codes, card, account, Aadhaar and
    PAN numbers, email addresses and the recipient's name in a salutation. Scam indicators (links, UPI IDs,
    the scammer's callback number) are kept because they identify the campaign. Names inside the body
    cannot be detected reliably and are a documented limitation."""
    text = clean_text(text)
    # Protect phone numbers so the long-number rules below do not eat them.
    phones: list[str] = []

    def keep_phone(m: re.Match[str]) -> str:
        phones.append(m.group(0))
        return f"\x00{len(phones) - 1}\x00"

    text = IN_MOBILE_RE.sub(keep_phone, text)
    text = _CODE_NEAR_KEYWORD.sub(lambda m: (m.group(1) + "[code]") if m.group(1) is not None else ("[code]" + (m.group(4) or "")), text)
    text = _CARD.sub(lambda m: "[card-or-account-number]" if sum(c.isdigit() for c in m.group()) >= 13 else m.group(), text)
    text = _AADHAAR.sub("[aadhaar]", text)
    text = _LONG_NUMBER.sub("[account-number]", text)
    text = _PAN.sub("[pan]", text)
    text = _EMAIL.sub("[email]", text)
    text = _SALUTATION_NAME.sub(lambda m: m.group(0) if m.group(2).lower() in _NOT_NAMES else f"{m.group(1)} [name]", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: phones[int(m.group(1))], text)
