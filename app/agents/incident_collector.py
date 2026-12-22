"""IN SIMPLE WORDS:
Panic Mode's step-by-step helper. When a user reports money lost or an OTP/PIN shared, it first gives fixed
emergency steps, then asks for the missing incident details ONE question at a time, saves each answer,
and finally shows a complaint draft for the user to confirm or change. No Gemini is used here.
FLOW: start -> emergency steps + pre-fill from first message -> ask next missing question -> parse answer
      -> ... -> complaint draft -> CONFIRM / CHANGE <item> / CANCEL
WHAT'S INSIDE (technical, in easy words):
- FIELD_ORDER: the order of the 9 IncidentFields (amount, method, bank, UTR, date/time, description,
  scammer identifiers, credentials shared, steps taken).
- prefill(message, signals) -> dict[field, FieldValue]: details already present in the first message
  (amount with Rs/lakh/hazaar, bank name, UPI/card, UTR after 'UTR/ref', links/phones/UPI IDs, OTP shared).
- parse_answer(field, text) -> FieldValue | None: reads one answer (None = could not read it -> ask again once).
  Each field only accepts replies of its own shape: a UTR, phone number or "4 pm" is never saved as another field.
- answer_kind(text) -> IncidentField | None: which question a reply clearly answers (UTR, scammer number/ID,
  date/time, amount, bank, method). advance() files a reply given to the wrong question under the right one
  ("Noted that as the date") and asks the current question again; after a second reply that does not fit, the
  field is left blank (fixable with "change <field>" in the draft) instead of saving the user's words there.
- find_correction(collected, pending, text, answer_failed) -> (field, value) | None: a fix to an EARLIER answer
  ("sorry hdfc", "I meant 25000", "not SBI, HDFC", or "hdfc bank" when it does not answer the current question).
  advance() updates that field ("Updated the Bank to HDFC Bank"), keeps the current question pending and does
  not count a failed attempt; during draft review it updates the field and shows the draft again.
- missing_fields(collected) -> list[IncidentField]: what still has to be asked (skips payment questions
  when the user says no money was lost).
- is_cancel / is_confirm / is_skip / is_continue / change_request(text): control words in en / Hinglish / Hindi.
- class IncidentCollector:
  .start(state, message, signals, lang, stateful) -> reply text: emergency steps + intro + first question.
  .advance(state, message, lang) -> reply text: saves the answer to the pending question, asks the next one,
    or builds the complaint draft (services/complaint_generator.py) and asks for review.
  .add_evidence(state, message, identifiers, lang, verdict_line) -> reply text (LangGraph milestone): new evidence
    sent mid-incident is merged into the scammer identifiers, nothing collected is lost, the pending question resumes.
Used by services/agent3_service.py. Never asks for or stores OTPs, PINs or passwords (utils/secret_redaction.py)."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.intelligence.indicators import extract_indicators
from app.schemas.agent3 import ConversationState, FieldValue, IncidentField, WorkflowStatus
from app.schemas.triage import Signal
from app.services import agent3_messages as M
from app.services.complaint_generator import build_complaint, render_complaint
from app.utils.reply_words import END, NO_RE, START, YES_RE
from app.utils.secret_redaction import contains_secret, redact_secrets

_F = re.IGNORECASE | re.UNICODE

FIELD_ORDER: list[IncidentField] = [
    IncidentField.AMOUNT_LOST,
    IncidentField.PAYMENT_METHOD,
    IncidentField.BANK_OR_PROVIDER,
    IncidentField.TRANSACTION_REFERENCE,
    IncidentField.INCIDENT_DATETIME,
    IncidentField.INCIDENT_DESCRIPTION,
    IncidentField.SUSPICIOUS_IDENTIFIERS,
    IncidentField.CREDENTIALS_SHARED,
    IncidentField.RECOVERY_STEPS_TAKEN,
]
# Only meaningful when money actually moved.
_MONEY_FIELDS = {IncidentField.PAYMENT_METHOD, IncidentField.TRANSACTION_REFERENCE}

# ---------------------------------------------------------------- control words

_SKIP_RE = re.compile(
    r"^\W*(skip|pass|next|don'?t know|dont know|do not know|not sure|no idea|unknown|n/?a|"
    r"pata nahi|pata nhi|nahi pata|nhi pata|maloom nahi|malum nahi|yaad nahi|skip karo|"
    r"(?:मुझे )?(?:पता|मालूम|याद) नहीं(?: है)?|नहीं पता|छोड़ें|छोड़ दो|"
    r"(?:मला )?(?:माहीत|माहित|ठाऊक|आठवत) नाही|नाही माहीत|वगळा|सोडा|"
    r"(?:எனக்கு(?:த்)? )?(?:தெரியாது|தெரியவில்லை|தெரியல|ஞாபகம் இல்லை|நினைவில்லை)|தவிர்க்கவும்|"
    r"(?:আমি |আমার )?(?:জানি না|জানিনা|মনে নেই|জানা নেই)|বাদ দিন)\W*$",
    _F,
)
_CANCEL_RE = re.compile(r"^\W*(cancel|stop|quit|exit|band karo|ruko|rehne do|रद्द|रद्द करें|रद्द करो|बंद करो|बंद करें|रहने दो|रुको|"
    r"रद्द करा|थांबा|थांबवा|बंद करा|ரத்து|ரத்து செய்(?:யவும்|யுங்கள்)?|நிறுத்து|நிறுத்தவும்|நிறுத்துங்கள்|வேண்டாம் நிறுத்து|"
    r"বাতিল|বাতিল করুন|বন্ধ করুন|থামুন|থামো)\W*$", _F)
_CONFIRM_RE = re.compile(r"^\W*(confirm|confirmed|confrim|comfirm|confim|confrm|cnfirm|cofirm|confirn|conifrm|yes confirm|ok confirm|correct|sahi hai|theek hai confirm|पुष्टि|पुष्टि करता हूँ|पुष्टि करती हूँ|सही है|कन्फर्म|"
    r"पुष्टी|पुष्टी करतो|पुष्टी करते|बरोबर आहे|हे बरोबर आहे|உறுதி|உறுதி செய்கிறேன்|உறுதிப்படுத்துகிறேன்|சரியாக உள்ளது|எல்லாம் சரி|"
    r"নিশ্চিত|নিশ্চিত করছি|সঠিক|সব ঠিক আছে|কনফার্ম)\W*$", _F)
_CONTINUE_RE = re.compile(r"^\W*(continue|resume|aage badho|jaari rakho|जारी रखें|जारी रखो|आगे बढ़ें|पुढे चला|सुरू ठेवा|"
    r"தொடர்|தொடரவும்|தொடருங்கள்|চালিয়ে যান|এগিয়ে যান)\W*$", _F)
_SHOW_DRAFT_RE = re.compile(r"\b(draft|complaint|shikayat)\b|शिकायत|ड्राफ्ट|ड्राफ़्ट|तक्रार|புகார்|வரைவு|অভিযোগ|ড্রাফট", _F)
_CHANGE_RE = re.compile(rf"^\W*(change|edit|update|correct|fix|badlo|badalna|बदलें|बदलो|बदला|மாற்று|மாற்றவும்|বদলান|বদলাও){END}(.*)$", _F)
# "amount badlo", "राशि बदलें", "रक्कम बदला", "தொகையை மாற்ற வேண்டும்", "টাকার পরিমাণ বদলান": the verb comes last.
_CHANGE_LAST_RE = re.compile(
    rf"^\W*(\S+(?:\s+\S+){{0,3}}?)\s+(?:badlo|badalna hai|badal do|change karo|change karna hai|"
    rf"बदलें|बदलो|बदलना है|बदल दो|बदल दीजिए|बदला|बदलायची आहे|बदलायचा आहे|बदलायचे आहे|"
    rf"மாற்று|மாற்றவும்|மாற்றுங்கள்|மாற்ற வேண்டும்|மாத்தணும்|বদলান|বদলাও|বদলাতে চাই|বদলাতে হবে|পরিবর্তন করুন){END}\W*$", _F)
_CHANGE_TARGETS: list[tuple[re.Pattern[str], IncidentField]] = [
    (re.compile(r"amount|rakam|paise|money|राशि|रकम|रक्कम|पैसे|தொகை|பண|টাকা|পরিমাণ", _F), IncidentField.AMOUNT_LOST),
    (re.compile(r"utr|reference|ref\b|transaction id|txn|यूटीआर|संदर्भ|குறிப்பு|யுடிஆர்|ইউটিআর|রেফারেন্স", _F), IncidentField.TRANSACTION_REFERENCE),
    (re.compile(r"method|mode|upi(?! ?id)|card|tareeka|तरीका|पद्धत|முறை|পদ্ধতি|মাধ্যম", _F), IncidentField.PAYMENT_METHOD),
    (re.compile(r"bank|provider|app\b|बैंक|बँक|வங்கி|ব্যাংক|ব্যাঙ্ক", _F), IncidentField.BANK_OR_PROVIDER),
    (re.compile(r"date|time|when|kab|तारीख|समय|वेळ|தேதி|நேர|তারিখ|সময়", _F), IncidentField.INCIDENT_DATETIME),
    (re.compile(r"description|what happened|story|kya hua|details?|विवरण|वर्णन|விவர|বিবরণ", _F), IncidentField.INCIDENT_DESCRIPTION),
    (re.compile(r"number|phone|upi id|link|website|identifier|scammer|ठग|नंबर|क्रमांक|लिंक|எண்|நம்பர்|லிங்க்|নম্বর|লিঙ্ক", _F), IncidentField.SUSPICIOUS_IDENTIFIERS),
    (re.compile(r"otp|pin|password|credential|ओटीपी|पिन|पासवर्ड|ஓடிபி|பாஸ்வேர்ட்|ওটিপি|পিন|পাসওয়ার্ড", _F), IncidentField.CREDENTIALS_SHARED),
    (re.compile(r"steps?|action|1930|done|kiya|कदम|पावले|कृती|நடவடிக்கை|পদক্ষেপ", _F), IncidentField.RECOVERY_STEPS_TAKEN),
]


def is_skip(text: str) -> bool:
    return bool(_SKIP_RE.match(text.strip()))


def is_cancel(text: str) -> bool:
    return bool(_CANCEL_RE.match(text.strip()))


def is_confirm(text: str) -> bool:
    return bool(_CONFIRM_RE.match(text.strip()))


def is_continue(text: str) -> bool:
    return bool(_CONTINUE_RE.match(text.strip()))


def change_request(text: str) -> IncidentField | None:
    m = _CHANGE_RE.match(text.strip())
    last = None if m else _CHANGE_LAST_RE.match(text.strip())
    if not m and not last:
        return None
    target = (m.group(2) or "") if m else last.group(1)
    for pattern, field in _CHANGE_TARGETS:
        if pattern.search(target):
            return field
    return None


# ---------------------------------------------------------------- value parsers

_NONE_RE = re.compile(
    r"^\W*(none|no|nothing|zero|0|nil|no money|not lost|nahi|nhi|nahin|kuch nahi|koi nahi|nahi gaye|nahi kata|"
    r"कोई नहीं|नहीं|कुछ नहीं|कुछ भी नहीं|शून्य|काही नाही|काहीच नाही|नाही|पैसे गेले नाहीत|अजून काही नाही|"
    r"இல்லை|எதுவும் இல்லை|ஒன்றும் இல்லை|எதுவும் செய்யவில்லை|பணம் போகவில்லை|"
    r"না|কিছু না|কিছুই না|কোনো টাকা যায়নি|টাকা যায়নি|কিছু করিনি|কিছুই করিনি|এখনও কিছু না)\W*$",
    _F,
)
_BIG_NUMBER_WORDS = (
    r"thousand|hazaar|hazar|hajar|हज़ार|हजार|হাজার|ஆயிரம்|ஆயிரத்|lakhs|lakh|lac|लाख|লাখ|লক্ষ|இலட்சம்|இலட்சத்|லட்சம்|லட்சத்|"
    r"crore|करोड़|कोटी|কোটি|கோடி"
)
_MULT = rf"(k|cr|{_BIG_NUMBER_WORDS})(?![A-Za-z])"
_CURRENCY = r"(?:rs\.?|inr|₹|rupees?|rupaye|rupay|रुपये|रुपए|रुपयां|रु\.?|টাকা|রুপি|ரூபாய்|ரூ\.?)"
# "दो लाख", "वीस हजार", "ten thousand": the number is a word we do not read. Asking again is safe, guessing is not.
_SPELLED_NUMBER = re.compile(rf"(?<!\d)(?<!\d\s){START}(?:{_BIG_NUMBER_WORDS})(?![A-Za-z])", _F)
_AMOUNT_WORDS = re.compile(rf"{START}(?:{_BIG_NUMBER_WORDS}|{_CURRENCY})(?![A-Za-z])", _F)
_AMOUNT_CUR_FIRST = re.compile(rf"{_CURRENCY}\s*(\d[\d,]*(?:\.\d+)?)\s*(?:{_MULT})?", _F)
_AMOUNT_NUM_FIRST = re.compile(rf"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*(?:{_MULT}|{_CURRENCY}|/-)", _F)
_AMOUNT_BARE = re.compile(r"(?<![\d.])(\d[\d,]{0,11}(?:\.\d+)?)(?![\d])")
_LOSS_CONTEXT = re.compile(
    r"(lost|lose|gaye|gawa|gavaa|gaya|kat|kate|cut|deduct|debit|nikal|nikle|transfer|paid|pay|bheje|bheja|"
    r"गए|गवा|कट|निकल|भेजे|ट्रांसफर|गेले|गेली|काप|काढ|पाठवले|ट्रान्सफर|போய்|போன|எடுக்க|எடுத்த|இழந்|அனுப்பி|திருட|"
    r"কেটে|চলে|গেছে|তুলে|পাঠিয়ে|হারিয়ে|ট্রান্সফার)",
    _F,
)
_MULTIPLIERS = {"k": 1_000, "thousand": 1_000, "hazaar": 1_000, "hazar": 1_000, "hajar": 1_000, "हज़ार": 1_000,
                "हजार": 1_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "लाख": 100_000,
                "cr": 10_000_000, "crore": 10_000_000, "करोड़": 10_000_000,
                "হাজার": 1_000, "ஆயிரம்": 1_000, "ஆயிரத்": 1_000, "লাখ": 100_000, "লক্ষ": 100_000,
                "லட்சம்": 100_000, "லட்சத்": 100_000, "இலட்சம்": 100_000, "இலட்சத்": 100_000,
                "कोटी": 10_000_000, "কোটি": 10_000_000, "கோடி": 10_000_000}
# "2 lakh 50 thousand", "5 লাখ 20 হাজার": the smaller part that follows the first number.
_AMOUNT_MORE = re.compile(rf"\s*(?:and|aur|और|आणि|ও)?\s*(\d[\d,]*)\s*{_MULT}", _F)


def _indian(n: float) -> str:
    whole = int(round(n))
    s = str(whole)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def _amount_value(number: str, mult: str | None, rest: str = "") -> str | None:
    try:
        value = float(number.replace(",", ""))
    except ValueError:
        return None
    if mult:
        value *= _MULTIPLIERS[mult.lower()]
        more = _AMOUNT_MORE.match(rest)
        if more and _MULTIPLIERS[more.group(2).lower()] < _MULTIPLIERS[mult.lower()]:
            value += float(more.group(1).replace(",", "")) * _MULTIPLIERS[more.group(2).lower()]
    if value <= 0 or value > 1_000_000_000:
        return None
    return f"₹{_indian(value)}"


def _find_amount(text: str, *, answer: bool) -> str | None:
    if _SPELLED_NUMBER.search(text):
        return None
    m = _AMOUNT_CUR_FIRST.search(text)
    if m:
        return _amount_value(m.group(1), m.group(2), text[m.end():])
    m = _AMOUNT_NUM_FIRST.search(text)
    if m and (m.group(2) or re.search(_CURRENCY + r"|/-", m.group(0), _F)):
        return _amount_value(m.group(1), m.group(2), text[m.end():])
    if answer:
        m = _AMOUNT_BARE.search(text)
        if m and len(re.sub(r"\D", "", m.group(1))) <= 10:
            return _amount_value(m.group(1), None)
        return None
    # In the first message: a bare number counts only next to a loss verb, and never a phone-length number.
    for m in _AMOUNT_BARE.finditer(text):
        digits = re.sub(r"\D", "", m.group(1))
        if len(digits) > 8 or len(digits) < 3:
            continue
        window = text[max(0, m.start() - 30): m.end() + 30]
        if _LOSS_CONTEXT.search(window):
            return _amount_value(m.group(1), None)
    return None


_METHODS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bnet ?banking\b|internet banking|नेट ?(?:बैंकिंग|बँकिंग)|நெட் ?பேங்கிங்|নেট ?(?:ব্যাংকিং|ব্যাঙ্কিং)", _F), "Net banking"),
    (re.compile(r"\b(neft|imps|rtgs)\b|bank transfer|account transfer|बैंक ट्रांसफर|बँक ट्रान्सफर|வங்கி(?:ப்)? ?பரிமாற்ற|ব্যাংক ট্রান্সফার", _F), "Bank transfer (NEFT/IMPS/RTGS)"),
    (re.compile(r"\bupi\b|\bqr\b|scan|gpay|google pay|phonepe|phone pe|bhim|यूपीआई|यूपीआय|युपीआय|யூபிஐ|யுபிஐ|ইউপিআই|गूगल पे|फोन ?पे|கூகுள் பே|போன் ?பே|গুগল পে|ফোন ?পে", _F), "UPI"),
    (re.compile(r"credit card|क्रेडिट कार्ड|கிரெடிட் கார்டு|ক্রেডিট কার্ড", _F), "Credit card"),
    (re.compile(r"debit card|atm card|डेबिट कार्ड|டெபிட் கார்டு|ডেবিট কার্ড", _F), "Debit card"),
    (re.compile(r"\bcard\b|कार्ड|கார்டு|কার্ড", _F), "Card"),
    (re.compile(r"wallet|वॉलेट|வாலட்|ওয়ালেট", _F), "Wallet"),
    (re.compile(r"gift ?card", _F), "Gift card"),
    (re.compile(r"crypto|bitcoin|usdt", _F), "Cryptocurrency"),
    (re.compile(r"\bcash\b|नकद|रोख|ரொக்க|নগদ", _F), "Cash"),
]

_BANKS: list[tuple[str, str]] = [
    (r"\bsbi\b|state bank", "State Bank of India (SBI)"),
    (r"\bhdfc\b", "HDFC Bank"),
    (r"\bicici\b", "ICICI Bank"),
    (r"\baxis\b", "Axis Bank"),
    (r"\bkotak\b", "Kotak Mahindra Bank"),
    (r"\bpnb\b|punjab national", "Punjab National Bank"),
    (r"\bbob\b|bank of baroda", "Bank of Baroda"),
    (r"\bcanara\b", "Canara Bank"),
    (r"union bank", "Union Bank of India"),
    (r"bank of india|\bboi\b", "Bank of India"),
    (r"indian bank", "Indian Bank"),
    (r"\bidfc\b", "IDFC FIRST Bank"),
    (r"yes bank", "Yes Bank"),
    (r"indusind", "IndusInd Bank"),
    (r"\bidbi\b", "IDBI Bank"),
    (r"federal bank", "Federal Bank"),
    (r"au small|\bau bank", "AU Small Finance Bank"),
    (r"airtel payments?", "Airtel Payments Bank"),
    (r"india post|\bippb\b", "India Post Payments Bank"),
    (r"phone ?pe", "PhonePe"),
    (r"google ?pay|\bgpay\b", "Google Pay"),
    (r"paytm", "Paytm"),
    (r"\bbhim\b", "BHIM"),
    (r"amazon ?pay", "Amazon Pay"),
    (r"cred\b", "CRED"),
    (r"mobikwik", "MobiKwik"),
    (r"एसबीआई|एसबीआय|स्टेट (?:बैंक|बँक)|எஸ்பிஐ|ஸ்டேட் பேங்க்|எஸ்.பி.ஐ|এসবিআই|স্টেট ব্যাংক|স্টেট ব্যাঙ্ক", "State Bank of India (SBI)"),
    (r"एचडीएफसी|எச்டிஎஃப்சி|ஹெச்டிஎஃப்சி|எச்டிஎப்சி|এইচডিএফসি", "HDFC Bank"),
    (r"आईसीआईसीआई|आयसीआयसीआय|ஐசிஐசிஐ|আইসিআইসিআই", "ICICI Bank"),
    (r"एक्सिस|ॲक्सिस|ஆக்சிஸ்|অ্যাক্সিস", "Axis Bank"),
    (r"फोन ?पे|போன் ?பே|ফোন ?পে", "PhonePe"),
    (r"गूगल ?पे|கூகுள் ?பே|গুগল ?পে", "Google Pay"),
    (r"पेटीएम|பேடிஎம்|পেটিএম", "Paytm"),
]
_BANK_RES = [(re.compile(p, _F), name) for p, name in _BANKS]

_UTR_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{10,22})(?![A-Za-z0-9])")
_UTR_KEYWORD = re.compile(r"(?:utr|यूटीआर|யுடிஆர்|யூடிஆர்|ইউটিআর|rrn|ref(?:erence)?(?:\s*(?:no|number))?|transaction\s*id|txn\s*id)\W{0,5}([A-Za-z0-9]{10,22})", _F)

_PREFILL_DATE = re.compile(
    r"(\b\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?\b(?:\s*(?:at|ko)?\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?|"
    r"\b(?:today|yesterday|last night|this morning)\b(?:\s+(?:at|around)\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?|"
    + rf"{START}(?:आज|कल|परसों|काल|परवा|இன்று|நேற்று|আজ|আজকে|গতকাল|গত রাতে){END}"
    r"(?:\s+(?:सुबह|दोपहर|शाम|रात|सकाळी|दुपारी|संध्याकाळी|रात्री|காலை|மதியம்|மாலை|இரவு|সকালে|দুপুরে|বিকেলে|সন্ধ্যায়|রাতে))?"
    r"(?:\s+\d{1,2}(?::\d{2})?\s*(?:बजे|वाजता|மணிக்கு|টায়))?)",
    _F,
)

_CRED_KINDS = [
    (re.compile(r"\botp\b|ओटीपी|ஓடிபி|ওটিপি", _F), "OTP"),
    (re.compile(r"upi ?pin|m-?pin|यूपीआई पिन|यूपीआय पिन|யூபிஐ பின்|யுபிஐ பின்|ইউপিআই পিন", _F), "UPI PIN"),
    (re.compile(r"\bpin\b|पिन|பின் ?(?:நம்பர்|எண்)|পিন", _F), "PIN"),
    (re.compile(r"password|पासवर्ड|பாஸ்வேர்ட்|கடவுச்சொல்|পাসওয়ার্ড", _F), "password"),
    (re.compile(r"card|cvv|कार्ड|கார்டு|কার্ড", _F), "card details"),
]
_SIGNAL_CRED = {
    Signal.OTP_DISCLOSED: "OTP",
    Signal.UPI_PIN_DISCLOSED: "UPI PIN",
    Signal.CARD_COMPROMISED: "card details",
    Signal.BANKING_CREDENTIALS_DISCLOSED: "banking login details",
    Signal.CREDENTIALS_DISCLOSED: "password / login details",
    Signal.REMOTE_ACCESS_INSTALLED: "remote-access app installed (screen could be seen)",
}


def mentions_money_or_bank(text: str) -> bool:
    """Used for voice notes: these words must be checked by the user before they are used."""
    return bool(_AMOUNT_WORDS.search(text)) or any(p.search(text) for p, _ in _BANK_RES)


def _identifiers(text: str, *, kinds: set[str] | None = None) -> list[str]:
    found = [i for i in extract_indicators(text) if not i.is_official and (kinds is None or i.kind.value in kinds)]
    urls = [i.value.lower() for i in found if i.kind.value == "url"]
    values: list[str] = []
    for ind in found:
        if ind.kind.value == "domain" and any(ind.value.lower() in u for u in urls):
            continue  # already part of a listed link
        if ind.value not in values:
            values.append(ind.value)
    return values[:8]


def _clip(text: str, limit: int = 600) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------- answer validation
# A reply meant for one question must never be saved under another (e.g. a UTR saved as the date).

_DATE_SHAPE = re.compile(
    r"\b\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?\b"                       # 18/12, 18-12-2026
    r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|baje|bje)(?![a-z])"  # 4 pm, 4:30pm, 4 baje
    r"|\b\d{1,2}:\d{2}\b"                                              # 16:30
    r"|\b\d{1,2}\s*(?:st|nd|rd|th)?\s*(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}\b"
    r"|\b\d+\s*(?:min|mins|minutes?|hours?|hrs?|days?|weeks?|months?|din|ghante?|mahine?)\b",
    _F,
)
_DATE_WORDS = re.compile(
    r"\b(?:today|yesterday|tonight|morning|afternoon|evening|night|ago|last\s+(?:night|week|month)|this\s+(?:morning|week)|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|march|april|june|july|august|"
    r"september|october|november|december|aaj|kal|parso|subah|dopahar|shaam|sham|raat|pichle)\b"
    # "कल", "काल", "কাল" need an edge on both sides ("निकल" is not a date); the others may carry an ending ("रात्री").
    + rf"|{START}(?:कल|काल|কাল){END}|{START}(?:आज|परसों|परवा|सुबह|सकाळ|दोपहर|दुपार|शाम|संध्याकाळ|रात|पिछले|मागच्या|गेल्या|"
    r"जनवरी|फरवरी|मार्च|अप्रैल|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर|जानेवारी|फेब्रुवारी|एप्रिल|जुलै|ऑगस्ट|सप्टेंबर|ऑक्टोबर|नोव्हेंबर|डिसेंबर|"
    r"இன்று|நேற்று|முந்தாநாள்|காலை|மதிய|மாலை|இரவு|கடந்த|ஜனவரி|பிப்ரவரி|மார்ச்|ஏப்ரல்|ஜூன்|ஜூலை|ஆகஸ்ட்|செப்டம்பர்|அக்டோபர்|நவம்பர்|டிசம்பர்|"
    r"আজ|গতকাল|পরশু|সকাল|দুপুর|বিকেল|সন্ধ্যা|রাত|গত|জানুয়ারি|ফেব্রুয়ারি|মার্চ|এপ্রিল|জুন|জুলাই|আগস্ট|সেপ্টেম্বর|অক্টোবর|নভেম্বর|ডিসেম্বর)"
    r"|बजे|वाजता|वाजले|\d\s*மணி|\dটা|\d\s*টায়|\d\s*(?:दिन|घंटे|महीने|दिवसां|तासां|நாட்க|মাস|দিন|ঘণ্টা) ?\S* ?(?:पहले|पूर्वी|முன்|আগে)",
    _F,
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_SHORT_WORDS = 4  # a bank / method name given as the whole answer is short


def _looks_like_date(text: str) -> bool:
    return bool(_DATE_SHAPE.search(text) or _DATE_WORDS.search(text))


def answer_kind(raw: str) -> IncidentField | None:
    """Which question does this reply clearly answer, if any? Used to refuse a reply under the wrong question
    and to file it under the right one. Order matters: UTR keyword > scammer number / UPI ID / link > bare UTR
    > date / time > amount with currency > a short bank or payment-method name."""
    text = redact_secrets(raw.strip())
    if not text:
        return None
    m = _UTR_KEYWORD.search(text)
    if m and sum(c.isdigit() for c in m.group(1)) >= 8:
        return IncidentField.TRANSACTION_REFERENCE
    if _identifiers(raw, kinds={"url", "domain", "upi_id", "phone"}):
        return IncidentField.SUSPICIOUS_IDENTIFIERS
    bare = re.fullmatch(r"\W*([A-Za-z0-9]{10,22})\W*", text)
    if bare and sum(c.isdigit() for c in bare.group(1)) >= 8:
        return IncidentField.TRANSACTION_REFERENCE
    if _looks_like_date(text):
        return IncidentField.INCIDENT_DATETIME
    if _AMOUNT_CUR_FIRST.search(text) or _AMOUNT_NUM_FIRST.search(text):
        return IncidentField.AMOUNT_LOST
    if len(text.split()) <= _SHORT_WORDS:
        if any(p.search(text) for p, _ in _BANK_RES):
            return IncidentField.BANK_OR_PROVIDER
        if any(p.search(text) for p, _ in _METHODS):
            return IncidentField.PAYMENT_METHOD
    return None


# Replies that clearly belong to these questions are refused as free text for another question.
_STRONG_KINDS = {
    IncidentField.TRANSACTION_REFERENCE,
    IncidentField.SUSPICIOUS_IDENTIFIERS,
    IncidentField.INCIDENT_DATETIME,
    IncidentField.AMOUNT_LOST,
}


# ---------------------------------------------------------------- corrections to earlier answers
# "sorry hdfc", "I meant HDFC", "actually it was 5 pm", "oops utr 412345678901", "galti se, 25000"
_CORRECTION_CUE = re.compile(
    r"^\W*(?:sorry|sry|oops|my (?:mistake|bad)|i meant|i mean|meant|actually|correction|no wait|wait|galti se|"
    r"galti ho gayi|maaf karna|माफ़ करें|माफ करें|माफ कीजिए|गलती से|माफ करा|चूक झाली|மன்னிக்கவும்|தவறு|தவறாக சொன்னேன்|"
    rf"দুঃখিত|ভুল হয়েছে|ভুল বলেছি){END}[\s,.:;!-]*"
    r"(?:(?:i\s+)?meant\s+|it\s+(?:is|was)\s+|it'?s\s+|its\s+|the\s+)?(?P<rest>.*)$",
    _F,
)
# "not SBI, HDFC" / "not sbi it was hdfc"  and  "HDFC not SBI"
_CORRECTION_NOT_FIRST = re.compile(
    r"^\W*(?:no\W+)?not\s+(?P<old>[^,;]+?)\s*(?:[,;.-]+\s*|\s+(?=it\b|but\b))(?:it'?s\s+|it\s+was\s+|but\s+)?(?P<rest>.+)$", _F
)
_CORRECTION_NOT_LAST = re.compile(r"^\W*(?P<rest>.+?)\s*,?\s+not\s+(?P<old>[^,;]+?)\W*$", _F)
# "SBI nahi, HDFC", "SBI नहीं, HDFC", "SBI नाही, HDFC", "SBI இல்லை, HDFC", "SBI না, HDFC"
_CORRECTION_INDIC = re.compile(r"^\W*(?P<old>[^,;]+?)\s+(?:nahi|nahin|नहीं|नाही|இல்லை|அல்ல|না|নয়)\s*[,;]\s*(?P<rest>.+)$", _F)
# "change amount to 18000" while another question is open
_CORRECTION_CHANGE = re.compile(r"^\W*(?:change|update|correct)\s+(?:the\s+|my\s+)?\S+(?:\s+\S+)?\s+to\s+(?P<rest>.+)$", _F)
_CORRECTION_MAX_WORDS = 8  # a correction is short; longer messages are ordinary answers or new story text
_BARE_NUMBER = re.compile(r"^\W*(\d[\d,]{0,10})\W*$")
# Fields that can be corrected after they were answered (the others are free text or yes/no).
_CORRECTABLE = {
    IncidentField.AMOUNT_LOST, IncidentField.INCIDENT_DATETIME, IncidentField.PAYMENT_METHOD,
    IncidentField.BANK_OR_PROVIDER, IncidentField.TRANSACTION_REFERENCE, IncidentField.SUSPICIOUS_IDENTIFIERS,
}


def _correction_text(raw: str) -> str | None:
    """The corrected value of a message that SAYS it is a correction (cue word or 'not X, Y'), else None."""
    text = raw.strip()
    if len(text.split()) > _CORRECTION_MAX_WORDS:
        return None
    for pattern in (_CORRECTION_CHANGE, _CORRECTION_CUE, _CORRECTION_INDIC, _CORRECTION_NOT_FIRST, _CORRECTION_NOT_LAST):
        m = pattern.match(text)
        if m and m.group("rest").strip(" ,.;:!-"):
            return m.group("rest").strip(" ,.;:!-")
    return None


def find_correction(
    collected: dict[str, FieldValue], pending: IncidentField | None, raw: str, *, answer_failed: bool
) -> tuple[IncidentField, FieldValue] | None:
    """Is this message a correction of an EARLIER answer? Returns (field, new value) or None.

    - With a cue ("sorry hdfc", "I meant 25000", "not SBI, HDFC"): the rest of the message must clearly be one
      field's answer (answer_kind; a bare number with a cue = the amount).
    - Without a cue: only when the reply did NOT answer the pending question (answer_failed) and clearly belongs to
      another field ("hdfc bank" under the UTR question).
    In both cases the field must already have an answer (provided or skipped) and the new value must differ from
    it; empty fields are filled by the normal "answer to another question" path, and a repeat of the saved value
    is not a correction (it still counts as a reply that does not fit the current question)."""
    rest = _correction_text(raw)
    if rest is not None:
        kind = answer_kind(rest)
        if kind is None and _BARE_NUMBER.match(rest) and len(re.sub(r"\D", "", rest)) <= 9:
            kind = IncidentField.AMOUNT_LOST
        source = rest
    elif answer_failed:
        if len(raw.split()) > _CORRECTION_MAX_WORDS:
            return None  # a whole sentence ("Someone took 15000 rupees ... link") is a story, not a corrected value
        kind, source = answer_kind(raw), raw
    else:
        return None
    if kind is None or kind == pending or kind not in _CORRECTABLE:
        return None
    old = collected.get(kind.value)
    if old is None or old.status not in ("provided", "skipped"):
        return None
    value = parse_answer(kind, source)
    if value is None or value.status != "provided" or not value.value:
        return None
    if old.status == "provided" and (old.value or "").strip().lower() == value.value.strip().lower():
        return None
    if kind == IncidentField.SUSPICIOUS_IDENTIFIERS and rest is None and old.status == "provided" and old.value:
        # no cue word: another number / ID is added, not a replacement of the ones already given
        merged = list(dict.fromkeys([*old.value.split("; "), *value.value.split("; ")]))
        value = FieldValue(value="; ".join(merged))
    return kind, value


def parse_answer(field: IncidentField, raw: str) -> FieldValue | None:
    """Read one answer. Returns None when the answer cannot be understood (the question is asked again)."""
    text = redact_secrets(raw.strip())
    if not text:
        return None
    if is_skip(text):
        return FieldValue(value=None, status="skipped")

    if field == IncidentField.AMOUNT_LOST:
        if _NONE_RE.match(text):
            return FieldValue(value="none")
        kind = answer_kind(raw)
        if kind in (IncidentField.TRANSACTION_REFERENCE, IncidentField.SUSPICIOUS_IDENTIFIERS):
            return None  # a UTR or phone number is not an amount
        if kind == IncidentField.INCIDENT_DATETIME and not (_AMOUNT_CUR_FIRST.search(text) or _AMOUNT_NUM_FIRST.search(text)):
            return None  # "4 pm" is a time, not Rs 4
        amount = _find_amount(text, answer=True)
        return FieldValue(value=amount) if amount else None
    if field == IncidentField.PAYMENT_METHOD:
        for pattern, name in _METHODS:
            if pattern.search(text):
                return FieldValue(value=name)
        if answer_kind(raw) is not None:
            return None  # a bank name, date, UTR, amount or number is not a payment method
        return FieldValue(value=_clip(text, 120)) if len(text) >= 3 and re.search(r"[^\W\d_]", text) else None
    if field == IncidentField.BANK_OR_PROVIDER:
        found = [name for pattern, name in _BANK_RES if pattern.search(text)]
        if found:
            return FieldValue(value=", ".join(dict.fromkeys(found)))
        if answer_kind(raw) in _STRONG_KINDS:
            return None
        return FieldValue(value=_clip(text, 120)) if len(text) >= 2 and re.search(r"[^\W\d_]", text) else None
    if field == IncidentField.TRANSACTION_REFERENCE:
        m = _UTR_KEYWORD.search(text)
        token = m.group(1) if m else None
        if token is None and answer_kind(raw) == IncidentField.SUSPICIOUS_IDENTIFIERS:
            return None  # a phone number / UPI ID is the scammer's identifier, not a UTR
        if token is None:
            for cand in _UTR_TOKEN.findall(text):
                if sum(c.isdigit() for c in cand) >= 8:
                    token = cand
                    break
        return FieldValue(value=token.upper()) if token else None
    if field == IncidentField.INCIDENT_DATETIME:
        if answer_kind(raw) in (IncidentField.TRANSACTION_REFERENCE, IncidentField.SUSPICIOUS_IDENTIFIERS):
            return None  # digits alone do not make a date
        return FieldValue(value=_clip(text, 120)) if _looks_like_date(text) or _YEAR.search(text) else None
    if field == IncidentField.INCIDENT_DESCRIPTION:
        if len(text) < 40 and answer_kind(raw) in _STRONG_KINDS:
            return None
        return FieldValue(value=_clip(text)) if len(text) >= 15 else None
    if field == IncidentField.SUSPICIOUS_IDENTIFIERS:
        found = _identifiers(raw)  # raw: indicators are evidence, and secrets never look like links/phones/UPI IDs
        if found:
            return FieldValue(value="; ".join(found))
        if _NONE_RE.match(text):
            return FieldValue(value=None, status="skipped")
        if answer_kind(raw) is not None or YES_RE.match(text):
            return None  # a date, UTR, amount or bank name is not the scammer's number / ID
        return FieldValue(value=_clip(text, 200)) if len(text) >= 3 and re.search(r"[^\W\d_]", text) else None
    if field == IncidentField.CREDENTIALS_SHARED:
        if YES_RE.match(text):
            kinds = [name for pattern, name in _CRED_KINDS if pattern.search(text)]
            return FieldValue(value="Yes" + (f" ({', '.join(dict.fromkeys(kinds))})" if kinds else ""))
        if NO_RE.match(text):
            return FieldValue(value="No")
        return None
    if field == IncidentField.RECOVERY_STEPS_TAKEN:
        if _NONE_RE.match(text):
            return FieldValue(value="None yet")
        if len(text) < 40 and answer_kind(raw) in _STRONG_KINDS:
            return None
        return FieldValue(value=_clip(text, 300)) if len(text) >= 2 else None
    return None


def _strict_answer(field: IncidentField, raw: str) -> FieldValue | None:
    """Like parse_answer, but only for answers that are unmistakable inside a longer message (used when the message
    is mainly new evidence): an amount with currency, a UTR, a known bank / payment method, a date/time phrase."""
    text = redact_secrets(raw)
    if field == IncidentField.AMOUNT_LOST:
        amount = _find_amount(text, answer=False)
        return FieldValue(value=amount) if amount else None
    if field == IncidentField.TRANSACTION_REFERENCE:
        m = _UTR_KEYWORD.search(text)
        return FieldValue(value=m.group(1).upper()) if m and sum(c.isdigit() for c in m.group(1)) >= 8 else None
    if field == IncidentField.BANK_OR_PROVIDER:
        found = [name for pattern, name in _BANK_RES if pattern.search(text)]
        return FieldValue(value=", ".join(dict.fromkeys(found))) if found else None
    if field == IncidentField.PAYMENT_METHOD:
        for pattern, name in _METHODS:
            if pattern.search(text):
                return FieldValue(value=name)
        return None
    if field == IncidentField.INCIDENT_DATETIME:
        d = _PREFILL_DATE.search(text)
        return FieldValue(value=d.group(0).strip()) if d else None
    return None


def prefill(message: str, signals: set[Signal]) -> dict[str, FieldValue]:
    """Details the user already gave in the message that started Panic Mode. Nothing is inferred beyond the text."""
    text = redact_secrets(message)
    out: dict[str, FieldValue] = {}
    amount = _find_amount(text, answer=False)
    if amount:
        out[IncidentField.AMOUNT_LOST.value] = FieldValue(value=amount, source="initial_message")
    for pattern, name in _METHODS:
        if pattern.search(text):
            out[IncidentField.PAYMENT_METHOD.value] = FieldValue(value=name, source="initial_message")
            break
    banks = [name for pattern, name in _BANK_RES if pattern.search(text)]
    if banks:
        out[IncidentField.BANK_OR_PROVIDER.value] = FieldValue(value=", ".join(dict.fromkeys(banks)), source="initial_message")
    m = _UTR_KEYWORD.search(text)
    if m and sum(c.isdigit() for c in m.group(1)) >= 8:
        out[IncidentField.TRANSACTION_REFERENCE.value] = FieldValue(value=m.group(1).upper(), source="initial_message")
    d = _PREFILL_DATE.search(text)
    if d:
        out[IncidentField.INCIDENT_DATETIME.value] = FieldValue(value=d.group(0).strip(), source="initial_message")
    if len(text.strip()) >= 60:
        out[IncidentField.INCIDENT_DESCRIPTION.value] = FieldValue(value=_clip(text), source="initial_message")
    # Links and UPI IDs only: a phone number in the first message may be the user's own ("call me on ...").
    ids = _identifiers(message, kinds={"url", "domain", "upi_id", "app"})
    if ids:
        out[IncidentField.SUSPICIOUS_IDENTIFIERS.value] = FieldValue(value="; ".join(ids), source="initial_message")
    creds = [label for sig, label in _SIGNAL_CRED.items() if sig in signals]
    if creds:
        out[IncidentField.CREDENTIALS_SHARED.value] = FieldValue(value=f"Yes ({', '.join(creds)})", source="agent1_signal")
    return out


def missing_fields(collected: dict[str, FieldValue]) -> list[IncidentField]:
    amount = collected.get(IncidentField.AMOUNT_LOST.value)
    no_money = amount is not None and amount.status == "provided" and (amount.value or "").lower() == "none"
    out = []
    for field in FIELD_ORDER:
        if no_money and field in _MONEY_FIELDS:
            continue
        if field.value not in collected:
            out.append(field)
    return out


# The word a user types after "change" to fix a field in the draft (matches _CHANGE_TARGETS).
_CHANGE_WORD: dict[IncidentField, str] = {
    IncidentField.AMOUNT_LOST: "amount",
    IncidentField.PAYMENT_METHOD: "method",
    IncidentField.BANK_OR_PROVIDER: "bank",
    IncidentField.TRANSACTION_REFERENCE: "utr",
    IncidentField.INCIDENT_DATETIME: "date",
    IncidentField.INCIDENT_DESCRIPTION: "description",
    IncidentField.SUSPICIOUS_IDENTIFIERS: "number",
    IncidentField.CREDENTIALS_SHARED: "otp",
    IncidentField.RECOVERY_STEPS_TAKEN: "steps",
}


def _label(field: IncidentField, lang: str) -> str:
    return M.FIELD_LABELS[field].get(lang) or M.FIELD_LABELS[field]["en"]


class IncidentCollector:
    """Deterministic incident workflow. Mutates the ConversationState it is given; the caller persists it."""

    def start(self, state: ConversationState, message: str, signals: set[Signal], lang: str, *, stateful: bool) -> str:
        steps = M.emergency_steps(signals, lang)
        if not stateful:
            # No user id: we cannot remember answers, so give the checklist instead of asking questions.
            return f"{steps}\n\n{M.text('stateless_note', lang)}"
        if state.workflow == "incident_collection" and state.workflow_status in (WorkflowStatus.CONFIRMED, WorkflowStatus.CANCELLED):
            state.closed_workflows = (state.closed_workflows + [self._archive(state)])[-5:]
        state.workflow = "incident_collection"
        state.workflow_status = WorkflowStatus.COLLECTING
        state.collected = prefill(message, signals)
        state.complaint_draft = None
        state.question_attempts = 0
        self._apply_no_money(state)
        return f"{steps}\n\n{M.text('collect_intro', lang)}\n\n{self._next(state, lang)}"

    def advance(self, state: ConversationState, message: str, lang: str) -> str:
        """Continue an active workflow with the user's latest message."""
        prefix = M.text("secret_warning", lang) + "\n\n" if contains_secret(message) else ""
        if state.workflow_status == WorkflowStatus.AWAITING_REVIEW:
            return prefix + self._review(state, message, lang)

        if state.pending_question is None:
            return prefix + self._next(state, lang)
        field = state.pending_question
        fix = find_correction(state.collected, field, message, answer_failed=False)  # "sorry hdfc", "not SBI, HDFC"
        answer = None if fix else parse_answer(field, message)
        if fix is None and answer is None:
            fix = find_correction(state.collected, field, message, answer_failed=True)  # "hdfc bank" under the UTR question
        if fix is not None:
            # Correct the earlier answer; the current question stays pending and no failed attempt is counted.
            note = self._apply_correction(state, *fix, lang)
            if field.value in state.collected:  # e.g. the amount became "none", so this question no longer applies
                return prefix + note + "\n\n" + self._next(state, lang)
            return prefix + note + "\n\n" + M.QUESTIONS[field][lang]
        if answer is None:
            # The reply answers ANOTHER question that is still open (e.g. the date when we asked for the UTR):
            # save it there, then ask the current question again. Nothing is saved under the wrong question.
            other = answer_kind(message)
            if other is not None and other != field and other.value not in state.collected:
                value = parse_answer(other, message)
                if value is not None and value.status == "provided":
                    state.collected[other.value] = value
                    self._apply_no_money(state)
                    noted = M.text("noted_as", lang, label=_label(other, lang)) + " "
                    if field.value in state.collected:  # e.g. "no money lost" made this question unnecessary
                        return prefix + noted + self._next(state, lang)
                    return prefix + noted + M.QUESTIONS[field][lang]
            if state.question_attempts < 1:
                state.question_attempts += 1
                hint = " " + M.text("amount_hint", lang) if field == IncidentField.AMOUNT_LOST else ""
                return prefix + f"{M.text('reask', lang)} {M.QUESTIONS[field][lang]}{hint}"
            # Second reply that does not fit: leave this detail blank (fixable in the draft) instead of
            # saving words that may belong to a different question.
            state.collected[field.value] = FieldValue(value=None, status="skipped")
            state.question_attempts = 0
            self._apply_no_money(state)
            note = M.text("left_blank", lang, label=_label(field, lang), word=_CHANGE_WORD[field])
            return prefix + note + "\n\n" + self._next(state, lang)
        state.collected[field.value] = answer
        state.question_attempts = 0
        self._apply_no_money(state)
        ack = M.text("noted", lang) + " " if answer.status == "provided" else ""
        return prefix + ack + self._next(state, lang)

    def add_evidence(
        self, state: ConversationState, message: str, identifiers: list[str], lang: str, *, verdict_line: str = ""
    ) -> str:
        """New link / number / UPI ID sent while Panic Mode is running (LangGraph milestone).

        Adds the identifiers to SUSPICIOUS_IDENTIFIERS (merged, never replacing earlier ones), records an answer
        to the pending question only when the message clearly contains one, keeps every collected detail, and
        then re-asks the pending question (or shows the updated draft)."""
        prefix = M.text("secret_warning", lang) + "\n\n" if contains_secret(message) else ""
        key = IncidentField.SUSPICIOUS_IDENTIFIERS.value
        current = state.collected.get(key)
        known = [p.strip() for p in ((current.value or "") if current else "").split(";") if p.strip()]
        merged = known + [i for i in identifiers if i.lower() not in {k.lower() for k in known}]
        state.collected[key] = FieldValue(value="; ".join(merged[:12]), source="user_answer")
        pending = state.pending_question
        if pending is not None and pending != IncidentField.SUSPICIOUS_IDENTIFIERS:
            answer = _strict_answer(pending, message)
            if answer is not None:
                state.collected[pending.value] = answer
                state.question_attempts = 0
        self._apply_no_money(state)
        lines = [prefix + M.text("evidence_noted", lang, items=", ".join(identifiers[:5]))]
        if verdict_line:
            lines.append(verdict_line)
        if state.workflow_status == WorkflowStatus.AWAITING_REVIEW:
            lines.append(self._show_draft(state, lang))  # the draft now includes the new evidence
        else:
            lines.append(M.text("evidence_resume", lang) + " " + self._next(state, lang))
        return "\n\n".join(lines)

    def resume_prompt(self, state: ConversationState, lang: str) -> str:
        """Re-ask where we stopped (after a handoff note or an off-topic message)."""
        if state.workflow_status == WorkflowStatus.AWAITING_REVIEW:
            return self._show_draft(state, lang)
        return self._next(state, lang)

    # -------------------------------------------------------------- internals

    @staticmethod
    def _apply_no_money(state: ConversationState) -> None:
        amount = state.collected.get(IncidentField.AMOUNT_LOST.value)
        if amount is not None and amount.status == "provided" and (amount.value or "").lower() == "none":
            for field in _MONEY_FIELDS:
                if field.value not in state.collected or state.collected[field.value].status == "not_applicable":
                    state.collected[field.value] = FieldValue(value=None, status="not_applicable")

    def _next(self, state: ConversationState, lang: str) -> str:
        missing = missing_fields(state.collected)
        state.missing = missing
        if missing:
            state.pending_question = missing[0]
            state.workflow_status = WorkflowStatus.COLLECTING
            return M.QUESTIONS[missing[0]][lang]
        state.pending_question = None
        state.workflow_status = WorkflowStatus.AWAITING_REVIEW
        return self._show_draft(state, lang)

    def _show_draft(self, state: ConversationState, lang: str) -> str:
        draft = build_complaint(state.collected, state.last_investigation, datetime.now(timezone.utc))
        state.complaint_draft = draft.model_dump()
        return f"{render_complaint(draft, lang)}\n\n{M.text('review_prompt', lang)}"

    def _review(self, state: ConversationState, message: str, lang: str) -> str:
        if is_confirm(message):
            draft = dict(state.complaint_draft or build_complaint(state.collected, state.last_investigation).model_dump())
            draft["status"] = "confirmed"
            state.complaint_draft = draft
            state.workflow_status = WorkflowStatus.CONFIRMED
            state.pending_question = None
            return M.text("confirmed", lang)
        field = change_request(message)
        if field is not None:
            state.collected.pop(field.value, None)
            if field == IncidentField.AMOUNT_LOST:
                for f in _MONEY_FIELDS:  # re-evaluate whether payment questions apply
                    if state.collected.get(f.value) and state.collected[f.value].status == "not_applicable":
                        state.collected.pop(f.value)
            state.pending_question = field
            state.workflow_status = WorkflowStatus.COLLECTING
            state.question_attempts = 0
            return M.QUESTIONS[field][lang]
        fix = find_correction(state.collected, None, message, answer_failed=True)
        if fix is not None:  # "sorry, the bank was HDFC" while reviewing: update and show the new draft
            note = self._apply_correction(state, *fix, lang)
            return note + "\n\n" + self._next(state, lang)
        return self._show_draft(state, lang)

    def _apply_correction(self, state: ConversationState, field: IncidentField, value: FieldValue, lang: str) -> str:
        state.collected[field.value] = value
        if field == IncidentField.AMOUNT_LOST and (value.value or "").lower() != "none":
            for f in _MONEY_FIELDS:  # money was lost after all: the payment questions apply again
                if state.collected.get(f.value) and state.collected[f.value].status == "not_applicable":
                    state.collected.pop(f.value)
        self._apply_no_money(state)
        state.missing = missing_fields(state.collected)
        return M.text("corrected", lang, label=_label(field, lang), value=value.value)

    @staticmethod
    def _archive(state: ConversationState) -> dict:
        return {
            "status": state.workflow_status.value,
            "collected": {k: v.model_dump() for k, v in state.collected.items()},
            "complaint_draft": state.complaint_draft,
            "archived_at": datetime.now(timezone.utc).isoformat(),
        }
