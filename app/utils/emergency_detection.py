"""IN SIMPLE WORDS:
Finds emergencies without AI: the user says they already shared an OTP, lost money, installed a remote
app, and so on, in English, Hinglish, Hindi and some other Indian languages. It ignores warnings like
'never share your OTP' and questions like 'what if I shared my OTP?'.
FLOW: cleaned message -> language rule packs -> skip negations/questions/pasted scam text -> emergency signals
WHAT'S INSIDE (technical, in easy words):
- detect_emergencies(text) -> EmergencyAssessment
  Finds emergency signals with regex rules in English, Hinglish, Hindi, Marathi, Bengali and Tamil:
  money lost, OTP / UPI PIN shared, card compromised, remote-access app installed, link clicked ...
  It ignores negated ('I did NOT share OTP') and hypothetical ('what if I share...') sentences.
- EmergencyAssessment: signals, negated, hypothetical, fraud_context; .urgency -> Urgency.
- class Rule + EN_RULES / HINDI_RULES / ...: one regex per signal per language (LANGUAGE_PACKS).

Layer D: deterministic emergency detection, independent of Gemini.

Design:
- Rules are grouped in per-language packs (English, Hinglish, Hindi; small seed packs for Marathi,
  Bengali and Tamil). Adding a language means adding a pack, not changing the engine.
- A rule matches a *completed* action (past/perfective verbs: "shared", "de diya", "दे दिया"),
  not a mention. "Never share your OTP" or "OTP dena chahiye?" do not match.
- Each match is checked, within its clause, for negation ("I did not share my OTP"),
  hypothetical/educational framing ("what if I shared my OTP?"), and second-person lure text
  ("your account has been debited" inside a pasted scam SMS).
- Some rules need fraud context (e.g. "entered OTP" is normal during a real login).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.schemas.triage import CRITICAL_SIGNALS, HIGH_SIGNALS, Signal, Urgency

_F = re.IGNORECASE


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, _F)


@dataclass(frozen=True)
class Rule:
    signal: Signal
    pattern: re.Pattern[str]
    needs_fraud_context: bool = False
    inherent_negation: bool = False  # e.g. "I did not make this transaction": negation is the meaning
    suspicion_downgrade: Signal | None = None  # signal to use when phrased as a suspicion


# ---------------------------------------------------------------- shared vocab
_MONEY_EN = r"(money|amount|rs\.?|inr|₹|rupees?|\d[\d,]*k?|lakhs?|savings|balance|funds|salary)"
# Disclosure verbs. "he sent me an OTP" / "caller told me to share OTP" must NOT count as disclosure,
# so verbs are either first-person ("I sent"), bare but not after a third-person subject, or passive.
_DISCLOSE_EN = (
    r"((\b(i|we|i've|i have|i had|we have)\b.{0,15}?\b(shared|gave|given|told|sent|forwarded|provided|read out|disclosed|revealed))"
    r"|((?<!he )(?<!she )(?<!they )(?<!caller )(?<!bank )\b(shared|gave|disclosed|revealed|read out)))"
)
_PASSIVE_DISCLOSE_EN = r"(was|were|got|has been|have been|had been) (shared|given|disclosed|leaked|revealed|sent to (him|her|them|the caller))"
_ENTER_EN = r"(entered|typed|filled|put|submitted|keyed in|input)"
_FIN_ACCOUNT_EN = r"(bank|upi|paytm|phone ?pe|gpay|google pay|bhim|net ?banking|savings|credit card|debit card|card)"

_DISCLOSE_HI_LATN = (
    r"(de diya|de di|de dia|de diye|diya|dia|di|bata diya|bata di|bata dia|bataya|bhej diya|bhej di|"
    r"bhej dia|share kar diya|share kar di|share kiya|share kr diya|share ho gaya|bol diya|bol di)"
)
_ENTER_HI_LATN = r"(daal diya|dal diya|daal di|dal di|daala|dala|enter kar diya|enter kiya|enter kr diya|type kar diya|bhar diya|fill kar diya|likh diya)"
_DISCLOSE_HI = r"(दे दिया|दे दी|दिया|दी|बता दिया|बता दी|बताया|भेज दिया|भेज दी|शेयर कर दिया|शेयर किया|बोल दिया)"
_ENTER_HI = r"(डाल दिया|डाल दी|डाला|दर्ज कर दिया|भर दिया|टाइप कर दिया)"
_REMOTE_APPS = r"(any ?desk|team ?viewer|quick ?support|rust ?desk|air ?droid|ultra ?viewer|screen ?shar\w*|remote (access|control|desktop)( app)?|एनीडेस्क|ॲनीडेस्क|टीमव्यूअर|टीमव्ह्यूअर|स्क्रीन शेयर|स्क्रीन शेअर|எனிடெஸ்க்|ஏனிடெஸ்க்|அனிடெஸ்க்|டீம்வியூவர்|স্ক্রিন শেয়ার|অ্যানিডেস্ক|এনিডেস্ক|টিমভিউয়ার)"

# ---------------------------------------------------------------- English pack
EN_RULES: list[Rule] = [
    # OTP
    Rule(Signal.OTP_DISCLOSED, _rx(rf"\b{_DISCLOSE_EN}\b.{{0,40}}?\b(otp|one[- ]time password|verification code)\b")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"\b(otp|one[- ]time password|verification code)\b.{{0,40}}?\b({_PASSIVE_DISCLOSE_EN}|{_DISCLOSE_EN})\b")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"\b{_ENTER_EN}\b.{{0,40}}?\b(otp|one[- ]time password|verification code)\b"), needs_fraud_context=True),
    # UPI PIN
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"\b{_DISCLOSE_EN}\b.{{0,40}}?\b(upi[- ]?pin|m-?pin|atm pin|card pin|pin(?! ?code))\b")),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"\b(upi[- ]?pin|m-?pin|atm pin)\b.{{0,40}}?\b({_PASSIVE_DISCLOSE_EN}|{_DISCLOSE_EN})\b")),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"\b{_ENTER_EN}\b.{{0,40}}?\b(upi[- ]?pin|m-?pin|pin(?! ?code))\b"), needs_fraud_context=True),
    # Card
    Rule(Signal.CARD_COMPROMISED, _rx(rf"\b({_DISCLOSE_EN}|{_ENTER_EN})\b.{{0,40}}?\b(cvv|card number|card details|card no|expiry)\b"), needs_fraud_context=True),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"\b{_DISCLOSE_EN}\b.{{0,40}}?\bcvv\b")),
    Rule(Signal.CARD_COMPROMISED, _rx(r"\b(my )?(debit |credit |atm )?card\b.{0,20}?\b(was |got |has been )?(cloned|skimmed|misused|hacked)\b")),
    # Banking credentials
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"\b({_DISCLOSE_EN}|{_ENTER_EN})\b.{{0,40}}?\b(net ?banking|internet banking|bank(ing)? (password|login|credentials|user ?id))\b"), needs_fraud_context=True),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"\b(net ?banking|internet banking) (password|login|credentials|details|id)\b.{{0,40}}?\b({_PASSIVE_DISCLOSE_EN}|{_DISCLOSE_EN})\b")),
    # Generic credentials / personal details (high, not critical)
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"\b({_DISCLOSE_EN}|{_ENTER_EN})\b.{{0,40}}?\b(password|login details|credentials|user ?id and password)\b"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"\b({_DISCLOSE_EN}|{_ENTER_EN}|uploaded)\b.{{0,40}}?\b(aadhaa?r|pan( card)?|date of birth|dob|personal (details|information|info)|my details|bank details|account (number|details)|ifsc)\b"), needs_fraud_context=True),
    # Remote access / malicious app
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"\b(installed|downloaded|opened|started|turned on|enabled|gave)\b.{{0,40}}?\b{_REMOTE_APPS}"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,40}}?\b(installed|downloaded|is running|was running|is on)\b"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(r"\b(shared|sharing) my screen\b"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(r"\b(installed|downloaded)\b.{0,40}?\.?\bapk\b"), needs_fraud_context=True),
    # Financial loss
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b{_MONEY_EN}\b.{{0,40}}?\b(was |were |has been |have been |got |is |are )?(stolen|gone|lost|missing|vanished|wiped out|taken out)\b")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b(lost|stole|took)\b.{{0,30}}?\b{_MONEY_EN}")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b(cheated|scammed|duped|defrauded|conned|looted)\b.{{0,20}}?\b(of|out of|for)\b.{{0,20}}?{_MONEY_EN}")),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"\b(i|we|my (father|mother|dad|mom|parents|wife|husband|son|daughter|brother|sister))\b.{0,15}?\b(got|was|were|have been|has been)\b.{0,10}?\b(scammed|cheated|duped|defrauded|looted|robbed)\b")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b{_MONEY_EN}\b.{{0,40}}?\b(was |were |has been |have been |got |is )?(debited|deducted|withdrawn|transferred|cut)\b"), needs_fraud_context=True),
    # A first-person debit report ("debited from my account") is treated as loss even without fraud words.
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b{_MONEY_EN}\b.{{0,40}}?\b(debited|deducted|withdrawn|cut|taken)\b.{{0,20}}?\bfrom (my|our|my (father|mother|dad|mom)'s) (bank )?(account|card|wallet|upi)\b")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b(paid|transferred|sent|deposited)\b.{{0,40}}?{_MONEY_EN}"), needs_fraud_context=True),
    # Unauthorized transaction
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\b(unauthori[sz]ed|unknown|unrecogni[sz]ed|fraudulent)\b.{0,15}?\b(upi |bank |card )?(transactions?|debits?|payments?|transfers?|withdrawals?)\b")),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\bwithout (my )?(permission|consent|knowledge|authori[sz]ation|approval)\b"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\b(i|we)\b.{0,5}?\b(did not|didn't|never|have not|haven't)\b.{0,10}?\b(make|made|do|did|authori[sz]e|initiate|approve)\b.{0,20}?\b(transactions?|payments?|transfers?|debits?)\b"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\b(transactions?|payments?|debits?)\b.{0,30}?\b(not done by me|not made by me|i (did not|didn't) (make|do))\b"), inherent_negation=True),
    # Account compromise
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(rf"\b{_FIN_ACCOUNT_EN}\b.{{0,20}}?\baccount\b.{{0,20}}?\b(was |is |has been |got )?(hacked|compromised|taken over|breached)\b"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(rf"\bsomeone\b.{{0,20}}?\b(is using|logged into|accessed|has access to|is accessing)\b.{{0,20}}?\b{_FIN_ACCOUNT_EN}"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(r"\b(my )?account\b.{0,20}?\b(was |is |has been |got |might be |may be )?(hacked|compromised)\b")),
    # Suspicious link clicked (high, never financial loss on its own)
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(r"\b(clicked|tapped|opened|pressed|visited)\b.{0,30}?\b(link|url|website|site)\b")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(r"\b(link|url)\b.{0,30}?\b(clicked|opened|tapped)\b")),
    # Being manipulated into paying, right now
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(is|are|keeps?|kept|have been|has been)\b.{0,10}?\b(asking|forcing|pressuri[sz]ing|telling|threatening|demanding)\b.{0,25}?\b(pay|transfer|send|deposit|money)\b")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(threaten\w*)\b.{0,30}?\b(arrest|jail|case|fir|police)\b")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(under|in) digital arrest\b|\bdigital arrest\b.{0,30}?\b(me|us|my)\b")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(asked|told) me to (install|download)\b.{0,40}?\b(and i did|i did|i have)\b"), needs_fraud_context=False),
]

# ---------------------------------------------------------------- Hinglish (romanized Hindi) pack
_MONEY_HI_LATN = r"(paise|paisa|paisay|pese|rupaye|rupaiye|rupees?|rs\.?|₹|\d[\d,]*k?|amount|balance|account se|khate se|lakh)"
HINGLISH_RULES: list[Rule] = [
    Rule(Signal.OTP_DISCLOSED, _rx(rf"\b(otp|code)\b.{{0,30}}?\b{_DISCLOSE_HI_LATN}\b")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"\b(otp|code)\b.{{0,30}}?\b{_ENTER_HI_LATN}\b"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"\b(upi ?pin|m-?pin|pin)\b.{{0,30}}?\b({_DISCLOSE_HI_LATN}|{_ENTER_HI_LATN})\b"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"\b(upi ?pin|m-?pin)\b.{{0,30}}?\b{_DISCLOSE_HI_LATN}\b")),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"\b(cvv|card (number|details|no)|card ki details)\b.{{0,30}}?\b({_DISCLOSE_HI_LATN}|{_ENTER_HI_LATN})\b")),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"\b(net ?banking|bank (ka|ki)? ?(password|login))\b.{{0,30}}?\b({_DISCLOSE_HI_LATN}|{_ENTER_HI_LATN})\b")),
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"\b(password|login)\b.{{0,30}}?\b({_DISCLOSE_HI_LATN}|{_ENTER_HI_LATN})\b"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"\b(aadhaa?r|pan|details|bank details|account number)\b.{{0,30}}?\b({_DISCLOSE_HI_LATN}|{_ENTER_HI_LATN})\b"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,30}}?\b(install|download|chalu|on|open)\b.{{0,10}}?\b(kar liya|kar diya|kar li|kar di|kiya|kia|ho gaya|kr liya|kr diya)\b"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b{_MONEY_HI_LATN}.{{0,40}}?\b(kat gaye|kat gaya|kat gayi|kat gye|kat liye|cut ho gaye|cut ho gaya|nikal gaye|nikal gaya|nikal liye|nikaal liye|chale gaye|chala gaya|chale gye|gayab|udd gaye|ud gaye|uda liye|khali ho gaya|chori ho gaye|chori ho gaya|loot liye)\b")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"\b{_MONEY_HI_LATN}.{{0,40}}?\b(debit ho gaye|debit ho gaya|debit hue|transfer ho gaye|transfer ho gaya|bhej diye|bhej diya|de diye|pay kar diya|pay kar diye)\b"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"\b(mere|mera|hamare|humare|papa ke|mummy ke)\b.{0,6}?\b(saath|sath)\b.{0,15}?\b(fraud|scam|dhokha|thagi|froud)\b.{0,10}?\b(ho gaya|ho gya|hua|ho gayi|ho gai)\b")),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"\b(thag liya|thug liya|loot liya|chuna laga|chuna lag gaya)\b")),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\bmaine\b.{0,15}?\b(koi |ye |yeh |aisa )?(transaction|payment|transfer)\b.{0,10}?\b(nahi|nhi|nahin)\b.{0,6}?\b(kiya|kia|ki|kari)\b"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"\bbina\b.{0,10}?\b(permission|bataye|bataaye|puche|poochhe|marzi|otp)\b.{0,40}?\b(paise|kat|debit|transaction|nikal|transfer)\b"), inherent_negation=True),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(r"\b(bank|upi|paytm|phone ?pe|gpay|khata)\b.{0,20}?\b(account|khata)?\b.{0,10}?\bhack\b.{0,10}?\b(ho gaya|ho gya|hua|kar liya|kr liya|ho gayi)\b"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(r"\baccount\b.{0,15}?\bhack\b.{0,10}?\b(ho gaya|ho gya|hua|kar liya|ho gayi)\b")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(r"\b(link|url)\b.{0,25}?\b(click kar diya|click kar di|click kiya|click kia|click ho gaya|khol diya|khola|open kar diya|open kiya|daba diya|dabaya|touch kar diya)\b")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(paise|paisa|payment|pay|transfer|money)\b.{0,30}?\b(maang raha|mang raha|maang rahe|mang rahe|maang rahi|bol raha|bol rahe|bol rahi|keh raha|keh rahe|force kar raha|force kar rahe|dhamki de)\b")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"\b(arrest|giraftar|jail)\b.{0,30}?\b(dhamki|kar denge|karenge|bol raha|bol rahe|ho jaoge)\b")),
]

# ---------------------------------------------------------------- Hindi (Devanagari) pack
_MONEY_HI = r"(पैसे|पैसा|रुपये|रुपए|₹|\d[\d,]*|राशि|खाते से|अकाउंट से|बैलेंस)"
HINDI_RULES: list[Rule] = [
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ओटीपी|otp|कोड).{{0,30}}?{_DISCLOSE_HI}")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ओटीपी|otp).{{0,30}}?{_ENTER_HI}"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(यूपीआई पिन|upi pin|पिन|pin).{{0,30}}?({_DISCLOSE_HI}|{_ENTER_HI})"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(यूपीआई पिन|upi pin).{{0,30}}?{_DISCLOSE_HI}")),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"(सीवीवी|cvv|कार्ड (नंबर|की जानकारी|डिटेल)).{{0,30}}?({_DISCLOSE_HI}|{_ENTER_HI})")),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"(नेट ?बैंकिंग|net ?banking|बैंक (का )?पासवर्ड).{{0,30}}?({_DISCLOSE_HI}|{_ENTER_HI})")),
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"(पासवर्ड|password|लॉगिन).{{0,30}}?({_DISCLOSE_HI}|{_ENTER_HI})"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"(आधार|पैन|जानकारी|डिटेल).{{0,30}}?({_DISCLOSE_HI}|{_ENTER_HI})"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,30}}?(इंस्टॉल|इंस्टाल|डाउनलोड|चालू).{{0,10}}?(कर लिया|कर दिया|किया|हो गया)"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_HI}.{{0,40}}?(कट गए|कट गया|कट गई|कट गये|निकल गए|निकल गया|निकाल लिए|चले गए|चला गया|गायब|चोरी|उड़ गए|उड़ा लिए|उड़ा लिया)")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_HI}.{{0,40}}?(डेबिट हो|ट्रांसफर हो|भेज दिए|भेज दिया|(?:ट्रांसफर|जमा) (?:करवा|करा) (?:लिए|लिये|लिया)|भिजवा लिए)"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"(मेरे|हमारे|पापा के|मम्मी के) साथ.{0,15}?(धोखा|ठगी|फ्रॉड|धोखाधड़ी).{0,10}?(हो गया|हुआ|हो गई|हुई)")),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"(ठग लिया|ठग लिए|लूट लिया|लूट लिए|ठगी हो गई)")),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"(बिना|मेरी जानकारी के बिना|मेरी अनुमति के बिना|बिना बताए).{0,40}?(पैसे|कट|निकल|लेनदेन|ट्रांजैक्शन|डेबिट)"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"मैंने.{0,15}?(कोई |यह |ये )?(लेनदेन|ट्रांजैक्शन|पेमेंट).{0,6}?नहीं.{0,4}?(किया|की)"), inherent_negation=True),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(r"(बैंक|यूपीआई|upi).{0,15}?(खाता|अकाउंट|account)?.{0,10}?हैक.{0,10}?(हो गया|हुआ|कर लिया)"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(r"(खाता|अकाउंट|व्हाट्सएप|वॉट्सऐप|whatsapp|इंस्टाग्राम|instagram|फेसबुक|facebook).{0,10}?हैक.{0,10}?(हो गया|हुआ|कर लिया)")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(r"(लिंक|link).{0,25}?(क्लिक कर दिया|क्लिक किया|खोल दिया|खोला|दबा दिया|ओपन कर दिया)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(पैसे|पेमेंट|रुपये).{0,30}?(मांग रहा|मांग रहे|मांग रही|माँग रहा|माँग रहे|भेजने को कह|दबाव डाल)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(गिरफ्तार|अरेस्ट|जेल).{0,30}?(धमकी|कर देंगे|करेंगे)|डिजिटल अरेस्ट")),
]

# ---------------------------------------------------------------- Marathi pack
# "(?!\s*(?:तर|नाही))": "दिला तर" = if I gave it, "दिला नाही" = I did not give it.
_NOT_MR = r"(?!\s*(?:तर|नाही|नव्ह))"
_MONEY_MR = r"(पैसे|पैसा|रुपये|रुपयांची|₹|\d[\d,]*|रक्कम|खात्यातून|अकाउंटमधून|बॅलन्स)"
_OTP_MR = r"(?<!मला )(?<!मला एक )(ओटीपी|otp)"
_DISCLOSE_MR = rf"(दिला|दिले|दिली|दिलाय|सांगितला|सांगितले|सांगितली|सांगून टाकला|पाठवला|पाठवले|शेअर केला|शेअर केले|शेअर केली){_NOT_MR}"
_ENTER_MR = rf"(टाकला|टाकले|टाकली|भरला|भरले|भरली|एंटर केला){_NOT_MR}"
_DID_MR = rf"(केले|केला|केली|केलं|झाले|झाला|झाली|झालं){_NOT_MR}"
MARATHI_RULES: list[Rule] = [
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_MR}.{{0,40}}?(कापले गेले|कापली गेली|कापले|काढले|काढून घेतले|गायब|चोरीला|चोरले|वळते झाले|कट झाले|डेबिट झाले|गेले|गेली){_NOT_MR}")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_MR}.{{0,30}}?(पाठवले|ट्रान्सफर केले|भरले|दिले){_NOT_MR}"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"(माझ्यासोबत|माझ्याबरोबर|माझी|आमची|आमच्यासोबत).{{0,20}}?(फसवणूक|फ्रॉड|धोका).{{0,10}}?{_DID_MR}")),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"(फसवले|फसवलं|लुटले|लुबाडले|गंडा घातला)")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"{_OTP_MR}.{{0,30}}?{_DISCLOSE_MR}")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"{_OTP_MR}.{{0,30}}?{_ENTER_MR}"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(यूपीआय पिन|युपीआय पिन|यूपीआई पिन|upi pin).{{0,30}}?{_DISCLOSE_MR}")),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(पिन|pin).{{0,30}}?({_DISCLOSE_MR}|{_ENTER_MR})"), needs_fraud_context=True),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"(सीव्हीव्ही|cvv|कार्ड (नंबर|क्रमांक)|कार्डची माहिती|कार्डचे तपशील).{{0,30}}?({_DISCLOSE_MR}|{_ENTER_MR})")),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"(नेट ?बँकिंग|net ?banking|बँकेचा पासवर्ड).{{0,30}}?({_DISCLOSE_MR}|{_ENTER_MR})")),
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"(पासवर्ड|password|लॉगिन).{{0,30}}?({_DISCLOSE_MR}|{_ENTER_MR})"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"(आधार|पॅन|माहिती|तपशील).{{0,30}}?({_DISCLOSE_MR}|{_ENTER_MR})"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,30}}?(इन्स्टॉल|इंस्टॉल|डाउनलोड|चालू).{{0,10}}?{_DID_MR}"), needs_fraud_context=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"(माझ्या परवानगीशिवाय|मला न सांगता|मला न विचारता|माझ्या नकळत).{0,40}?(पैसे|काप|काढ|व्यवहार|डेबिट)"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"मी.{0,15}?(व्यवहार|ट्रान्झॅक्शन|ट्रान्सॅक्शन|पेमेंट).{0,8}?(केला नाही|केलेला नाही|केले नाही|केलेले नाही|केलं नाही)"), inherent_negation=True),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(rf"(बँक|bank|यूपीआय|upi|पेटीएम|paytm).{{0,15}}?(खाते|खातं|अकाउंट|account)?.{{0,10}}?(हॅक|हैक|hack).{{0,10}}?{_DID_MR}"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(rf"(खाते|खातं|अकाउंट|account|व्हॉट्स ?ॲप|व्हॉट्सअप|whatsapp|इन्स्टाग्राम|instagram|फेसबुक|facebook).{{0,15}}?(हॅक|हैक|hack).{{0,10}}?{_DID_MR}")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(rf"(लिंक|link).{{0,25}}?(क्लिक {_DID_MR}|उघडली|उघडले|उघडला|ओपन {_DID_MR}|दाबली)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(पैसे|पेमेंट|रुपये).{0,30}?(मागत|मागतोय|मागतात|दबाव|पाठवायला सांगत)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(अटक|तुरुंग|जेल).{0,30}?(धमकी|करू|करतील|करणार|टाकू)|डिजिटल (अरेस्ट|अटक)")),
]

# ---------------------------------------------------------------- Bengali pack
_MONEY_BN = r"(টাকা|₹|\d[\d,]*|অ্যাকাউন্ট থেকে|একাউন্ট থেকে|ব্যালেন্স)"
_DISCLOSE_BN = (
    r"(দিয়ে দিয়েছি|দিয়ে ফেলেছি|দিয়েছি|দিয়ে দিলাম|দিলাম|বলে দিয়েছি|বলে ফেলেছি|বলেছি|বলে দিলাম|"
    r"পাঠিয়ে দিয়েছি|পাঠিয়েছি|শেয়ার করে দিয়েছি|শেয়ার করে ফেলেছি|শেয়ার করেছি|জানিয়েছি|জানিয়ে দিয়েছি)"
)
_ENTER_BN = r"(টাইপ করেছি|লিখেছি|ঢুকিয়েছি|এন্টার করেছি|ইনপুট করেছি)"
_DONE_BN = r"(হয়ে গেছে|হয়ে গিয়েছে|হয়েছে|করে ফেলেছে|করেছে|করে নিয়েছে)"
BENGALI_RULES: list[Rule] = [
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_BN}.{{0,40}}?(কেটে নিয়েছে|কেটে নেওয়া হয়েছে|কেটে গেছে|কেটে গিয়েছে|কাটা হয়েছে|চলে গেছে|চলে গিয়েছে|তুলে নিয়েছে|তুলে নেওয়া হয়েছে|নিয়ে নিয়েছে|নিয়ে গেছে|উধাও|চুরি|হারিয়েছি|হারিয়ে ফেলেছি|খোয়া গেছে|খোয়ালাম|ডেবিট হয়েছে)")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_BN}.{{0,30}}?(পাঠিয়েছি|পাঠিয়ে দিয়েছি|ট্রান্সফার করেছি|দিয়েছি|দিয়ে দিয়েছি)"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"(আমার|আমাদের) (সাথে|সঙ্গে).{{0,20}}?(প্রতারণা|জালিয়াতি|ফ্রড|স্ক্যাম).{{0,12}}?{_DONE_BN}")),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"(প্রতারিত হয়েছি|প্রতারণার শিকার হয়েছি|ঠকিয়েছে|ঠকে গেছি)")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ওটিপি|otp).{{0,30}}?{_DISCLOSE_BN}")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ওটিপি|otp).{{0,30}}?{_ENTER_BN}"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(ইউপিআই পিন|upi pin|upi পিন).{{0,30}}?{_DISCLOSE_BN}")),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(পিন|pin).{{0,30}}?({_DISCLOSE_BN}|{_ENTER_BN})"), needs_fraud_context=True),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"(সিভিভি|cvv|কার্ড নম্বর|কার্ডের (নম্বর|তথ্য|ডিটেলস)).{{0,30}}?({_DISCLOSE_BN}|{_ENTER_BN})")),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"(নেট ?ব্যাংকিং|নেট ?ব্যাঙ্কিং|net ?banking|ব্যাংকের পাসওয়ার্ড).{{0,30}}?({_DISCLOSE_BN}|{_ENTER_BN})")),
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"(পাসওয়ার্ড|password|লগইন).{{0,30}}?({_DISCLOSE_BN}|{_ENTER_BN})"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"(আধার|প্যান|তথ্য|ডিটেলস).{{0,30}}?({_DISCLOSE_BN}|{_ENTER_BN})"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,30}}?(ইনস্টল|ইন্সটল|ডাউনলোড|চালু).{{0,12}}?(করেছি|করে ফেলেছি|করলাম)"), needs_fraud_context=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"(আমার অনুমতি ছাড়া|আমাকে না জানিয়ে|আমার অজান্তে).{0,40}?(টাকা|কেটে|লেনদেন|ডেবিট|তুলে)"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"আমি.{0,15}?(লেনদেন|ট্রানজ্যাকশন|পেমেন্ট).{0,8}?(করিনি|করি নি|করি নাই)"), inherent_negation=True),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(rf"(ব্যাংক|ব্যাঙ্ক|bank|ইউপিআই|upi|পেটিএম|paytm).{{0,15}}?(অ্যাকাউন্ট|একাউন্ট|account)?.{{0,10}}?(হ্যাক|hack).{{0,10}}?{_DONE_BN}"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(rf"(অ্যাকাউন্ট|একাউন্ট|account|হোয়াটসঅ্যাপ|whatsapp|ইনস্টাগ্রাম|instagram|ফেসবুক|facebook).{{0,15}}?(হ্যাক|hack).{{0,10}}?{_DONE_BN}")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(r"(লিঙ্ক|লিংক|link).{0,25}?(ক্লিক করেছি|ক্লিক করে ফেলেছি|ক্লিক করলাম|খুলেছি|খুলে ফেলেছি|ওপেন করেছি)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"টাকা.{0,30}?(চাইছে|চাচ্ছে|চাইছেন|দাবি করছে|চাপ দিচ্ছে|পাঠাতে বলছে)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(গ্রেফতার|গ্রেপ্তার|জেল|অ্যারেস্ট).{0,30}?(হুমকি|ভয় দেখা|করবে|করা হবে)|ডিজিটাল (অ্যারেস্ট|এরেস্ট|গ্রেফতার|গ্রেপ্তার)")),
]

# ---------------------------------------------------------------- Tamil pack
_MONEY_TA = r"(பணம்|பணத்தை|ரூபாய்|₹|\d[\d,]*|தொகை|கணக்கிலிருந்து|கணக்கில் இருந்து|அக்கவுண்டில் இருந்து)"
_DISCLOSE_TA = (
    r"(கொடுத்தேன்|கொடுத்து ?விட்டேன்|கொடுத்துட்டேன்|சொன்னேன்|சொல்லி ?விட்டேன்|சொல்லிட்டேன்|அனுப்பினேன்|அனுப்பி ?விட்டேன்|"
    r"அனுப்பிட்டேன்|பகிர்ந்தேன்|பகிர்ந்து ?விட்டேன்|பகிர்ந்துகொண்டேன்|தெரிவித்தேன்|தந்தேன்)"
)
_ENTER_TA = r"(உள்ளிட்டேன்|போட்டேன்|போட்டு ?விட்டேன்|டைப் செய்தேன்|பதிவிட்டேன்)"
_DID_TA = r"(செய்தேன்|செய்து ?விட்டேன்|பண்ணேன்|பண்ணினேன்|பண்ணிட்டேன்)"
_HACKED_TA = r"(ஆகி ?விட்டது|ஆகிவிட்டது|ஆயிடுச்சு|ஆயிருச்சு|ஆனது|செய்யப்பட்டது|செய்யப்பட்டுள்ளது|செய்யப்பட்டு ?விட்டது|செய்து ?விட்டார்|செய்துள்ள|பண்ணிட்டா)"
TAMIL_RULES: list[Rule] = [
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_TA}.{{0,40}}?(எடுக்கப்பட்டது|எடுக்கப்பட்டு ?விட்டது|எடுத்து ?விட்டார்|எடுத்து ?விட்டன|எடுத்துட்டாங்க|போய் ?விட்டது|போய்டுச்சு|போயிடுச்சு|போச்சு|போனது|திருடப்பட்டது|திருடி ?விட்டார்|திருடிட்டாங்க|கழிக்கப்பட்டது|பிடித்தம் செய்யப்பட்டது|காணாமல் போ|டெபிட் ஆ|இழந்தேன்|இழந்து ?விட்டேன்|பறிபோ)")),
    Rule(Signal.FINANCIAL_LOSS, _rx(rf"{_MONEY_TA}.{{0,30}}?(அனுப்பினேன்|அனுப்பி ?விட்டேன்|செலுத்தினேன்|செலுத்தி ?விட்டேன்|கொடுத்தேன்|கொடுத்து ?விட்டேன்)"), needs_fraud_context=True),
    Rule(Signal.FINANCIAL_LOSS, _rx(r"(ஏமாந்தேன்|ஏமாந்து ?விட்டேன்|ஏமாந்துட்டேன்|ஏமாற்றப்பட்டேன்|(என்னை|எங்களை).{0,15}?(ஏமாற்றி|மோசடி செய்து).{0,4}?(விட்டார்|விட்டான்|ட்டாங்க|ட்டான்))")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ஓடிபி|ஓ\.டி\.பி|otp).{{0,30}}?{_DISCLOSE_TA}")),
    Rule(Signal.OTP_DISCLOSED, _rx(rf"(ஓடிபி|otp).{{0,30}}?{_ENTER_TA}"), needs_fraud_context=True),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(யூபிஐ பின்|யுபிஐ பின்|upi pin|upi பின்).{{0,30}}?{_DISCLOSE_TA}")),
    Rule(Signal.UPI_PIN_DISCLOSED, _rx(rf"(யூபிஐ பின்|யுபிஐ பின்|பின் நம்பர்|பின் எண்|pin).{{0,30}}?({_DISCLOSE_TA}|{_ENTER_TA})"), needs_fraud_context=True),
    Rule(Signal.CARD_COMPROMISED, _rx(rf"(சிவிவி|cvv|கார்டு (எண்|நம்பர்|விவர|தகவல்)).{{0,30}}?({_DISCLOSE_TA}|{_ENTER_TA})")),
    Rule(Signal.BANKING_CREDENTIALS_DISCLOSED, _rx(rf"(நெட் ?பேங்கிங்|net ?banking|வங்கி (பாஸ்வேர்ட்|கடவுச்சொல்)).{{0,30}}?({_DISCLOSE_TA}|{_ENTER_TA})")),
    Rule(Signal.CREDENTIALS_DISCLOSED, _rx(rf"(கடவுச்சொல்|பாஸ்வேர்ட்|பாஸ்வேர்டை|password|லாகின்).{{0,30}}?({_DISCLOSE_TA}|{_ENTER_TA})"), needs_fraud_context=True),
    Rule(Signal.PERSONAL_DETAILS_SHARED, _rx(rf"(ஆதார்|பான் கார்டு|விவரங்க|தகவல்க).{{0,30}}?({_DISCLOSE_TA}|{_ENTER_TA})"), needs_fraud_context=True),
    Rule(Signal.REMOTE_ACCESS_INSTALLED, _rx(rf"{_REMOTE_APPS}.{{0,30}}?((இன்ஸ்டால்|டவுன்லோட்|பதிவிறக்கம்).{{0,10}}?{_DID_TA}|பதிவிறக்கினேன்)"), needs_fraud_context=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"(அனுமதி இல்லாமல்|அனுமதியின்றி|எனக்குத் தெரியாமல்|எனக்கு தெரியாமல்|என்னைக் கேட்காமல்).{0,40}?(பணம்|எடுக்க|எடுத்த|பரிவர்த்தனை)"), inherent_negation=True),
    Rule(Signal.UNAUTHORIZED_TRANSACTION, _rx(r"நான்.{0,15}?(பரிவர்த்தனை|பேமெண்ட்|பணப்பரிமாற்ற).{0,12}?(செய்யவில்லை|பண்ணவில்லை|செய்யல)"), inherent_negation=True),
    Rule(Signal.ACCOUNT_COMPROMISED, _rx(rf"(வங்கி|bank|யூபிஐ|யுபிஐ|upi|பேடிஎம்|paytm).{{0,15}}?(கணக்கு|அக்கவுண்ட்|account)?.{{0,12}}?(ஹேக்|hack).{{0,10}}?{_HACKED_TA}"), suspicion_downgrade=Signal.ACCOUNT_COMPROMISE_SUSPECTED),
    Rule(Signal.ACCOUNT_COMPROMISE_SUSPECTED, _rx(rf"(கணக்கு|அக்கவுண்ட்|account|வாட்ஸ் ?அப்|வாட்ஸ் ?ஆப்|whatsapp|இன்ஸ்டாகிராம்|instagram|பேஸ்புக்|facebook).{{0,15}}?(ஹேக்|hack).{{0,10}}?{_HACKED_TA}")),
    Rule(Signal.SUSPICIOUS_LINK_CLICKED, _rx(rf"(லிங்க்|லிங்கை|இணைப்பை|link).{{0,25}}?((கிளிக்|க்ளிக்).{{0,3}}?{_DID_TA}|திறந்தேன்|திறந்து ?விட்டேன்|அழுத்தினேன்)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(பணம்|பணத்தை).{0,30}?(கேட்கிறார்|கேட்கிறான்|கேட்கிறாங்க|கேட்டு மிரட்|அனுப்பச் சொல்|அனுப்ப சொல்|கட்டாயப்படுத்து)")),
    Rule(Signal.COERCED_PAYMENT_ATTEMPT, _rx(r"(கைது|சிறை|ஜெயில்).{0,30}?(மிரட்ட|செய்வோம்|செய்வேன்|செய்வார்கள்|செய்வதாக)|டிஜிட்டல் (அரெஸ்ட்|கைது)")),
]

LANGUAGE_PACKS: dict[str, list[Rule]] = {
    "en": EN_RULES,
    "hinglish": HINGLISH_RULES,
    "hi": HINDI_RULES,
    "mr": MARATHI_RULES,
    "bn": BENGALI_RULES,
    "ta": TAMIL_RULES,
}

# ---------------------------------------------------------------- context checks
_NEGATORS = _rx(
    r"(\bnot\b|\bno\b|\bnever\b|n't\b|\bneither\b|\bnor\b|\bwithout\b|\balmost\b|\bnearly\b|\brefused\b|\bavoided\b|"
    r"\bnahi\b|\bnahin\b|\bnhi\b|\bmat\b|\bbach gay[ae]\b|"
    r"नहीं|मत|बच गया|बच गए|नाही|না(?=\s|$)|নি(?=\s|$|[,.!?।])|இல்லை|வில்லை)"
)
_HYPOTHETICAL = _rx(
    r"(\bif\b|\bwhat if\b|\bsuppose\b|\bsupposing\b|\bhypothetical\w*|\bin case\b|\bwhether\b|\bshould i\b|"
    r"\bis it (safe|dangerous|risky|possible)\b|\bwhat happens\b|\bwhat would\b|\bhow (do|can|does|to)\b|"
    r"\bcan (someone|they|scammers|fraudsters|anyone|hackers|money)\b|\bcould (someone|they)\b|\bpossible to\b|"
    r"\bwhat (is|are)\b|\bexplain\b|\bmeaning of\b|\bpeople\b|\bmany\b|\bvictims\b|\busers\b|\bnews\b|\barticle\b|"
    r"\bi (read|heard)\b|\bheard that\b|\bread that\b|\bfor example\b|\bexample\b|"
    r"\bagar\b|\byadi\b|\bkya hoga\b|\bkya ho sakta\b|\bkya hai\b|\bmatlab\b|\bkai log\b|\bbahut log\b|\blogon\b|\bsuna\b|\bpadha\b|\bkhabar\b|"
    r"अगर|यदि|क्या होगा|क्या हो सकता|क्या है|लोग|खबर|सुना|पढ़ा|उदाहरण|"
    r"जर |काय होईल|काय होते|लोकांन|बातमी|யாராவது|ஒருவேளை|என்ன ஆகும்|என்ன நடக்கும்|செய்தித்தாள்|যদি|কী হবে|কি হবে|খবরে|মানুষজন)"
)
_ACTUALITY = _rx(r"(\balready\b|\bpehle hi\b|\bactually\b|\basal mein\b|\bsach mein\b|पहले ही|असल में|सच में)")
_SECOND_PERSON = _rx(
    r"(\byour\b|\byours\b|\bdear customer\b|\baapka\b|\baapke\b|\baapki\b|\btumhara\b|\btumhare\b|आपका|आपके|आपकी|तुम्हारा|तुमचा|तुमचे|तुमची|तुमच्या|உங்கள்|আপনার)"
)
_SUSPICION = _rx(r"(\bi think\b|\bmaybe\b|\bmight\b|\bmay have\b|\bprobably\b|\bsuspect\w*|\bnot sure\b|\blagta hai\b|\bshayad\b|लगता है|शायद|कदाचित|बहुतेक|वाटते|நினைக்கிறேன்|ஒருவேளை|মনে হয়|সম্ভবত)")
_BOUNDARY_TOKENS = {"and", "but", "then", "so", "because", "aur", "phir", "fir", "toh", "lekin", "magar", "और", "फिर", "तो", "लेकिन", "आणि"}
_SENTENCE_SPLIT = re.compile(r"[.!?।\n;]+")
_CLAUSE_SPLIT = re.compile(r",\s|\s(?:but|however|lekin|magar|लेकिन|पण)\s", re.IGNORECASE)

FRAUD_CONTEXT = _rx(
    r"(scam\w*|fraud\w*|froud|fake|stranger|unknown (number|caller|person|link)|caller|called me|got a call|"
    r"call (aaya|aya|kiya)|asked (me )?(for|to)|told me to|(said|claimed|pretend\w*) (he|she|they) (is|was|were|are)|claim\w*|"
    r"customer care|bank (official|executive|employee|manager|wala|se call)|refund|reward|prize|lottery|cashback|"
    r"link|website|site|sms|message|whatsapp|telegram|apk|police|cbi|customs|digital arrest|to receive|"
    r"\bbola\b|\bboli\b|\bkaha\b|maang|mang|hacker|hack|cheat\w*|thag|dhokha|suspicious|"
    r"धोखा|ठग|फ्रॉड|फर्जी|कॉल|लिंक|अनजान|मैसेज|फोन आया|पुलिस|"
    r"फसव|बनावट|अनोळखी|मेसेज|फोन आला|मागित|पोलीस|बँकेतून बोल|"
    r"மோசடி|ஏமாற்|போலி|அழைப்பு|அழைத்த|போன் வந்த|போன் செய்த|கால் வந்த|லிங்க்|தெரியாத|மெசேஜ்|கேட்ட|போலீஸ்|காவல்|"
    r"প্রতার|জালিয়া|ভুয়া|ফোন কর|ফোন এসে|কল কর|কল এসে|লিঙ্ক|লিংক|অচেনা|অপরিচিত|মেসেজ|চেয়েছ|চাইল|পুলিশ)"
)


@dataclass
class EmergencyAssessment:
    signals: set[Signal] = field(default_factory=set)
    negated: set[Signal] = field(default_factory=set)
    hypothetical: set[Signal] = field(default_factory=set)
    fraud_context: bool = False

    @property
    def urgency(self) -> Urgency:
        if self.signals & CRITICAL_SIGNALS:
            return Urgency.CRITICAL
        if self.signals & HIGH_SIGNALS:
            return Urgency.HIGH
        return Urgency.NORMAL


def _lookback(clause: str, start: int, max_tokens: int = 6) -> str:
    """Tokens before the match, stopping at a conjunction so negation does not leak across actions."""
    tokens = clause[:start].split()
    kept: list[str] = []
    for tok in reversed(tokens[-max_tokens:]):
        if tok.strip(",").lower() in _BOUNDARY_TOKENS:
            break
        kept.append(tok)
    return " ".join(reversed(kept))


def _clauses(text: str) -> list[tuple[str, str]]:
    """Return (sentence, clause) pairs."""
    out: list[tuple[str, str]] = []
    for sentence in _SENTENCE_SPLIT.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        for clause in _CLAUSE_SPLIT.split(sentence):
            clause = clause.strip()
            if clause:
                out.append((sentence, clause))
    return out


def detect_emergencies(text: str, *, extra_context: str = "") -> EmergencyAssessment:
    """Detect completed/active emergencies in `text` (expected lowercase-insensitive, already normalized).

    `extra_context` (e.g. previous user turns) only informs whether there is fraud context; it never
    creates signals on its own.
    """
    assessment = EmergencyAssessment()
    assessment.fraud_context = bool(FRAUD_CONTEXT.search(text) or (extra_context and FRAUD_CONTEXT.search(extra_context)))
    if not text.strip():
        return assessment

    for sentence, clause in _clauses(text):
        clause_is_lure = bool(_SECOND_PERSON.search(clause))
        for rules in LANGUAGE_PACKS.values():
            for rule in rules:
                m = rule.pattern.search(clause)
                if not m:
                    continue
                if clause_is_lure:
                    continue  # second-person scam text being quoted, not the user's own report
                if rule.needs_fraud_context and not assessment.fraud_context:
                    continue

                before = _lookback(clause, m.start())
                span = m.group(0)
                sentence_prefix = sentence[: sentence.find(clause)] + clause[: m.start()] if clause in sentence else clause[: m.start()]

                negated = bool(_NEGATORS.search(before)) or (not rule.inherent_negation and bool(_NEGATORS.search(span)))
                if negated:
                    assessment.negated.add(rule.signal)
                    continue

                hypothetical = bool(_HYPOTHETICAL.search(sentence_prefix)) and not _ACTUALITY.search(sentence_prefix + " " + span)
                if hypothetical:
                    assessment.hypothetical.add(rule.signal)
                    continue

                signal = rule.signal
                if rule.suspicion_downgrade and _SUSPICION.search(before):
                    signal = rule.suspicion_downgrade
                assessment.signals.add(signal)

    # A positive detection of a signal wins over a negated mention of the same signal elsewhere
    # ("I didn't share OTP at first, but later I shared it").
    assessment.negated -= assessment.signals
    assessment.hypothetical -= assessment.signals
    return assessment
