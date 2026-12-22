"""IN SIMPLE WORDS:
All fixed reply texts Agent 3 uses that must work WITHOUT Gemini: emergency recovery steps (Panic Mode),
the one-at-a-time incident questions, human-handoff, complaint review and safe fallback replies, in English,
Hinglish, Hindi, Marathi, Tamil and Bengali.
FLOW: (language, situation) -> pick the right fixed text -> Agent 3 reply
WHAT'S INSIDE (technical, in easy words):
- lang_key(Language) -> 'en' | 'hinglish' | 'hi' | 'mr' | 'ta' | 'bn' (other languages use English for fixed texts).
  The Marathi, Tamil and Bengali texts are in indic_texts.py and are merged into the tables below.
- emergency_steps(signals, lang) -> str: recovery instructions chosen from Agent 1's signals
  (money lost, OTP/PIN shared, remote-access app, account taken over). Used by agents/incident_collector.py.
- QUESTIONS[field][lang]: the question asked for each IncidentField. Never asks for OTP / PIN / password.
- text(key, lang, **values) -> str: every other fixed message (handoff, review, cancel, verdict headers, ...;
  LangGraph milestone: evidence_noted / evidence_resume / followup_denied / followup_generic / ask_done_<kind>:
  'did you already share/pay/install?' after the user says what the scammer asked for).
- STATELESS_CHECKLIST: what to keep ready when the chat has no user id (no memory between messages).
Used by agents/incident_collector.py, agents/response_agent.py and services/agent3_service.py."""

from __future__ import annotations

from app.schemas.agent3 import IncidentField
from app.schemas.triage import Language, Signal
from app.services import indic_texts as I


_KEYS = {
    Language.HINDI.value: "hi", Language.HINGLISH.value: "hinglish", Language.MARATHI.value: "mr",
    Language.TAMIL.value: "ta", Language.BENGALI.value: "bn",
}


LANGS = ("en", "hinglish", "hi", "mr", "ta", "bn")


def lang_key(language: Language | str | None) -> str:
    value = language.value if isinstance(language, Language) else (language or "")
    return _KEYS.get(value, "en")


# ---------------------------------------------------------------- emergency steps (Panic Mode)

_STEPS = {
    "money": {
        "en": "🏦 Call your bank's official customer care (number on your card, passbook or the bank's official app) and ask them to block the card/UPI/net banking and raise a dispute for the transaction.",
        "hinglish": "🏦 Apne bank ke official customer care (card, passbook ya bank ke official app par diya number) ko call karke card/UPI/net banking block karwayein aur transaction ka dispute darj karwayein.",
        "hi": "🏦 अपने बैंक के आधिकारिक कस्टमर केयर (कार्ड, पासबुक या बैंक के आधिकारिक ऐप पर दिया नंबर) को कॉल करके कार्ड/UPI/नेट बैंकिंग ब्लॉक करवाएं और लेन-देन पर विवाद दर्ज करवाएं।",
    },
    "credentials": {
        "en": "🔒 Call your bank's official customer care now to block the card/UPI/net banking. From the bank's official app, change your UPI PIN and passwords, and check for transactions you did not make.",
        "hinglish": "🔒 Abhi bank ke official customer care ko call karke card/UPI/net banking block karwayein. Bank ke official app se UPI PIN aur password badlein, aur check karein ki koi anjaan transaction to nahi hua.",
        "hi": "🔒 अभी बैंक के आधिकारिक कस्टमर केयर को कॉल करके कार्ड/UPI/नेट बैंकिंग ब्लॉक करवाएं। बैंक के आधिकारिक ऐप से UPI PIN और पासवर्ड बदलें, और देखें कि कोई अनजान लेन-देन तो नहीं हुआ।",
    },
    "remote": {
        "en": "📵 Turn off mobile data/Wi-Fi now, then uninstall the screen-sharing app (AnyDesk, TeamViewer, QuickSupport, etc.). Change your banking passwords from a different, safe device.",
        "hinglish": "📵 Abhi mobile data/Wi-Fi band karein, phir screen-sharing app (AnyDesk, TeamViewer, QuickSupport, etc.) uninstall karein. Banking password kisi doosre safe device se badlein.",
        "hi": "📵 अभी मोबाइल डेटा/वाई-फाई बंद करें, फिर स्क्रीन-शेयरिंग ऐप (AnyDesk, TeamViewer, QuickSupport आदि) अनइंस्टॉल करें। बैंकिंग पासवर्ड किसी दूसरे सुरक्षित डिवाइस से बदलें।",
    },
    "account": {
        "en": "🔐 Recover the account through the app's official settings or help page, turn on two-step verification, and warn your contacts not to send money to anyone using your account.",
        "hinglish": "🔐 App ki official settings/help page se account wapas lein, two-step verification on karein, aur contacts ko batayein ki aapke account se koi paise maange to na bhejein.",
        "hi": "🔐 ऐप की आधिकारिक सेटिंग्स/हेल्प पेज से अकाउंट वापस लें, टू-स्टेप वेरिफिकेशन चालू करें, और अपने संपर्कों को बताएं कि आपके अकाउंट से कोई पैसे मांगे तो न भेजें।",
    },
    "common": {
        "en": "🧾 Keep screenshots, SMS and the transaction reference (UTR). Do not delete the chat.\n"
        "🚫 Never share an OTP, PIN or password with anyone, and do not pay anyone who promises to recover your money.",
        "hinglish": "🧾 Screenshots, SMS aur transaction reference (UTR) sambhal kar rakhein. Chat delete na karein.\n"
        "🚫 Kisi ko OTP, PIN ya password na batayein, aur paise wapas dilane ka vaada karne wale ko koi payment na karein.",
        "hi": "🧾 स्क्रीनशॉट, SMS और लेन-देन संदर्भ (UTR) संभाल कर रखें। चैट डिलीट न करें।\n"
        "🚫 किसी को OTP, PIN या पासवर्ड न बताएं, और पैसे वापस दिलाने का वादा करने वाले को कोई भुगतान न करें।",
    },
}
_HEAD = {
    "en": "⚠️ I'm sorry this happened. Please do these steps first:",
    "hinglish": "⚠️ Mujhe afsos hai ki aisa hua. Sabse pehle yeh karein:",
    "hi": "⚠️ हमें खेद है कि ऐसा हुआ। सबसे पहले ये कदम उठाएं:",
}

