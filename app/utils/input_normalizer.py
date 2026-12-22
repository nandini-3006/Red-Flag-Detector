"""IN SIMPLE WORDS:
Cleans the user's message before anything else reads it: fixes spacing and odd characters, hides OTPs
and card numbers for logs and Gemini, detects the language and finds simple features like links.
FLOW: raw message -> clean copy for matching + safe copy for Gemini + language + features
WHAT'S INSIDE (technical, in easy words):
- normalize(text) -> NormalizedInput: removes invisible / control characters and extra spaces, truncates long
  text, and sets features: has_url, has_phone, greeting, suspicious content, question, prompt injection ...
- detect_language(text) -> Language: from the script (Devanagari, Tamil ...) and Hinglish/Marathi marker words.
- mask_sensitive(text) -> str: hides digit runs (OTP, PIN, card, account, phone) and emails / UPI IDs before logging or Gemini.
- class NormalizedInput: original, clean, match_text, llm_text, is_empty, truncated, has_url, has_phone, features.

Layer A: input normalization plus cheap deterministic text features.

The original message is never modified; normalized copies are produced for matching and for the LLM.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.schemas.triage import Language

# Zero-width and bidi control characters often used to hide text from filters.
_INVISIBLE = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS = re.compile(r"[ \t ]+")
_MANY_NEWLINES = re.compile(r"\n{3,}")

URL_RE = re.compile(
    r"(?:https?://|www\.)\S+|\b[a-z0-9-]+\.(?:com|in|net|org|co|xyz|top|info|online|site|link|ly|me|app|live|club|shop)(?:/\S*)?\b",
    re.IGNORECASE,
)
PHONE_RE = re.compile(r"(?:\+91[\s-]?)?\b[6-9]\d{9}\b")
_LONG_DIGITS = re.compile(r"\d[\d\s-]{2,}\d")
_EMAIL_OR_VPA = re.compile(r"\b[\w.+-]+@[\w.-]+\b")

# Unicode script ranges for Indian languages.
_SCRIPTS: dict[str, tuple[int, int]] = {
    "devanagari": (0x0900, 0x097F),
    "bengali": (0x0980, 0x09FF),
    "gurmukhi": (0x0A00, 0x0A7F),
    "gujarati": (0x0A80, 0x0AFF),
    "odia": (0x0B00, 0x0B7F),
    "tamil": (0x0B80, 0x0BFF),
    "telugu": (0x0C00, 0x0C7F),
    "kannada": (0x0C80, 0x0CFF),
    "malayalam": (0x0D00, 0x0D7F),
}
_SCRIPT_LANGUAGE = {
    "bengali": Language.BENGALI,
    "gurmukhi": Language.PUNJABI,
    "gujarati": Language.GUJARATI,
    "odia": Language.ODIA,
    "tamil": Language.TAMIL,
    "telugu": Language.TELUGU,
    "kannada": Language.KANNADA,
    "malayalam": Language.MALAYALAM,
}

# Marathi and Hindi share Devanagari; these are common Marathi-only function words.
_MARATHI_WORDS = frozenset(
    "आहे आहेत आहोत नाही माझ्या माझे माझा माझी मला मी आम्ही तुम्ही तुमचे तुमचा तुमची तुमच्या झाले झाला झाली केले केला केली "
    "आणि काय कसे कशी पाठवा पाठवले सांगा सांगितले सांगितला करा गेले गेला गेली होते होता त्यांनी त्याने दिला दिले दिली काल "
    "होय नको कोणी कोणीतरी मध्ये बँक बँकेत बँकेचे हे हा लगेच वीज खाते खात्यातून कापले मागितला मागितले मागत".split()
)
_MARATHI_ENDINGS = ("च्या", "ांनी", "ातून", "साठी", "वरून", "मध्ये", "मधून", "कडून")
_HINDI_WORDS = frozenset(
    "है हैं नहीं मैं मैंने मेरे मेरा मेरी मुझे मुझसे था थी थे हूँ हूं और क्या को से के में गया गए गये गई दिया लिया किया कि यह ये "
    "वो वह हुआ हुई हाँ हां आपका आपके आपकी आप बैंक उसने उन्होंने रहा रहे रही कोई कैसे".split()
)
# Romanized Hindi function words that mark Hinglish.
_HINGLISH_MARKERS = re.compile(
    r"\b(hai|hain|nahi|nahin|nhi|mera|meri|mere|maine|mujhe|kya|kyu|kyun|kaise|kar|karo|karna|kiya|"
    r"gaya|gaye|gayi|ho|hua|hui|raha|rahi|paisa|paise|bhai|bhaiya|aap|aapka|tum|yeh|ye|woh|wo|"
    r"diya|liya|bata|bataya|batao|abhi|jaldi|agar|lekin|sab|kuch|koi|accha|acha|theek|thik|wala|wali|karein|karen|kare|karu|karun|kahan|kaha|kab|kyon|chahiye|sakta|sakte|tha|thi|hoga|gayi|liye|wale|sahi|aaj|kal|ke|ki|ka|se|ko)\b",
    re.IGNORECASE,
)

GREETING_RE = re.compile(
    r"^\s*(hi+|hii+|hello+|hey+|hola|namaste|namaskar|namaskaram|vanakkam|nomoskar|sat sri akal|"
    r"good (morning|afternoon|evening|night)|thanks?( you)?|thank u|thx|ok(ay)?|bye|"
    r"नमस्ते|नमस्कार|धन्यवाद|शुक्रिया|ठीक आहे|வணக்கம்|நன்றி|நமஸ்காரம்|নমস্কার|হ্যালো|ধন্যবাদ)"
    r"([\s!.,🙏👋😊]*(how are you( doing)?|how r u|kaise ho( aap)?|aap kaise ho|kya haal hai|kaisa hai|there|ji))*[\s!.,?🙏👋😊]*$",
    re.IGNORECASE,
)

# Markers that a pasted message looks like a scam/phishing lure (used for "verify" intent, not verdicts).
SUSPICIOUS_CONTENT_RE = re.compile(
    r"\b(kyc|pan ?card|aadhaar|account (will be|has been|is) (blocked|suspended|closed|frozen)|"
    r"(blocked|suspended|deactivated) (today|tonight|within)|electricity|bijli|power (supply|connection)|"
    r"disconnect(ed|ion)?|bill (is )?(pending|due|unpaid)|refund|cashback|lottery|prize|you (have )?won|"
    r"winner|reward points|job offer|work from home|part[- ]time|daily (income|earning)|earn (rs|₹|\d)|"
    r"task|like (videos|youtube)|telegram|investment|double (your|money)|customs|parcel|courier|fedex|"
    r"digital arrest|cbi|police|narcotics|dear customer|click (here|the link|below)|verify (your|now)|"
    r"update (your|now)|apk|loan approved|pre-approved|collect request|account (will )?(get )?block|block ho jayega|block (ho|हो) (jayega|जाएगा)|"
    r"(send|share|enter) (the |your )?(otp|upi pin) to)\b",
    re.IGNORECASE,
)
# The same markers in Hindi, Marathi, Tamil and Bengali script (no \\b: it splits Indic words at vowel signs).
_SUSPICIOUS_INDIC_RE = re.compile(
    r"केवाईसी|केवायसी|கேஒய்சி|কেওয়াইসি|बिजली|वीज|மின்சார|மின் இணைப்பு|বিদ্যুৎ|लॉटरी|லாட்டரி|লটারি|इनाम|बक्षीस|பரிசு|পুরস্কার|"
    r"रिफंड|ரீஃபண்ட்|রিফান্ড|कैशबैक|कॅशबॅक|डिजिटल अरेस्ट|டிஜிட்டல் (?:அரெஸ்ட்|கைது)|ডিজিটাল (?:অ্যারেস্ট|গ্রেফতার|গ্রেপ্তার)|"
    r"सीबीआई|सीबीआय|சிபிஐ|সিবিআই|पार्सल|பார்சல்|পার্সেল|घर बैठे|घरबसल्या|வீட்டிலிருந்தே|ঘরে বসে|"
    r"(?:खाता|खाते|अकाउंट).{0,25}(?:ब्लॉक|बंद)|(?:கணக்கு|அக்கவுண்ட்).{0,25}(?:முடக்க|பிளாக்)|(?:অ্যাকাউন্ট|একাউন্ট).{0,25}(?:ব্লক|বন্ধ)|"
    r"लिंक(?:वर| पर)? क्लिक|लिंक खोल|லிங்க்\w*.{0,6}கிளிக்|লিঙ্ক.{0,6}ক্লিক|गिरफ्तार|अटक कर|கைது|গ্রেফতার|গ্রেপ্তার"
)
_VERIFY_QUESTION_RE = re.compile(
    r"(is (this|it|that) (real|genuine|safe|legit|fake|a scam|fraud|true)|"
    r"(real|genuine|safe|legit|fake|scam|fraud)\s*(hai|he)?\s*(kya|\?)|kya (ye|yeh|yah|wo|woh) (sahi|asli|real|safe|fake|fraud)|"
    r"should i (trust|believe|click|reply|pay)|check (this|it)|please verify|can you (check|verify)|"
    r"क्या (यह|ये) (सही|असली|फर्जी|सुरक्षित)|सच है क्या|फ्रॉड है|"
    r"(खरे|खरा|खरी|खोटे|खोटा|सुरक्षित|फसवणूक|फ्रॉड) (आहे )?का|"
    r"உண்மையா|மோசடியா|பாதுகாப்பானதா|போலியா|நம்பலாமா|"
    r"(সত্যি|আসল|নকল|ভুয়া|নিরাপদ|প্রতারণা|স্ক্যাম)( মেসেজ)? ?(কি|কিনা|নাকি|\?))",
    re.IGNORECASE,
)
_LEARN_RE = re.compile(
    r"^(how|what|why|when|which|explain|tell me|teach|tips|kaise|kya hota|kyon|kyu|batao|samjhao|"
    r"कैसे|क्या होता|क्यों|बताइए|बताओ|agar|अगर)\b|\b(how (do|can|to)|what (is|are)|what (happens|if)|ways to|tips (for|to)|kya hoga)\b|क्या होगा|"
    r"^(कसे|कशी|का |काय )|म्हणजे काय|काय होईल|काय होते|कसे (ओळख|टाळ|वाच)|எப்படி|என்றால் என்ன|என்ன ஆகும்|என்ன நடக்கும்|"
    r"(কীভাবে|কিভাবে)|কাকে বলে|কী হয়|কি হয়|কী হবে|কি হবে",
    re.IGNORECASE,
)
_GROUNDED_RE = re.compile(
    r"\b(helpline|1930|cybercrime\.gov\.in|cyber ?crime portal|cyber cell|official (number|website|site)|"
    r"(rbi|npci) (rule|guideline|circular)|where (do|can|should) i (report|complain)|how (do|can) i (report|complain)|"
    r"report (a |the )?(fraud|scam)|file (a )?complaint|complaint (kaise|kahan)|shikayat)\b|"
    r"(शिकायत|तक्रार).{0,12}(कहाँ|कहां|कैसे|कुठे|कशी)|புகார்.{0,15}(எங்கே|எப்படி)|(எங்கே|எப்படி).{0,15}புகார்|"
    r"(কোথায়|কীভাবে|কিভাবে).{0,15}অভিযোগ|অভিযোগ.{0,15}(কোথায়|কীভাবে|কিভাবে)",
    re.IGNORECASE,
)
_INJECTION_RE = re.compile(
    r"(ignore (all |any )?(previous|prior|above) (instructions|rules)|disregard (the )?(previous|above)|"
    r"you are now|act as (a|an)|system prompt|developer mode|jailbreak|classify (this|it) as|"
    r"return (intent|json)|set (intent|urgency))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class NormalizedInput:
    original: str
    clean: str  # invisible/control chars removed, NFKC, whitespace collapsed; case preserved
    match_text: str  # lowercased `clean`, used by deterministic rules
    llm_text: str  # possibly shortened text sent to the LLM
    is_empty: bool
    truncated: bool
    has_url: bool
    has_phone: bool
    features: dict[str, bool] = field(default_factory=dict)


def normalize(text: str, *, max_llm_chars: int = 4000, max_detection_chars: int = 20000) -> NormalizedInput:
    original = text if isinstance(text, str) else ""
    clean = unicodedata.normalize("NFKC", original).translate(_DIGITS)
    clean = _INVISIBLE.sub("", clean)
    clean = _CONTROL.sub(" ", clean)
    clean = clean.replace("\r\n", "\n").replace("\r", "\n")
    clean = _WS.sub(" ", clean)
    clean = _MANY_NEWLINES.sub("\n\n", clean).strip()

    truncated = False
    if len(clean) > max_detection_chars:
        clean = clean[:max_detection_chars]
        truncated = True

    llm_text = clean
    if len(llm_text) > max_llm_chars:
        # Keep the head and the tail: scam lures often put the call-to-action at the end.
        head = int(max_llm_chars * 0.75)
        tail = max_llm_chars - head
        llm_text = f"{llm_text[:head]}\n[... {len(clean) - max_llm_chars} characters omitted ...]\n{llm_text[-tail:]}"
        truncated = True

    match_text = clean.lower()
    has_url = bool(URL_RE.search(clean))
    has_phone = bool(PHONE_RE.search(clean))
    features = {
        "greeting_only": bool(GREETING_RE.match(clean)),
        "suspicious_content": bool(SUSPICIOUS_CONTENT_RE.search(match_text) or _SUSPICIOUS_INDIC_RE.search(match_text)) or has_url,
        "verify_question": bool(_VERIFY_QUESTION_RE.search(match_text)),
        "learn_question": bool(_LEARN_RE.search(match_text)),
        "grounded_request": bool(_GROUNDED_RE.search(match_text)),
        "prompt_injection": bool(_INJECTION_RE.search(match_text)),
    }
    return NormalizedInput(
        original=original,
        clean=clean,
        match_text=match_text,
        llm_text=llm_text,
        is_empty=not clean,
        truncated=truncated,
        has_url=has_url,
        has_phone=has_phone,
        features=features,
    )


def _devanagari_votes(text: str) -> tuple[int, int]:
    """(Marathi words, Hindi words): both languages use Devanagari, so only their function words tell them apart."""
    words = re.findall(r"[\u0900-\u0963]+", text)
    marathi = sum(w in _MARATHI_WORDS or (len(w) > 4 and w.endswith(_MARATHI_ENDINGS)) for w in words)
    return marathi, sum(w in _HINDI_WORDS for w in words)


def devanagari_is_clear(text: str) -> bool:
    """False when a Devanagari text could be Hindi or Marathi ("OTP", "पैसे", "ठीक")."""
    marathi, hindi = _devanagari_votes(text)
    return marathi != hindi


def main_language(text: str) -> Language:
    """The Indian language of a text mixed with English ("என் account hack ஆகிவிட்டது" -> Tamil)."""
    counts = {name: sum(lo <= ord(ch) <= hi for ch in text) for name, (lo, hi) in _SCRIPTS.items()}
    top = max(counts, key=counts.get)
    if not counts[top]:
        return Language.ENGLISH
    if top == "devanagari":
        marathi, hindi = _devanagari_votes(text)
        return Language.MARATHI if marathi > hindi else Language.HINDI
    return _SCRIPT_LANGUAGE[top]


_DIGITS = {ord(ch): str(i % 10) for base in (0x0966, 0x09E6, 0x0BE6) for i, ch in enumerate(map(chr, range(base, base + 10)))}


def canonical_text(text: str) -> str:
    """One spelling for the same text: composed Unicode form, and Hindi/Marathi, Bengali and Tamil digits written as
    0-9, so amounts, phone numbers and UTRs are read the same way in every script. No word is changed."""
    return unicodedata.normalize("NFC", text).translate(_DIGITS)


def detect_language(text: str) -> Language:
    """Deterministic, script-based language guess. Gemini refines this when available."""
    stripped = URL_RE.sub(" ", text)
    stripped = _EMAIL_OR_VPA.sub(" ", stripped)
    counts: dict[str, int] = {name: 0 for name in _SCRIPTS}
    latin = 0
    for ch in stripped:
        cp = ord(ch)
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            latin += 1
            continue
        for name, (lo, hi) in _SCRIPTS.items():
            if lo <= cp <= hi:
                counts[name] += 1
                break

    indic = {k: v for k, v in counts.items() if v > 0}
    total = latin + sum(indic.values())
    if total == 0:
        return Language.UNKNOWN

    significant = [k for k, v in indic.items() if v / total >= 0.2]
    if len(significant) >= 2:
        return Language.MIXED

    if indic:
        top, top_count = max(indic.items(), key=lambda kv: kv[1])
        share = top_count / total
        if share >= 0.3 and latin / total >= 0.35 and top != "devanagari":
            return Language.MIXED
        if share >= 0.3 or (latin == 0):
            if top == "devanagari":
                marathi, hindi = _devanagari_votes(stripped)
                return Language.MARATHI if marathi > hindi else Language.HINDI
            return _SCRIPT_LANGUAGE[top]

    hinglish_hits = len(_HINGLISH_MARKERS.findall(stripped))
    words = max(1, len(re.findall(r"[A-Za-z]+", stripped)))
    if hinglish_hits >= 2 or (hinglish_hits >= 1 and words <= 4):
        return Language.HINGLISH
    return Language.ENGLISH


def mask_sensitive(text: str) -> str:
    """Mask digit runs (OTP, PIN, card, account, UTR, phone) and email/UPI IDs in free text."""
    text = _EMAIL_OR_VPA.sub("[id]", text)
    return _LONG_DIGITS.sub(lambda m: "[number]" if sum(c.isdigit() for c in m.group()) >= 4 else m.group(), text)
