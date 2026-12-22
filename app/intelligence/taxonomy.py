"""IN SIMPLE WORDS:
The scam word lists and pattern rules: which words mean 'this is about fraud' (English and Indian
languages), which phrases show a scam trick (asks for OTP, threatens arrest, ...), and how to guess the
scam category from them.
FLOW: text -> match scam words and trick patterns -> relevant? + tricks + likely category
WHAT'S INSIDE (technical, in easy words):
- detect_tactics(text) -> list[TacticHit]: finds scam tactics (urgency, OTP request, threat, fake authority ...),
  skipping protective advice like 'never share your OTP'.
- detect_channels(text) -> list[Channel]: sms, whatsapp, call, email ...
- infer_categories(text, tactics) -> list[ScamCategory]: likely scam types from keywords.
- relevance_check(text, require_india, lenient) -> RelevanceDecision(relevant, reason, matched):
  first filter that decides if an article is about fraud (English + Indian-language terms).
- is_fraud_relevant(text) -> bool: old wrapper around relevance_check.
- normalize_category(value) -> ScamCategory: maps synonyms to one category.
- FILTER_VERSION = 2: bumping it makes old rejected records get re-checked.

Deterministic scam vocabulary: tactic, channel and category rules shared by the intelligence pipeline
(fallback extraction) and Agent 2 (Investigator). Patterns cover English, Hinglish and Hindi, with
seed terms for Marathi, Bengali and Tamil. Gemini extends coverage; these rules are the floor that
still works when Gemini is unavailable.

All matching is done on NFKC-normalized, lower-cased text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.intelligence import Channel, ScamCategory, Tactic

_F = re.IGNORECASE


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, _F)


# Words that turn "share your OTP" into the protective "never share your OTP".
_PROTECTIVE_NEGATION = _rx(
    r"(\bdo not\b|\bdon'?t\b|\bnever\b|\bnot to\b|\bmat\b|\bna\b|\bnahi\b|\bkabhi\b|\bkisi ko\b|मत|न करें|कभी|किसी को|नका|कधीही|कधीच|करू नये|করবেন না|দেবেন না|বলবেন না|কখনও|কখনো|வேண்டாம்|ஒருபோதும்|கூடாது|பகிராதீர்கள்)"
)

_CREDENTIAL_TERMS = r"(otp|one[- ]time password|upi pin|m-?pin|\bpin\b|password|passcode|cvv|card number|card details|net ?banking|login details|verification code|ओटीपी|पिन|पासवर्ड|ओ\.टी\.पी|ஓடிபி|யூபிஐ பின்|யுபிஐ பின்|கடவுச்சொல்|பாஸ்வேர்ட்|ওটিপি|পিন|পাসওয়ার্ড)"
_ASK_VERBS = (
    r"(share|send|tell|give|enter|provide|confirm|forward|read out|type|batao|bataiye|bata do|bhejo|bhejiye|"
    r"bhej do|de do|dijiye|daalo|dalo|daal do|likho|बताएं|बताइए|बताओ|भेजें|भेजो|दें|दीजिए|डालें|सांगा|पाठवा|शेअर करा|द्या|टाका|পাঠান|বলুন|জানান|শেয়ার করুন|দিন|"
    r"அனுப்பவும்|சொல்லவும்|அனுப்புங்கள்|சொல்லுங்கள்|பகிரவும்|பகிருங்கள்|கொடுங்கள்|உள்ளிடவும்|உள்ளிடுங்கள்)"
)

TACTIC_PATTERNS: dict[Tactic, list[re.Pattern[str]]] = {
    Tactic.URGENCY: [
        _rx(
            r"\b(urgent(ly)?|immediately|right now|act now|asap|today itself|tonight|last (chance|warning|reminder|date)|"
            r"within \d+ ?(hours?|hrs?|minutes?|mins?)|expir(e|es|ed|ing) (today|soon|tonight)|turant|jaldi|abhi ke abhi|aaj raat|aaj hi)\b"
        ),
        _rx(r"(तुरंत|तुरन्त|जल्दी|आज रात|आज ही|अभी|ताबडतोब|लगेच|आज रात्री|অবিলম্বে|এখনই|আজ রাতে|உடனடியாக|இன்று இரவு)"),
    ],
    Tactic.THREAT_LEGAL: [
        _rx(
            r"\b(arrest(ed)?|warrant|fir\b|police (case|complaint)|legal action|court (notice|case|summons)|cbi|"
            r"enforcement directorate|narcotics|money laundering|drugs? (found|parcel)|digital arrest|giraftar|jail)\b"
        ),
        _rx(r"(गिरफ्तार|गिरफ़्तार|वारंट|कानूनी कार्रवाई|अटक|डिजिटल अरेस्ट|মামলা হয়েছে|কারাগার|গ্রেফতার|গ্রেপ্তার|ডিজিটাল অ্যারেস্ট|ডিজিটাল এরেস্ট|கைது|டிஜிட்டல் அரெஸ்ட்)"),
    ],
    Tactic.THREAT_DISCONNECTION: [
        _rx(
            r"\b(electricity|power|bijli|light|connection|sim|mobile number|number|gas|water)\b.{0,40}"
            r"\b(disconnect\w*|cut|band|blocked|deactivat\w*|suspend\w*|kat (jayega|jaega|denge))\b"
        ),
        _rx(r"\b(disconnect(ed|ion)? (tonight|today)|will be disconnected|band ho jayega|band kar diya jayega)\b"),
        _rx(r"(बिजली.{0,30}(कट|काट|बंद)|कनेक्शन.{0,20}(कट|बंद)|वीज.{0,30}(खंडित|कापली|बंद)|বিদ্যুৎ.{0,30}(বিচ্ছিন্ন|কাটা|বন্ধ)|மின்.{0,30}(துண்டி|நிறுத்த))"),
    ],
    Tactic.ACCOUNT_SUSPENSION: [
        _rx(r"\b(account|a/c|card|kyc|wallet|pan|sim|khata)\b.{0,30}\b(block(ed)?|suspend(ed)?|freez(e|ed)|frozen|deactivat\w*|closed|band)\b"),
        _rx(r"((खाता|खाते|अकाउंट|केवाईसी|केवायसी).{0,25}(बंद|ब्लॉक|निलंबित)|(கணக்கு|அக்கவுண்ட்|கார்டு).{0,25}(முடக்க|பிளாக்|நிறுத்த)|"
            r"(অ্যাকাউন্ট|একাউন্ট|কার্ড).{0,25}(বন্ধ|ব্লক|স্থগিত))"),
    ],
    Tactic.IMPERSONATION_BANK: [
        _rx(
            r"\b(sbi|state bank|hdfc|icici|axis bank|kotak|pnb|punjab national|bank of baroda|canara|yes bank|idfc|"
            r"indusind|union bank|bank manager|bank official|bank (se|from)|from your bank|rbi|reserve bank)\b"
        ),
        _rx(r"(बैंक|बँक|भारतीय रिज़र्व बैंक|ব্যাংক|ব্যাঙ্ক|வங்கி)"),
    ],
    Tactic.IMPERSONATION_GOVERNMENT: [
        _rx(
            r"\b(police|cbi|customs|income tax|trai|department of telecom(munications)?|dot officer|cyber cell|crime branch|"
            r"uidai|ministry|government of india|govt|sarkari|electricity board|bescom|msedcl|mahadiscom|tneb|tangedco|"
            r"wbsedcl|bses|pm kisan|epfo|narcotics bureau|ncb)\b"
        ),
        _rx(r"(पुलिस|सरकार|आयकर|सीमा शुल्क|बिजली विभाग|पोलीस|पोलिस|सीबीआई|सीबीआय|कस्टम|পুলিশ|সিবিআই|কাস্টমস|காவல்|போலீஸ்|சிபிஐ|சுங்க)"),
    ],
    Tactic.IMPERSONATION_COMPANY: [
        _rx(
            r"\b(amazon|flipkart|fedex|dhl|blue ?dart|india post|courier|jio|airtel|bsnl|vodafone|whatsapp support|"
            r"microsoft|netflix|swiggy|zomato|paytm|phonepe|google pay|gpay|customer care|support team|fastag)\b"
        ),
    ],
    Tactic.CREDENTIAL_REQUEST: [
        _rx(_ASK_VERBS + r".{0,30}" + _CREDENTIAL_TERMS),
        _rx(_CREDENTIAL_TERMS + r".{0,30}" + _ASK_VERBS),
    ],
    Tactic.PERSONAL_INFO_REQUEST: [
        _rx(
            r"\b(share|send|provide|update|upload|submit|enter|bhejo|batao)\b.{0,30}"
            r"\b(aadhaa?r|pan (card|number|details)|date of birth|dob|bank details|account number|ifsc|selfie|photo id|kyc documents?)\b"
        ),
        _rx(r"(आधार|पैन|पॅन).{0,20}(भेजें|बताएं|अपडेट|पाठवा|सांगा)|(ஆதார்|பான்).{0,30}(அனுப்ப|புதுப்பி|பகிர)|(আধার|প্যান).{0,30}(পাঠান|আপডেট|দিন)"),
    ],
    Tactic.PAYMENT_REQUEST: [
        _rx(
            r"\b(pay|payment|transfer|send money|deposit|fee|charges?|fine|penalty|processing fee|registration fee|"
            r"security deposit|pay karo|jama karo|bhugtan)\b.{0,40}(rs\.?|₹|inr|rupees|\b\d)"
        ),
        _rx(r"\b(pay (now|immediately|the (bill|fine|fee|amount))|(clear|settle) (the |your )?(pending|outstanding|due) (bill|dues|amount|payment))\b"),
        _rx(r"(भुगतान|शुल्क|जुर्माना|पैसे जमा).{0,30}(करें|करो|₹|\d)"),
        _rx(
            r"(पैसे|पैसा|रक्कम|रकम|शुल्क|दंड).{0,30}(ट्रांसफर कर|भेजें|भेजो|भेजिए|जमा कर|ट्रान्सफर कर|पाठवा|भरा)|"
            r"(பணம்|பணத்தை|கட்டணம்|அபராதம்|தொகை|ரூபாய்).{0,30}(அனுப்பவும்|அனுப்புங்கள்|செலுத்தவும்|செலுத்துங்கள்|கட்டவும்|கட்டுங்கள்|மாற்றவும்|மாற்றுங்கள்)|"
            r"(টাকা|ফি|জরিমানা).{0,30}(পাঠান|পাঠাতে হবে|জমা দিন|ট্রান্সফার করুন|পরিশোধ করুন|দিতে হবে)"
        ),
        # "transfer your money to an RBI / safe / verification account" (digital-arrest and fake-officer scams)
        _rx(
            r"\b(transfer|send|move|deposit|put|keep)\b.{0,30}\b(money|funds?|amount|savings|paise|balance)\b.{0,40}"
            r"\b(rbi|reserve bank|safe|secure|secret|verification|verify|government|govt|supervision|escrow|investigation|cbi|police|court)\b"
            r".{0,20}\b(account|a/?c|khata)\b"
        ),
        _rx(r"\b(rbi|safe|secure|secret|verification|supervision|escrow) (bank )?(account|a/?c)\b.{0,40}\b(transfer|send|deposit|verify|verification|clear)"),
    ],
    Tactic.REFUND_MANIPULATION: [
        _rx(r"\b(refund|cashback|excess (amount|payment)|sent (by )?mistake|wrongly (sent|transferred|credited)|galti se|return the (money|amount)|reversal)\b"),
        _rx(r"(रिफंड|गलती से|चुकून|ரீஃபண்ட்|தவறுதலாக|রিফান্ড|ভুল করে)"),
    ],
    Tactic.COLLECT_REQUEST_PIN: [
        _rx(r"\b(enter|daalo|dalo|type|put)\b.{0,20}\b(upi )?pin\b.{0,40}\b(receive|get|credit(ed)?|refund|milega|milenge|prapt)\b"),
        _rx(r"(पैसे (पाने|प्राप्त|लेने|मिळव)).{0,30}(पिन|pin)|(பணம் பெற|பணத்தைப் பெற).{0,30}(பின்|pin)|(টাকা পেতে|টাকা পাওয়ার).{0,30}(পিন|pin)"),
        _rx(r"\b(collect request|approve (the )?request to (receive|get)|accept (the )?request to receive)\b"),
    ],
    Tactic.QR_CODE_PAYMENT: [
        _rx(r"\bscan\b.{0,20}\b(qr|code)\b|\bqr code\b.{0,40}\b(scan|receive|payment|refund|prize)\b"),
        _rx(r"(क्यूआर|qr).{0,15}(स्कैन|स्कॅन|ஸ்கேன்|স্ক্যান)|(கியூஆர்|க்யூஆர்).{0,15}ஸ்கேன்|কিউআর.{0,15}স্ক্যান"),
    ],
    Tactic.REMOTE_ACCESS_APP: [
        _rx(r"\b(any ?desk|team ?viewer|quick ?support|rust ?desk|air ?droid|ultra ?viewer|alpemix|screen ?shar(e|ing)|remote (access|control|desktop))\b"),
        _rx(r"(एनीडेस्क|ॲनीडेस्क|टीमव्यूअर|टीमव्ह्यूअर|स्क्रीन शेयर|स्क्रीन शेअर|எனிடெஸ்க்|ஏனிடெஸ்க்|அனிடெஸ்க்|டீம்வியூவர்|অ্যানিডেস্ক|এনিডেস্ক|টিমভিউয়ার|স্ক্রিন শেয়ার)"),
    ],
    Tactic.MALICIOUS_APP_DOWNLOAD: [
        _rx(r"(\.apk\b|\bapk file\b|\b(download|install)\b.{0,20}\b(this|the|our|given|below)?\s?(app|application)\b|\bapp (download|install) (karo|karein|kijiye)\b)"),
        _rx(r"(ऐप|एप|ॲप|एपीके|ஆப்|செயலி|অ্যাপ|apk).{0,25}(डाउनलोड|इंस्टॉल|इन्स्टॉल|பதிவிறக்|இன்ஸ்டால்|ডাউনলোড|ইনস্টল)"),
    ],
    Tactic.SUSPICIOUS_LINK: [
        _rx(r"\b(click|tap|open|visit|update|verify)\b.{0,25}\b(link|here|below|url|website)\b"),
        _rx(r"\blink (par|pe|pr) (click|tap)\b|(लिंक पर क्लिक|लिंक खोलें|लिंकवर क्लिक|लिंक उघडा|(லிங்க்|லிங்கை|இணைப்பை).{0,10}(கிளிக்|க்ளிக்|அழுத்த|திற)|(লিঙ্কে|লিংকে|লিঙ্ক|লিংক).{0,6}(ক্লিক|খুলুন))"),
    ],
    Tactic.PRIZE_REWARD: [
        _rx(
            r"\b(you (have )?won|winner|congratulations|congrats|lucky draw|lottery|jackpot|cash prize|reward points?|"
            r"kbc|kaun banega crorepati|free (iphone|gift|recharge|laptop)|lucky winner|inaam)\b"
        ),
        _rx(r"(इनाम|लॉटरी|विजेता|बक्षीस|जिंकल|পুরস্কার|লটারি|জিতেছেন|பரிசு|லாட்டரி|வென்றுள்ள)"),
    ],
    Tactic.UNREALISTIC_RETURNS: [
        _rx(
            r"\b((double|triple) (your |the )?money|guaranteed (returns?|profit|income)|risk[- ]free (returns?|profit|investment)|"
            r"daily profit|\d{2,3} ?% (returns?|profit)|paisa double)\b"
        ),
        _rx(r"(पैसे|पैसा).{0,15}(दुप्पट|दोगुना|दोगुने|डबल)|(பணம்|பணத்தை).{0,15}(இரட்டிப்பு|இரட்டிப்பாக)|টাকা.{0,15}(দ্বিগুণ|ডবল)|(गारंटीड|खात्रीशीर|निश्चित|உறுதியான|নিশ্চিত) ?(रिटर्न|मुनाफा|नफा|लाभ|லாபம்|লাভ)"),
    ],
    Tactic.JOB_OFFER: [
        _rx(
            r"\b(part[- ]time (job|work)|work from home|wfh job|online job|earn (rs\.?|₹)?\s?\d|daily (income|earning)|"
            r"like (youtube )?videos|rate (hotels?|products?|movies?)|task[- ]based|tasks? (and|to) earn|ghar baithe (kamaye|kamao|kamaiye)|naukri)\b"
        ),
        _rx(r"(वर्क फ्रॉम होम|घर बैठे|पार्ट टाइम|घरबसल्या|வீட்டிலிருந்தே (சம்பாதி|வேலை)|பகுதி நேர வேலை|ঘরে বসে (আয়|কাজ|টাকা)|পার্ট টাইম)"),
    ],
    Tactic.SECRECY_ISOLATION: [
        _rx(
            r"\b((don'?t|do not|never) (tell|inform|share this with) (anyone|anybody|your family|the bank)|keep (this|it) (secret|confidential)|"
            r"kisi ko (mat|na) (batana|bataye|bataiye)|stay on (the )?(video )?call|do not (disconnect|cut) the call)\b"
        ),
        _rx(
            r"\b((must|should|could) ?(not|n'?t)|told (me|us|him|her) not to|asked (me|us) not to|not to) (tell|inform|talk to|contact) "
            r"(anyone|anybody|family|your family|my family|the bank|police|relatives)\b"
        ),
        _rx(r"(किसी को (न|मत) (बताएं|बताना)|कॉल (न|मत) काट|कोणालाही सांगू नका|कोणाला सांगू नका|कॉल कट करू नका|யாரிடமும் சொல்ல|அழைப்பைத் துண்டிக்க|কাউকে বলবেন না|কাউকে জানাবেন না|কল কাটবেন না)"),
    ],
    Tactic.FAKE_CUSTOMER_CARE: [
        _rx(r"\b(customer care|helpline|toll[- ]free|support) (number|no\.?)\b.{0,25}(\+?91|\d{5})"),
        _rx(r"\bcall (this|our|the) (customer care|helpline|support) (number|no\.?)\b"),
    ],
}

TACTIC_LABELS: dict[Tactic, str] = {
    Tactic.URGENCY: "Creates urgency or a short deadline",
    Tactic.THREAT_LEGAL: "Threatens arrest, police or legal action",
    Tactic.THREAT_DISCONNECTION: "Threatens to disconnect a service (electricity, SIM, connection)",
    Tactic.ACCOUNT_SUSPENSION: "Claims an account, card or KYC will be blocked",
    Tactic.IMPERSONATION_BANK: "Claims to be from a bank or the RBI",
    Tactic.IMPERSONATION_GOVERNMENT: "Claims to be from police, a government department or a utility",
    Tactic.IMPERSONATION_COMPANY: "Claims to be from a well-known company or customer care",
    Tactic.CREDENTIAL_REQUEST: "Asks for an OTP, UPI PIN, password or card details",
    Tactic.PERSONAL_INFO_REQUEST: "Asks for Aadhaar, PAN, bank or other personal details",
    Tactic.PAYMENT_REQUEST: "Asks for a payment, fee or fine",
    Tactic.REFUND_MANIPULATION: "Uses a refund, cashback or 'money sent by mistake' story",
    Tactic.COLLECT_REQUEST_PIN: "Asks you to enter your UPI PIN to 'receive' money",
    Tactic.QR_CODE_PAYMENT: "Asks you to scan a QR code to receive money",
    Tactic.REMOTE_ACCESS_APP: "Asks you to install a screen-sharing / remote-access app",
    Tactic.MALICIOUS_APP_DOWNLOAD: "Asks you to download or install an app or APK file",
    Tactic.SUSPICIOUS_LINK: "Asks you to click a link",
    Tactic.PRIZE_REWARD: "Promises a prize, lottery or reward",
    Tactic.UNREALISTIC_RETURNS: "Promises guaranteed or unrealistic returns",
    Tactic.JOB_OFFER: "Offers easy online work or part-time income",
    Tactic.SECRECY_ISOLATION: "Tells you to keep it secret or stay on the call",
    Tactic.FAKE_CUSTOMER_CARE: "Gives an unofficial customer-care or helpline number",
}

# Tactics whose plain mention is not a red flag by itself (legitimate messages also mention banks).
CONTEXT_ONLY_TACTICS: frozenset[Tactic] = frozenset(
    {Tactic.IMPERSONATION_BANK, Tactic.IMPERSONATION_COMPANY, Tactic.IMPERSONATION_GOVERNMENT}
)


@dataclass(frozen=True)
class TacticHit:
    tactic: Tactic
    excerpt: str  # matched text (caller masks before showing)


def _protective(text: str, match: re.Match[str]) -> bool:
    """True if a protective negation precedes the request or sits inside it ("OTP ... do not share")."""
    start = max(0, match.start() - 40)
    boundary = max(text.rfind(ch, start, match.start()) for ch in ".!?।\n")
    if boundary >= 0:
        start = boundary + 1  # stay within the current sentence
    return bool(_PROTECTIVE_NEGATION.search(text[start : match.end()]))


def detect_tactics(text: str) -> list[TacticHit]:
    """Rule-based tactic detection. `text` should be normalized and lower-cased."""
    hits: list[TacticHit] = []
    for tactic, patterns in TACTIC_PATTERNS.items():
        for pattern in patterns:
            for match in pattern.finditer(text):
                if tactic in (Tactic.CREDENTIAL_REQUEST, Tactic.PERSONAL_INFO_REQUEST) and _protective(text, match):
                    continue  # "never share your OTP" is advice, not a request
                hits.append(TacticHit(tactic, match.group(0)[:120]))
                break
            if hits and hits[-1].tactic == tactic:
                break
    return hits


def protective_advice_present(text: str) -> bool:
    """Legitimate transactional messages usually say 'do not share this OTP'."""
    return bool(
        re.search(r"(do not|don'?t|never)\s+(share|disclose|tell)\b.{0,30}\b(otp|pin|password|code)", text, _F)
        or re.search(r"(otp|pin|code)\b.{0,40}(do not|don'?t|never)\s+(share|disclose)", text, _F)
        or re.search(r"(किसी के साथ साझा न करें|किसी को न बताएं)", text)
    )


_CHANNEL_PATTERNS: dict[Channel, re.Pattern[str]] = {
    Channel.SMS: _rx(r"\b(sms|text message|smishing)\b"),
    Channel.WHATSAPP: _rx(r"\b(whats ?app)\b"),
    Channel.PHONE_CALL: _rx(r"\b(call(s|ed|ing|er)?|phone call|video call|vishing|ivr)\b|(फोन|कॉल)"),
    Channel.EMAIL: _rx(r"\b(e-?mail|phishing mail|inbox)\b"),
    Channel.UPI: _rx(r"\b(upi|bhim|gpay|google pay|phonepe|paytm|collect request|@ybl|@okaxis|@oksbi|@paytm)\b"),
    Channel.QR_CODE: _rx(r"\bqr\b"),
    Channel.SOCIAL_MEDIA: _rx(r"\b(instagram|facebook|telegram|youtube|twitter|x\.com|social media|linkedin)\b"),
    Channel.MOBILE_APP: _rx(r"\b(apk|app store|play store|mobile app|android app|loan app)\b"),
}


def detect_channels(text: str, *, has_link: bool = False) -> list[Channel]:
    channels = [c for c, p in _CHANNEL_PATTERNS.items() if p.search(text)]
    if has_link and Channel.LINK_WEBSITE not in channels:
        channels.append(Channel.LINK_WEBSITE)
    return channels


# Category keyword rules, checked in priority order. Each entry: (category, pattern, required tactics any-of).
_CATEGORY_KEYWORDS: list[tuple[ScamCategory, re.Pattern[str] | None, frozenset[Tactic]]] = [
    (ScamCategory.DIGITAL_ARREST, _rx(r"(digital arrest|डिजिटल (अरेस्ट|अटक)|டிஜிட்டல் (அரெஸ்ட்|கைது)|ডিজিটাল (অ্যারেস্ট|এরেস্ট|গ্রেফতার|গ্রেপ্তার)|मनी लॉन्ड्रिंग|பணமோசடி வழக்கு|মানি লন্ডারিং|money laundering|narcotics|drugs? (found|parcel))"), frozenset()),
    (ScamCategory.SEXTORTION, _rx(r"\b(sextortion|nude|intimate (video|photo)|morphed|obscene video)\b|अश्लील"), frozenset()),
    (ScamCategory.EXECUTIVE_IMPERSONATION, _rx(r"\b(this is your (md|ceo|boss|director|chairman|manager)|i am (in|stuck in) a meeting|boss scam|ceo fraud|business email compromise)\b"), frozenset()),
    (ScamCategory.REMOTE_ACCESS_SCAM, None, frozenset({Tactic.REMOTE_ACCESS_APP})),
    (ScamCategory.MALICIOUS_APP, None, frozenset({Tactic.MALICIOUS_APP_DOWNLOAD})),
    (ScamCategory.COURIER_CUSTOMS, _rx(r"\b(courier|parcel|package|shipment|fedex|dhl|customs|india post|delivery (failed|attempt))\b|पार्सल|कूरियर|कुरिअर|பார்சல்|கூரியர்|পার্সেল|কুরিয়ার"), frozenset()),
    (ScamCategory.UTILITY_BILL, _rx(r"\b(electricity|bijli|power bill|light bill|electric bill|gas connection)\b|बिजली|वीज|বিদ্যুৎ|மின்"), frozenset()),
    (ScamCategory.KYC_UPDATE, _rx(r"\b(kyc|re-?kyc|e-?kyc)\b|केवाईसी|केवायसी|கேஒய்சி|কেওয়াইসি"), frozenset()),
    (ScamCategory.LOAN_APP_SCAM, _rx(r"\b(instant loan|loan app|loan approved|pre-?approved loan|loan (processing|sanction))\b"), frozenset()),
    (ScamCategory.CRYPTO_SCAM, _rx(r"\b(crypto|bitcoin|usdt|binance|ethereum|wallet address)\b"), frozenset()),
    (ScamCategory.INVESTMENT_TRADING_SCAM, _rx(r"\b(stock (tips|market)|trading (group|app|platform)|ipo allotment|investment (plan|scheme|group))\b"), frozenset({Tactic.UNREALISTIC_RETURNS})),
    (ScamCategory.JOB_TASK_SCAM, None, frozenset({Tactic.JOB_OFFER})),
    (ScamCategory.LOTTERY_PRIZE, None, frozenset({Tactic.PRIZE_REWARD})),
    (ScamCategory.SIM_SWAP, _rx(r"\b(sim swap|e-?sim|sim (upgrade|replacement|card block))\b"), frozenset()),
    (ScamCategory.ROMANCE_MATRIMONY, _rx(r"\b(matrimon\w*|dating|marriage proposal|romance)\b"), frozenset()),
    (ScamCategory.MARKETPLACE_SCAM, _rx(r"\b(olx|quikr|marketplace|army (officer|man|personnel))\b"), frozenset()),
    (ScamCategory.REFUND_SCAM, None, frozenset({Tactic.REFUND_MANIPULATION})),
    (ScamCategory.QR_CODE_SCAM, None, frozenset({Tactic.QR_CODE_PAYMENT})),
    (ScamCategory.UPI_PAYMENT_FRAUD, None, frozenset({Tactic.COLLECT_REQUEST_PIN})),
    (ScamCategory.FAKE_CUSTOMER_CARE, None, frozenset({Tactic.FAKE_CUSTOMER_CARE})),
    (ScamCategory.GOVERNMENT_IMPERSONATION, None, frozenset({Tactic.THREAT_LEGAL})),
    (ScamCategory.OTP_CREDENTIAL_THEFT, None, frozenset({Tactic.CREDENTIAL_REQUEST})),
]


def infer_categories(text: str, tactics: set[Tactic], *, has_risky_link: bool = False) -> list[ScamCategory]:
    """Candidate categories, most specific first. Empty list = no category evidence."""
    found: list[ScamCategory] = []
    for category, pattern, needed in _CATEGORY_KEYWORDS:
        if (pattern is not None and pattern.search(text)) or (needed and needed & tactics):
            if category not in found:
                found.append(category)
    if Tactic.IMPERSONATION_BANK in tactics and tactics & {Tactic.CREDENTIAL_REQUEST, Tactic.ACCOUNT_SUSPENSION}:
        found.append(ScamCategory.BANK_IMPERSONATION)
    if Tactic.IMPERSONATION_GOVERNMENT in tactics and ScamCategory.GOVERNMENT_IMPERSONATION not in found and (
        tactics - CONTEXT_ONLY_TACTICS
    ):
        found.append(ScamCategory.GOVERNMENT_IMPERSONATION)
    if (Tactic.SUSPICIOUS_LINK in tactics or has_risky_link) and ScamCategory.PHISHING_LINK not in found:
        found.append(ScamCategory.PHISHING_LINK)
    return found


# ---- relevance of collected public reports ------------------------------------------------------

# Relevance filter for collected reports. Bump FILTER_VERSION whenever these rules change: records rejected
# by an older version are re-evaluated by `worker reprocess` and when the source lists them again.
FILTER_VERSION = 2

FRAUD_TERMS = _rx(
    r"\b(fraud\w*|defraud\w*|scam\w*|phish\w*|smish\w*|vish\w*|fake|impersonat\w*|beware|"
    r"caution(s|ed|ing)? (the )?(public|members|citizens|users)|cyber[- ]?crimes?|cyber[- ]?(fraud|criminal)s?|"
    r"digital arrests?|otp|kyc|sextortion|money mules?|mule accounts?|"
    r"unauthori[sz]ed (entities|platforms|transactions?|apps?|lending)|ponzi|loan apps?|"
    r"(banking )?trojans?|malware|spyware|stalkerware|malicious (apps?|apks?|files?|links?|executables?|websites?|sites?|software)|"
    r"apks?|spoof\w*|counterfeit|forged|deceptive|lure\w*|social engineering|business email compromise|"
    r"deepfakes?|payment (diversion|redirection|workflows?)|account takeovers?|"
    r"(hack\w*|hijack\w*|compromis\w*|takeover of) (\w+ ){0,2}accounts?|credential (theft|exposure|harvesting|stuffing)|"
    r"identity theft|steal\w* (\w+ ){0,2}(credentials|passwords?|money|data|information|details)|"
    r"remote (access|desktop) (apps?|tools?|software)|screen ?sharing apps?|anydesk|teamviewer|"
    r"sim swap\w*|cheat\w*|extort\w*|tamper\w* (\w+ ){0,2}qr|qr codes? (fraud|scam|tamper\w*))\b"
)
# Indic-script terms are matched without \b: Python's \b splits Devanagari words at vowel signs.
INDIC_FRAUD_TERMS = re.compile(
    "धोखाधड़ी|धोखा|ठगी|ठगों|ठग|स्कैम|फ्रॉड|फर्जी|जालसाज|साइबर अपराध|साइबर क्राइम|साइबर ठग|डिजिटल अरेस्ट|म्यूल|"
    "मैलवेयर|फिशिंग|ओटीपी|केवाईसी|फसवणूक|প্রতারণা|জালিয়াতি|மோசடி|మోసం"
)
# Official cyber-crime sources (I4C, PIB cyber-crime list) publish citizen-safety material that may describe a
# scam without the usual fraud words ("steal sensitive data", "attacks on students"). For them the cheaper
# keyword stage is lenient and Gemini makes the final relevance decision.
CYBER_SAFETY_TERMS = _rx(
    r"\b(cyber[- ]?(safety|security|hygiene|attacks?|threats?|awareness)|hack\w*|eavesdrop\w*|data (theft|breach\w*)|"
    r"online (safety|crimes?|threats?)|steal\w*|(women|children|students|senior citizens) (online|safety))\b"
)
INDIC_CYBER_TERMS = re.compile("साइबर|ऑनलाइन अपराध|हैकिंग")
# For non-Indian news sources we additionally require an India / consumer-payment angle.
INDIA_OR_CONSUMER = _rx(
    r"\b(india\w*|rbi|npci|upi|aadhaa?r|rupee|₹|cert-in|whatsapp|sms|telegram|delhi|mumbai|bengaluru|bangalore|chennai|"
    r"kolkata|hyderabad|pune|android banking|smishing|bank customers?)\b"
)


@dataclass(frozen=True)
class RelevanceDecision:
    relevant: bool
    reason: str  # short and human readable; stored as the rejection reason when not relevant
    matched: str = ""  # the term that made it relevant (for monitoring)


def relevance_check(text: str, *, require_india: bool = False, lenient: bool = False) -> RelevanceDecision:
    """Keyword stage of the relevance filter. `text` should be lower-cased."""
    hit = FRAUD_TERMS.search(text) or INDIC_FRAUD_TERMS.search(text)
    if hit is None and lenient:
        hit = CYBER_SAFETY_TERMS.search(text) or INDIC_CYBER_TERMS.search(text)
    if hit is None:
        if lenient:
            return RelevanceDecision(False, "no fraud, scam or cyber-safety terms")
        return RelevanceDecision(False, "no fraud or scam terms")
    if require_india and not INDIA_OR_CONSUMER.search(text):
        return RelevanceDecision(False, f"fraud term '{hit.group(0)[:40]}' but no India or consumer angle (international news)")
    return RelevanceDecision(True, "keyword match", hit.group(0)[:60])


def is_fraud_relevant(text: str, *, require_india: bool = False, lenient: bool = False) -> bool:
    return relevance_check(text, require_india=require_india, lenient=lenient).relevant


_CATEGORY_SYNONYMS: dict[str, ScamCategory] = {
    "phishing": ScamCategory.PHISHING_LINK,
    "smishing": ScamCategory.PHISHING_LINK,
    "kyc": ScamCategory.KYC_UPDATE,
    "otp": ScamCategory.OTP_CREDENTIAL_THEFT,
    "upi": ScamCategory.UPI_PAYMENT_FRAUD,
    "qr": ScamCategory.QR_CODE_SCAM,
    "remote": ScamCategory.REMOTE_ACCESS_SCAM,
    "anydesk": ScamCategory.REMOTE_ACCESS_SCAM,
    "apk": ScamCategory.MALICIOUS_APP,
    "malware": ScamCategory.MALICIOUS_APP,
    "trojan": ScamCategory.MALICIOUS_APP,
    "digital arrest": ScamCategory.DIGITAL_ARREST,
    "courier": ScamCategory.COURIER_CUSTOMS,
    "customs": ScamCategory.COURIER_CUSTOMS,
    "electricity": ScamCategory.UTILITY_BILL,
    "customer care": ScamCategory.FAKE_CUSTOMER_CARE,
    "job": ScamCategory.JOB_TASK_SCAM,
    "task": ScamCategory.JOB_TASK_SCAM,
    "investment": ScamCategory.INVESTMENT_TRADING_SCAM,
    "trading": ScamCategory.INVESTMENT_TRADING_SCAM,
    "loan": ScamCategory.LOAN_APP_SCAM,
    "lottery": ScamCategory.LOTTERY_PRIZE,
    "prize": ScamCategory.LOTTERY_PRIZE,
    "refund": ScamCategory.REFUND_SCAM,
    "sextortion": ScamCategory.SEXTORTION,
    "matrimon": ScamCategory.ROMANCE_MATRIMONY,
    "romance": ScamCategory.ROMANCE_MATRIMONY,
    "olx": ScamCategory.MARKETPLACE_SCAM,
    "sim swap": ScamCategory.SIM_SWAP,
    "crypto": ScamCategory.CRYPTO_SCAM,
    "boss": ScamCategory.EXECUTIVE_IMPERSONATION,
    "ceo": ScamCategory.EXECUTIVE_IMPERSONATION,
    "impersonat": ScamCategory.GOVERNMENT_IMPERSONATION,
}


def normalize_category(value: str | ScamCategory | None) -> ScamCategory:
    """Map free text or enum values (from storage, Gemini or older records) to ScamCategory."""
    if isinstance(value, ScamCategory):
        return value
    if not value:
        return ScamCategory.UNKNOWN
    v = value.strip().lower().replace("-", "_")
    try:
        return ScamCategory(v)
    except ValueError:
        pass
    spaced = v.replace("_", " ")
    for key, category in _CATEGORY_SYNONYMS.items():
        if key in spaced:
            return category
    return ScamCategory.OTHER