_MONEY_SIGNALS = {Signal.FINANCIAL_LOSS, Signal.UNAUTHORIZED_TRANSACTION}
_CREDENTIAL_SIGNALS = {
    Signal.OTP_DISCLOSED,
    Signal.UPI_PIN_DISCLOSED,
    Signal.CARD_COMPROMISED,
    Signal.BANKING_CREDENTIALS_DISCLOSED,
    Signal.CREDENTIALS_DISCLOSED,
}


def emergency_steps(signals: set[Signal], lang: str) -> str:
    parts = [_HEAD[lang]]
    if signals & _MONEY_SIGNALS:
        parts.append(_STEPS["money"][lang])
    if signals & _CREDENTIAL_SIGNALS and not signals & _MONEY_SIGNALS:
        parts.append(_STEPS["credentials"][lang])
    if Signal.REMOTE_ACCESS_INSTALLED in signals:
        parts.append(_STEPS["remote"][lang])
    if Signal.ACCOUNT_COMPROMISED in signals:
        parts.append(_STEPS["account"][lang])
    if len(parts) == 1:  # no specific signal: the money steps are the safe default for an urgent fraud incident
        parts.append(_STEPS["money"][lang])
    parts.append(_STEPS["common"][lang])
    return "\n".join(parts)


# ---------------------------------------------------------------- incident questions (one at a time)

QUESTIONS: dict[IncidentField, dict[str, str]] = {
    IncidentField.AMOUNT_LOST: {
        "en": "How much money was lost? (If no money was taken, reply *none*.)",
        "hinglish": "Kitne paise gaye? (Agar koi paisa nahi kata, to *none* likhein.)",
        "hi": "कितने पैसे गए? (अगर कोई पैसा नहीं कटा, तो *none* लिखें।)",
    },
    IncidentField.PAYMENT_METHOD: {
        "en": "How was the money sent or taken: UPI, debit/credit card, net banking, bank transfer (NEFT/IMPS), wallet, or something else?",
        "hinglish": "Paise kaise gaye: UPI, debit/credit card, net banking, bank transfer (NEFT/IMPS), wallet, ya kuch aur?",
        "hi": "पैसे कैसे गए: UPI, डेबिट/क्रेडिट कार्ड, नेट बैंकिंग, बैंक ट्रांसफर (NEFT/IMPS), वॉलेट, या कुछ और?",
    },
    IncidentField.BANK_OR_PROVIDER: {
        "en": "Which bank or payment app was involved (for example SBI, HDFC, PhonePe, Google Pay, Paytm)?",
        "hinglish": "Kaunsa bank ya payment app tha (jaise SBI, HDFC, PhonePe, Google Pay, Paytm)?",
        "hi": "कौन सा बैंक या पेमेंट ऐप था (जैसे SBI, HDFC, PhonePe, Google Pay, Paytm)?",
    },
    IncidentField.TRANSACTION_REFERENCE: {
        "en": "Do you have the UTR / transaction reference number? It is in the bank SMS or in the payment app's transaction details. Reply *skip* if you don't have it.",
        "hinglish": "Kya aapke paas UTR / transaction reference number hai? Yeh bank SMS ya payment app ki transaction details mein hota hai. Na ho to *skip* likhein.",
        "hi": "क्या आपके पास UTR / लेन-देन संदर्भ नंबर है? यह बैंक SMS या पेमेंट ऐप की ट्रांज़ैक्शन डिटेल में होता है। न हो तो *skip* लिखें।",
    },
    IncidentField.INCIDENT_DATETIME: {
        "en": "When did this happen? Please give the date and approximate time.",
        "hinglish": "Yeh kab hua? Date aur lagbhag time batayein.",
        "hi": "यह कब हुआ? तारीख और लगभग समय बताएं।",
    },
    IncidentField.INCIDENT_DESCRIPTION: {
        "en": "Please describe briefly what happened: who contacted you, how (call, SMS, WhatsApp, link), and what they asked you to do.",
        "hinglish": "Thoda batayein kya hua: kisne contact kiya, kaise (call, SMS, WhatsApp, link), aur unhone kya karne ko kaha.",
        "hi": "संक्षेप में बताएं क्या हुआ: किसने संपर्क किया, कैसे (कॉल, SMS, WhatsApp, लिंक), और उन्होंने क्या करने को कहा।",
    },
    IncidentField.SUSPICIOUS_IDENTIFIERS: {
        "en": "Do you have the scammer's phone number, UPI ID, website link or app name? Reply *skip* if not.",
        "hinglish": "Kya aapke paas scammer ka phone number, UPI ID, website link ya app ka naam hai? Na ho to *skip* likhein.",
        "hi": "क्या आपके पास ठग का फोन नंबर, UPI ID, वेबसाइट लिंक या ऐप का नाम है? न हो तो *skip* लिखें।",
    },
    IncidentField.CREDENTIALS_SHARED: {
        "en": "Did you share any OTP, PIN, password or card details with them? Please answer only *yes* or *no*. Do NOT send the actual codes.",
        "hinglish": "Kya aapne unhe koi OTP, PIN, password ya card details batayi? Sirf *haan* ya *nahi* likhein. Asli code bilkul na bhejein.",
        "hi": "क्या आपने उन्हें कोई OTP, PIN, पासवर्ड या कार्ड की जानकारी दी? सिर्फ *हाँ* या *नहीं* लिखें। असली कोड बिल्कुल न भेजें।",
    },
    IncidentField.RECOVERY_STEPS_TAKEN: {
        "en": "What have you already done: contacted your bank, filed a complaint? Reply *none* if nothing yet.",
        "hinglish": "Aapne ab tak kya kiya hai: bank se baat, complaint? Kuch nahi kiya to *none* likhein.",
        "hi": "आपने अब तक क्या किया है: बैंक से बात, शिकायत? कुछ नहीं किया तो *none* लिखें।",
    },
}

FIELD_LABELS: dict[IncidentField, dict[str, str]] = {
    IncidentField.AMOUNT_LOST: {"en": "Amount lost", "hinglish": "Gayi rakam", "hi": "गई राशि"},
    IncidentField.PAYMENT_METHOD: {"en": "Payment method", "hinglish": "Payment ka tareeka", "hi": "भुगतान का तरीका"},
    IncidentField.BANK_OR_PROVIDER: {"en": "Bank / payment provider", "hinglish": "Bank / payment app", "hi": "बैंक / पेमेंट ऐप"},
    IncidentField.TRANSACTION_REFERENCE: {"en": "UTR / transaction reference", "hinglish": "UTR / transaction reference", "hi": "UTR / लेन-देन संदर्भ"},
    IncidentField.INCIDENT_DATETIME: {"en": "Date and time", "hinglish": "Date aur time", "hi": "तारीख और समय"},
    IncidentField.INCIDENT_DESCRIPTION: {"en": "What happened", "hinglish": "Kya hua", "hi": "क्या हुआ"},
    IncidentField.SUSPICIOUS_IDENTIFIERS: {"en": "Scammer's numbers / IDs / links", "hinglish": "Scammer ke number / ID / link", "hi": "ठग के नंबर / ID / लिंक"},
    IncidentField.CREDENTIALS_SHARED: {"en": "OTP/PIN/password shared", "hinglish": "OTP/PIN/password share kiya", "hi": "OTP/PIN/पासवर्ड बताया"},
    IncidentField.RECOVERY_STEPS_TAKEN: {"en": "Steps already taken", "hinglish": "Ab tak uthaye kadam", "hi": "अब तक उठाए कदम"},
}

# ---------------------------------------------------------------- other fixed messages

_TEXTS: dict[str, dict[str, str]] = {
    "collect_intro": {
        "en": "To help you prepare a complaint, I'll ask a few short questions, one at a time. You can reply *skip* for anything you don't know, or *cancel* to stop.",
        "hinglish": "Complaint taiyaar karne mein madad ke liye main kuch chhote sawaal ek-ek karke poochhunga. Jo na pata ho uske liye *skip* likhein, rokne ke liye *cancel*.",
        "hi": "शिकायत तैयार करने में मदद के लिए मैं कुछ छोटे सवाल एक-एक करके पूछूंगा। जो न पता हो उसके लिए *skip* लिखें, रोकने के लिए *cancel*।",
    },
    "noted": {"en": "✅ Noted.", "hinglish": "✅ Note kar liya.", "hi": "✅ नोट कर लिया।"},
    # LangGraph milestone: new evidence during Panic Mode, and follow-ups handled without re-running Agents 1/2.
    "evidence_noted": {
        "en": "📎 I've added this to your incident report as evidence: {items}",
        "hinglish": "📎 Maine ise aapki incident report mein saboot ke roop mein jod diya: {items}",
        "hi": "📎 मैंने इसे आपकी घटना रिपोर्ट में सबूत के रूप में जोड़ दिया: {items}",
    },
    "evidence_resume": {
        "en": "Let's continue where we stopped:",
        "hinglish": "Chaliye wahin se aage badhte hain:",
        "hi": "चलिए वहीं से आगे बढ़ते हैं:",
    },
    "ask_done_otp": {
        "en": "🚫 Never share an OTP with anyone: banks, police and government offices never ask for it. Did you already share the OTP with them?",
        "hinglish": "🚫 OTP kabhi kisi ko na batayein: bank, police ya sarkari daftar kabhi OTP nahi maangte. Kya aapne unhe OTP pehle hi bata diya?",
        "hi": "🚫 OTP कभी किसी को न बताएं: बैंक, पुलिस या सरकारी दफ़्तर कभी OTP नहीं माँगते। क्या आपने उन्हें OTP पहले ही बता दिया?",
    },
    "ask_done_pin": {
        "en": "🚫 Never share your UPI PIN: you only need it to SEND money, never to receive it. Did you already share or enter your UPI PIN for them?",
        "hinglish": "🚫 UPI PIN kabhi share na karein: paise BHEJNE ke liye hi PIN lagta hai, lene ke liye kabhi nahi. Kya aapne unke kehne par UPI PIN daala ya bataya?",
        "hi": "🚫 UPI PIN कभी साझा न करें: PIN सिर्फ़ पैसे भेजने के लिए लगता है, पाने के लिए कभी नहीं। क्या आपने उनके कहने पर UPI PIN डाला या बताया?",
    },
    "ask_done_password": {
        "en": "🚫 Never share a password with anyone who contacts you. Did you already share your password with them?",
        "hinglish": "🚫 Password kabhi kisi ko na batayein. Kya aapne unhe apna password bata diya?",
        "hi": "🚫 पासवर्ड कभी किसी को न बताएं। क्या आपने उन्हें अपना पासवर्ड बता दिया?",
    },
    "ask_done_card": {
        "en": "🚫 Never share card numbers, CVV or expiry date with a caller. Did you already share your card details with them?",
        "hinglish": "🚫 Card number, CVV ya expiry kabhi caller ko na batayein. Kya aapne unhe card ki details bata di?",
        "hi": "🚫 कार्ड नंबर, CVV या एक्सपायरी कभी कॉल करने वाले को न बताएं। क्या आपने उन्हें कार्ड की जानकारी दे दी?",
    },
    "ask_done_app": {
        "en": "🚫 Don't install any app a stranger asks for: screen-sharing apps let them see your OTPs. Did you already install the app they asked for?",
        "hinglish": "🚫 Anjaan vyakti ke kehne par koi app install na karein: screen-sharing app se woh aapke OTP dekh sakte hain. Kya aapne unki batayi app install kar li?",
        "hi": "🚫 किसी अजनबी के कहने पर कोई ऐप इंस्टॉल न करें: स्क्रीन-शेयरिंग ऐप से वे आपके OTP देख सकते हैं। क्या आपने उनका बताया ऐप इंस्टॉल कर लिया?",
    },
    "ask_done_payment": {
        "en": "🚫 Don't pay any 'fee', 'fine' or 'verification amount' to a caller. Did you already pay them any money?",
        "hinglish": "🚫 Kisi caller ko koi 'fee', 'fine' ya 'verification amount' na dein. Kya aapne unhe koi paise bheje?",
        "hi": "🚫 किसी कॉल करने वाले को कोई 'फ़ीस', 'जुर्माना' या 'वेरिफ़िकेशन राशि' न दें। क्या आपने उन्हें कोई पैसे भेजे?",
    },
    "followup_denied": {
        "en": "Good, please keep it that way: never share an OTP, PIN or password, even with someone who says they are from a bank or the government. If they sent you a link, a phone number or a UPI ID, send it here and I'll check it.",
        "hinglish": "Bahut accha, aise hi rakhein: OTP, PIN ya password kabhi share na karein, chahe koi khud ko bank ya sarkar se bataye. Agar unhone koi link, phone number ya UPI ID bheja hai to yahan bhejein, main check kar dunga.",
        "hi": "बहुत अच्छा, ऐसा ही रखें: OTP, PIN या पासवर्ड कभी साझा न करें, चाहे कोई खुद को बैंक या सरकार से बताए। अगर उन्होंने कोई लिंक, फ़ोन नंबर या UPI ID भेजा है तो यहाँ भेजें, मैं जाँच करूँगा।",
    },
    "followup_generic": {
        "en": "Thanks for telling me. If you have a message, link, phone number or UPI ID from them, send it here and I'll check it.",
        "hinglish": "Batane ke liye shukriya. Agar unka koi message, link, phone number ya UPI ID hai to yahan bhejein, main check karunga.",
        "hi": "बताने के लिए धन्यवाद। अगर उनका कोई मैसेज, लिंक, फ़ोन नंबर या UPI ID है तो यहाँ भेजें, मैं जाँच करूँगा।",
    },
    "noted_as": {
        "en": "✅ Noted that as the *{label}*.",
        "hinglish": "✅ Ise *{label}* ke roop mein note kar liya.",
        "hi": "✅ इसे *{label}* के रूप में नोट कर लिया।",
    },
    "left_blank": {
        "en": "I couldn't match that answer, so I've left *{label}* blank for now. When I show the draft you can add it by typing *change {word}*.",
        "hinglish": "Yeh jawab samajh nahi aaya, isliye *{label}* abhi khaali chhoda hai. Draft dikhne par *change {word}* likhkar jod sakte hain.",
        "hi": "यह जवाब समझ नहीं आया, इसलिए *{label}* अभी खाली छोड़ा है। ड्राफ़्ट दिखने पर *change {word}* लिखकर जोड़ सकते हैं।",
    },
    "reask": {
        "en": "Sorry, I couldn't read that answer.",
        "hinglish": "Maaf kijiye, yeh jawab samajh nahi aaya.",
        "hi": "माफ़ कीजिए, यह जवाब समझ नहीं आया।",
    },
    "secret_warning": {
        "en": "⚠️ Please don't send OTPs, PINs or passwords here or to anyone. I have not stored that code.",
        "hinglish": "⚠️ Kripya OTP, PIN ya password yahan ya kisi ko na bhejein. Maine woh code save nahi kiya.",
        "hi": "⚠️ कृपया OTP, PIN या पासवर्ड यहां या किसी को न भेजें। मैंने वह कोड सेव नहीं किया।",
    },
    "review_prompt": {
        "en": "Please check this draft. Reply *CONFIRM* if it is correct, or tell me what to change (for example: *change amount*, *change date*).",
        "hinglish": "Kripya yeh draft check karein. Sahi ho to *CONFIRM* likhein, ya batayein kya badalna hai (jaise: *change amount*, *change date*).",
        "hi": "कृपया यह ड्राफ्ट जांचें। सही हो तो *CONFIRM* लिखें, या बताएं क्या बदलना है (जैसे: *change amount*, *change date*)।",
    },
    "confirmed": {
        "en": "✅ Thank you. Your complaint is registered with our support team, and we will send you updates here.",
        "hinglish": "✅ Dhanyavaad. Aapki complaint hamari support team ke paas register ho gayi hai, aur hum aapko yahin updates bhejenge.",
        "hi": "✅ धन्यवाद। आपकी शिकायत हमारी सपोर्ट टीम के पास दर्ज हो गई है, और हम आपको यहीं अपडेट भेजेंगे।",
    },
    "cancelled": {
        "en": "Okay, I've stopped collecting details. If money was lost, please still call your bank as soon as possible.",
        "hinglish": "Theek hai, maine details lena band kar diya. Agar paise gaye hain to jaldi se jaldi apne bank ko call zaroor karein.",
        "hi": "ठीक है, मैंने जानकारी लेना बंद कर दिया। अगर पैसे गए हैं तो जल्द से जल्द अपने बैंक को कॉल ज़रूर करें।",
    },
    "handoff": {
        "en": "🙋 I've noted that you want to talk to a person, and saved this conversation for our support team. Live human support is not available in this chat yet.",
        "hinglish": "🙋 Maine note kar liya ki aap kisi insaan se baat karna chahte hain, aur yeh baatcheet support team ke liye save kar di hai. Abhi is chat mein live human support uplabdh nahi hai.",
        "hi": "🙋 मैंने नोट कर लिया कि आप किसी इंसान से बात करना चाहते हैं, और यह बातचीत सपोर्ट टीम के लिए सेव कर दी है। अभी इस चैट में लाइव मानवीय सहायता उपलब्ध नहीं है।",
    },
    "handoff_case": {
        "en": "🙋 I've passed your conversation to our support team as case *{ref}*. They may not reply in this chat right away.",
        "hinglish": "🙋 Maine aapki baatcheet support team ko case *{ref}* ke roop mein bhej di hai. Ho sakta hai woh turant is chat mein jawab na dein.",
        "hi": "🙋 मैंने आपकी बातचीत सपोर्ट टीम को केस *{ref}* के रूप में भेज दी है। हो सकता है वे तुरंत इस चैट में जवाब न दें।",
    },
    "followup_ok": {
        "en": "😊 Thank you for letting us know. I've added this to your case. If anything changes, just message here.",
        "hinglish": "😊 Batane ke liye shukriya. Maine ye aapke case mein jod diya hai. Kuch bhi badle to yahin message karein.",
        "hi": "😊 बताने के लिए धन्यवाद। मैंने यह आपके केस में जोड़ दिया है। कुछ भी बदले तो यहीं मैसेज करें।",
    },
    "followup_help": {
        "en": "🙋 I've passed this to the support team handling your case. They will get back to you here.",
        "hinglish": "🙋 Maine ye aapka case dekh rahi support team ko bhej diya hai. Woh yahin aapse sampark karenge.",
        "hi": "🙋 मैंने यह आपका केस देख रही सपोर्ट टीम को भेज दिया है। वे यहीं आपसे संपर्क करेंगे।",
    },
    "followup_opt_out": {
        "en": "🔕 Okay, we will stop follow-up messages for this case. You can still message here any time.",
        "hinglish": "🔕 Theek hai, is case ke follow-up messages band kar diye. Aap kabhi bhi yahan message kar sakte hain.",
        "hi": "🔕 ठीक है, इस केस के फ़ॉलो-अप मैसेज बंद कर दिए। आप कभी भी यहाँ मैसेज कर सकते हैं।",
    },
    "corrected": {
        "en": "✅ Updated the *{label}* to *{value}*.",
        "hinglish": "✅ *{label}* badal kar *{value}* kar diya.",
        "hi": "✅ *{label}* बदलकर *{value}* कर दिया।",
    },
    "case_link": {
        "en": "🔗 View your case: {url}",
        "hinglish": "🔗 Apna case yahan dekhein: {url}",
        "hi": "🔗 अपना केस यहाँ देखें: {url}",
    },
    "case_status": {
        "en": "📁 Your case is open with our support team.",
        "hinglish": "📁 Aapka case hamari support team ke paas khula hai.",
        "hi": "📁 आपका केस हमारी सपोर्ट टीम के पास खुला है।",
    },
    "case_note": {
        "en": "📁 Your support case reference: *{ref}*",
        "hinglish": "📁 Aapka support case reference: *{ref}*",
        "hi": "📁 आपका सपोर्ट केस संदर्भ: *{ref}*",
    },
    "handoff_resume": {
        "en": "Your incident details so far are saved. Reply *continue* to keep preparing the complaint.",
        "hinglish": "Aapki ab tak ki details save hain. Complaint taiyaar karte rehne ke liye *continue* likhein.",
        "hi": "आपकी अब तक की जानकारी सेव है। शिकायत तैयार करते रहने के लिए *continue* लिखें।",
    },
    "verdict_KNOWN_SCAM": {
        "en": "🚩 *This matches a known scam pattern* (risk {risk}/100).",
        "hinglish": "🚩 *Yeh ek jaana-pehchana scam pattern hai* (risk {risk}/100).",
        "hi": "🚩 *यह एक जाना-पहचाना स्कैम पैटर्न है* (जोखिम {risk}/100)।",
    },
    "verdict_SUSPICIOUS": {
        "en": "⚠️ *This message looks suspicious* (risk {risk}/100).",
        "hinglish": "⚠️ *Yeh message sandigdh lagta hai* (risk {risk}/100).",
        "hi": "⚠️ *यह संदेश संदिग्ध लगता है* (जोखिम {risk}/100)।",
    },
    "verdict_SAFE": {
        "en": "ℹ️ I found no warning signs and no matching scam reports for this message. That does not guarantee it is genuine, so verify through official channels before paying or sharing details.",
        "hinglish": "ℹ️ Is message mein mujhe koi warning sign ya milti-julti scam report nahi mili. Iska matlab yeh pakka nahi ki yeh asli hai, isliye payment ya details dene se pehle official channel se confirm karein.",
        "hi": "ℹ️ इस संदेश में मुझे कोई चेतावनी संकेत या मिलती-जुलती स्कैम रिपोर्ट नहीं मिली। इसका मतलब यह पक्का नहीं कि यह असली है, इसलिए भुगतान या जानकारी देने से पहले आधिकारिक माध्यम से पुष्टि करें।",
    },
    "why": {"en": "Why:", "hinglish": "Kyun:", "hi": "क्यों:"},
    "reports": {"en": "Matching official reports:", "hinglish": "Milti-julti official reports:", "hi": "मिलती-जुलती आधिकारिक रिपोर्ट:"},
    "todo": {"en": "What to do:", "hinglish": "Kya karein:", "hi": "क्या करें:"},
    "check_failed": {
        "en": "I couldn't complete the check right now. Until you can verify it: don't click its links, don't share OTPs or PINs, and don't pay anyone because of it.",
        "hinglish": "Abhi main check poora nahi kar paya. Jab tak confirm na ho: iske link par click na karein, OTP/PIN share na karein, aur iske kehne par koi payment na karein.",
        "hi": "अभी मैं जांच पूरी नहीं कर पाया। जब तक पुष्टि न हो: इसके लिंक पर क्लिक न करें, OTP/PIN साझा न करें, और इसके कहने पर कोई भुगतान न करें।",
    },
    "caution": {
        "en": "⚠️ Your account may be at risk. Don't share any OTP, PIN or password, and don't make any payment. If you entered bank or card details, contact your bank's official customer care now.",
        "hinglish": "⚠️ Aapka account risk mein ho sakta hai. Koi OTP, PIN ya password share na karein aur koi payment na karein. Agar bank ya card details daali hain to abhi bank ke official customer care se baat karein.",
        "hi": "⚠️ आपका खाता जोखिम में हो सकता है। कोई OTP, PIN या पासवर्ड न बताएं और कोई भुगतान न करें। अगर बैंक या कार्ड की जानकारी डाली है तो अभी बैंक के आधिकारिक कस्टमर केयर से बात करें।",
    },
    "stateless_note": {
        "en": "When you file the complaint, keep these ready: amount lost, bank/payment app, UTR/transaction reference, date and time, how the money was sent, the scammer's number/UPI ID/link, and screenshots.",
        "hinglish": "Complaint karte waqt yeh tayyar rakhein: gayi rakam, bank/payment app, UTR/transaction reference, date aur time, paise kaise gaye, scammer ka number/UPI ID/link, aur screenshots.",
        "hi": "शिकायत करते समय ये तैयार रखें: गई राशि, बैंक/पेमेंट ऐप, UTR/लेन-देन संदर्भ, तारीख और समय, पैसे कैसे गए, ठग का नंबर/UPI ID/लिंक, और स्क्रीनशॉट।",
    },
}


_TEXTS["language_switched"] = {
    "en": "👍 Okay, I'll reply in English from now on.",
    "hinglish": "👍 Theek hai, ab se main Hinglish mein jawab dunga.",
    "hi": "👍 ठीक है, अब से मैं हिंदी में जवाब दूँगा।",
    "mr": "👍 ठीक आहे, आतापासून मी मराठीत उत्तर देईन.",
    "ta": "👍 சரி, இனிமேல் தமிழில் பதிலளிக்கிறேன்.",
    "bn": "👍 ঠিক আছে, এখন থেকে আমি বাংলায় উত্তর দেব।",
}
_TEXTS["amount_hint"] = {
    "en": "Please write the amount in digits, for example *25000*.",
    "hinglish": "Amount numbers mein likhein, jaise *25000*.",
    "hi": "राशि अंकों में लिखें, जैसे *25000*।",
    "mr": "रक्कम आकड्यांत लिहा, उदा. *25000*.",
    "ta": "தொகையை எண்களில் எழுதுங்கள், உதாரணம்: *25000*.",
    "bn": "টাকার পরিমাণ সংখ্যায় লিখুন, যেমন *25000*।",
}

_HEAD.update(I.HEAD)
I.add_indic(_STEPS, I.STEPS)
I.add_indic(QUESTIONS, I.QUESTIONS)
I.add_indic(FIELD_LABELS, I.FIELD_LABELS)
I.add_indic(_TEXTS, I.TEXTS)


_TEXTS.update({
    "voice_confirm": {
        "en": "🎤 I heard: \"{transcript}\"\nPlease check it, especially amounts, numbers and names. Nothing is saved yet: correct it if needed and send it as text.",
        "hinglish": "🎤 Maine yeh suna: \"{transcript}\"\nKripya check karein, khaaskar raashi, number aur naam. Abhi kuch save nahi hua: zaroorat ho to theek karke text mein bhejein.",
        "hi": "🎤 मैंने यह सुना: \"{transcript}\"\nकृपया जाँच लें, ख़ासकर राशि, नंबर और नाम। अभी कुछ सेव नहीं हुआ है: ज़रूरत हो तो ठीक करके टेक्स्ट में भेजें।",
        "mr": "🎤 मी हे ऐकले: \"{transcript}\"\nकृपया तपासा, विशेषतः रक्कम, नंबर आणि नावे. अजून काहीही सेव्ह झालेले नाही: गरज असल्यास दुरुस्त करून टेक्स्टमध्ये पाठवा.",
        "ta": "🎤 நான் கேட்டது: \"{transcript}\"\nசரிபார்க்கவும், குறிப்பாகத் தொகை, எண்கள், பெயர்கள். இன்னும் எதுவும் சேமிக்கப்படவில்லை: தேவைப்பட்டால் திருத்தி உரையாக அனுப்புங்கள்.",
        "bn": "🎤 আমি শুনেছি: \"{transcript}\"\nঅনুগ্রহ করে দেখে নিন, বিশেষ করে টাকার পরিমাণ, নম্বর ও নাম। এখনও কিছু সেভ হয়নি: দরকার হলে ঠিক করে টেক্সটে পাঠান।",
    },
    "voice_unclear": {
        "en": "I couldn't hear any clear speech. Please record again, or type your message.",
        "hinglish": "Aawaaz saaf sunai nahi di. Dobara record karein, ya message type karein.",
        "hi": "आवाज़ साफ़ सुनाई नहीं दी। दोबारा रिकॉर्ड करें, या संदेश टाइप करें।",
        "mr": "आवाज स्पष्ट ऐकू आला नाही. पुन्हा रेकॉर्ड करा, किंवा मेसेज टाइप करा.",
        "ta": "பேச்சு தெளிவாகக் கேட்கவில்லை. மீண்டும் பதிவு செய்யுங்கள், அல்லது செய்தியைத் தட்டச்சு செய்யுங்கள்.",
        "bn": "কথা স্পষ্ট শোনা যায়নি। আবার রেকর্ড করুন, অথবা মেসেজ টাইপ করুন।",
    },
    "voice_unsupported": {
        "en": "This audio file can't be read. Please send a normal voice note, or type your message.",
        "hinglish": "Yeh audio file padhi nahi ja saki. Normal voice note bhejein, ya message type karein.",
        "hi": "यह ऑडियो फ़ाइल पढ़ी नहीं जा सकी। सामान्य वॉइस नोट भेजें, या संदेश टाइप करें।",
        "mr": "ही ऑडिओ फाइल वाचता आली नाही. साधी व्हॉइस नोट पाठवा, किंवा मेसेज टाइप करा.",
        "ta": "இந்த ஆடியோ கோப்பைப் படிக்க முடியவில்லை. சாதாரண குரல் பதிவை அனுப்புங்கள், அல்லது செய்தியைத் தட்டச்சு செய்யுங்கள்.",
        "bn": "এই অডিও ফাইলটি পড়া যাচ্ছে না। সাধারণ ভয়েস নোট পাঠান, অথবা মেসেজ টাইপ করুন।",
    },
    "voice_too_long": {
        "en": "This recording is too long. Please send a shorter one (under 2 minutes), or type your message.",
        "hinglish": "Yeh recording bahut lambi hai. 2 minute se chhoti bhejein, ya message type karein.",
        "hi": "यह रिकॉर्डिंग बहुत लंबी है। 2 मिनट से छोटी भेजें, या संदेश टाइप करें।",
        "mr": "हे रेकॉर्डिंग खूप मोठे आहे. 2 मिनिटांपेक्षा लहान पाठवा, किंवा मेसेज टाइप करा.",
        "ta": "இந்தப் பதிவு மிக நீளமானது. 2 நிமிடத்திற்குள் அனுப்புங்கள், அல்லது செய்தியைத் தட்டச்சு செய்யுங்கள்.",
        "bn": "এই রেকর্ডিংটি খুব লম্বা। 2 মিনিটের কম পাঠান, অথবা মেসেজ টাইপ করুন।",
    },
    "voice_unavailable": {
        "en": "Voice is not available right now. Please type your message.",
        "hinglish": "Voice abhi available nahi hai. Message type karein.",
        "hi": "वॉइस अभी उपलब्ध नहीं है। संदेश टाइप करें।",
        "mr": "व्हॉइस सध्या उपलब्ध नाही. मेसेज टाइप करा.",
        "ta": "குரல் வசதி இப்போது இல்லை. செய்தியைத் தட்டச்சு செய்யுங்கள்.",
        "bn": "ভয়েস এখন পাওয়া যাচ্ছে না। মেসেজ টাইপ করুন।",
    },
})


def has_text(key: str) -> bool:
    return key in _TEXTS


def text(key: str, lang: str, **values: object) -> str:
    template = _TEXTS[key].get(lang) or _TEXTS[key]["en"]
    return template.format(**values) if values else template
