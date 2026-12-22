"""IN SIMPLE WORDS:
Fixed, safe WhatsApp replies built only from Agent 1's result. Today Agent 3 writes the real answers; this file
is the backup used when Agent 3 is switched off (AGENT3_ENABLED=false) and the "something crashed" reply.
Agent 3's Response Agent also borrows its per-route texts as a last-resort fallback.
FLOW: TriageResult -> pick reply template for urgency / route and language -> reply text
WHAT'S INSIDE (technical, in easy words):
- build_reply(TriageResult) -> str: critical urgency -> emergency steps (call your bank, block card ...) in the user's
  language; high urgency -> caution reply; otherwise a fixed reply per route (_ROUTE_REPLIES).
  Used by routes/message.py only when AGENT3_ENABLED=false.
- route_reply(route, lang) -> str: fixed text per route (_ROUTE_REPLIES) in the six supported languages. Also used by agents/response_agent.py (fallback_body) when Agent 2 has
  no result.
- SAFE_ERROR_REPLY / safe_error_reply(message): what routes/message.py returns if anything crashes, in the language
  of the message (always tells the user to call their bank).
It never shows raw classification JSON and never claims on its own that a message is or is not a scam."""

from __future__ import annotations

import re

from app.schemas.triage import Route, TriageResult, Urgency
from app.services.agent3_messages import lang_key
from app.services.indic_texts import HEAD, STEPS, TEXTS
from app.utils.input_normalizer import detect_language, main_language

_CRITICAL = {
    "en": (
        "⚠️ This sounds urgent. Please act now:\n"
        "Call your bank's official customer care to block your card/UPI/net banking.\n"
        "Do not share any more OTPs, PINs or passwords, and do not install any app anyone asks you to."
    ),
    "hinglish": (
        "⚠️ Yeh urgent lag raha hai. Abhi yeh karein:\n"
        "Apne bank ke official customer care ko call karke card/UPI/net banking block karwayein.\n"
        "Kisi ko bhi OTP, PIN ya password na batayein."
    ),
    "hi": (
        "⚠️ यह गंभीर मामला लगता है। अभी यह करें:\n"
        "अपने बैंक के आधिकारिक कस्टमर केयर को कॉल करके कार्ड/UPI/नेट बैंकिंग ब्लॉक करवाएं।\n"
        "किसी को भी OTP, PIN या पासवर्ड न बताएं।"
    ),
}
_HIGH = {
    "en": (
        "⚠️ Your account may be at risk. Do not share any OTP, PIN or password, and do not make any payment. "
        "If you entered bank or card details, contact your bank's official customer care now."
    ),
    "hinglish": (
        "⚠️ Aapka account risk mein ho sakta hai. Koi OTP, PIN ya password share na karein aur koi payment na karein. "
        "Agar bank ya card details daali hain to abhi bank ke official customer care se baat karein."
    ),
    "hi": (
        "⚠️ आपका खाता जोखिम में हो सकता है। कोई OTP, PIN या पासवर्ड न बताएं और कोई भुगतान न करें। "
        "अगर बैंक या कार्ड की जानकारी डाली है तो अभी बैंक के आधिकारिक कस्टमर केयर से बात करें।"
    ),
}
# Emergency and caution texts for Marathi, Tamil and Bengali reuse the Panic Mode texts (indic_texts.py).
for _lang in ("mr", "ta", "bn"):
    _CRITICAL[_lang] = "\n".join((HEAD[_lang], STEPS["money"][_lang], STEPS["common"][_lang]))
    _HIGH[_lang] = TEXTS["caution"][_lang]

_ROUTE_REPLIES: dict[Route, dict[str, str]] = {
    Route.AGENT_2_INVESTIGATION: {
        "en": "Thanks, I've received the message for checking. Detailed scam analysis is coming soon. "
        "Until then: don't click its links, don't share OTPs or PINs, and don't pay anyone based on it.",
        "hinglish": "Shukriya, message check ke liye mil gaya. Tab tak: iske link par click na karein, OTP ya PIN share na karein, "
        "aur iske kehne par kisi ko paise na dein.",
        "hi": "धन्यवाद, संदेश जाँच के लिए मिल गया। तब तक: इसके लिंक पर क्लिक न करें, OTP या PIN साझा न करें, और इसके कहने पर किसी को पैसे न दें।",
        "mr": "धन्यवाद, मेसेज तपासणीसाठी मिळाला. तोपर्यंत: त्यातील लिंकवर क्लिक करू नका, OTP किंवा PIN शेअर करू नका, आणि त्याच्या सांगण्यावरून पैसे देऊ नका.",
        "ta": "நன்றி, சரிபார்க்கச் செய்தி கிடைத்தது. அதுவரை: அதில் உள்ள லிங்கைக் கிளிக் செய்ய வேண்டாம், OTP அல்லது PIN பகிர வேண்டாம், அதன்படி யாருக்கும் பணம் கொடுக்க வேண்டாம்.",
        "bn": "ধন্যবাদ, যাচাইয়ের জন্য মেসেজটি পেয়েছি। ততক্ষণ: এর লিঙ্কে ক্লিক করবেন না, OTP বা PIN শেয়ার করবেন না, আর এর কথায় কাউকে টাকা দেবেন না।",
    },
    Route.INFO_RESPONSE: {
        "en": "Thanks for your question. Detailed answers are coming soon. "
        "Quick tip: banks and government agencies never ask for your OTP, UPI PIN or password.",
        "hinglish": "Sawaal ke liye shukriya. Yaad rakhein: bank ya sarkari daftar kabhi OTP, UPI PIN ya password nahi maangte.",
        "hi": "सवाल के लिए धन्यवाद। याद रखें: बैंक या सरकारी दफ़्तर कभी OTP, UPI PIN या पासवर्ड नहीं मांगते।",
        "mr": "प्रश्नाबद्दल धन्यवाद. लक्षात ठेवा: बँक किंवा सरकारी कार्यालय कधीही OTP, UPI PIN किंवा पासवर्ड मागत नाही.",
        "ta": "உங்கள் கேள்விக்கு நன்றி. நினைவில் கொள்ளுங்கள்: வங்கியோ அரசு அலுவலகமோ OTP, UPI PIN அல்லது பாஸ்வேர்டை ஒருபோதும் கேட்காது.",
        "bn": "প্রশ্নের জন্য ধন্যবাদ। মনে রাখবেন: ব্যাংক বা সরকারি অফিস কখনও OTP, UPI PIN বা পাসওয়ার্ড চায় না।",
    },
    Route.TRUSTED_INFO_RESPONSE: {
        "en": "For official help, contact your bank's official customer care using the number on your card, passbook or the bank's official app.",
        "hinglish": "Official madad ke liye apne bank ke official customer care se sampark karein (card, passbook ya bank ke official app par diya number).",
        "hi": "आधिकारिक मदद के लिए अपने बैंक के आधिकारिक कस्टमर केयर से संपर्क करें (कार्ड, पासबुक या बैंक के आधिकारिक ऐप पर दिया नंबर)।",
        "mr": "अधिकृत मदतीसाठी तुमच्या बँकेच्या अधिकृत कस्टमर केअरशी संपर्क करा (कार्ड, पासबुक किंवा बँकेच्या अधिकृत ॲपवरील नंबर).",
        "ta": "அதிகாரப்பூர்வ உதவிக்கு, உங்கள் வங்கியின் அதிகாரப்பூர்வ வாடிக்கையாளர் சேவையைத் தொடர்புகொள்ளுங்கள் (கார்டு, பாஸ்புக் அல்லது வங்கியின் அதிகாரப்பூர்வ ஆப்பில் உள்ள எண்).",
        "bn": "অফিসিয়াল সাহায্যের জন্য আপনার ব্যাংকের অফিসিয়াল কাস্টমার কেয়ারে যোগাযোগ করুন (কার্ড, পাসবুক বা ব্যাংকের অফিসিয়াল অ্যাপে দেওয়া নম্বর)।",
    },
    Route.CHITCHAT_RESPONSE: {
        "en": "Hello! I'm Red Flag Detector. Paste a suspicious message and I'll help you check it.",
        "hinglish": "Namaste! Main Red Flag Detector hoon. Koi bhi shak wala message yahan paste karein, main check karne mein madad karunga.",
        "hi": "नमस्ते! मैं Red Flag Detector हूँ। कोई भी संदिग्ध संदेश यहाँ पेस्ट करें, मैं जाँचने में मदद करूँगा।",
        "mr": "नमस्कार! मी Red Flag Detector आहे. संशयास्पद मेसेज इथे पेस्ट करा, मी तपासण्यात मदत करेन.",
        "ta": "வணக்கம்! நான் Red Flag Detector. சந்தேகமான செய்தியை இங்கே ஒட்டுங்கள், சரிபார்க்க உதவுகிறேன்.",
        "bn": "নমস্কার! আমি Red Flag Detector। সন্দেহজনক মেসেজ এখানে পেস্ট করুন, আমি যাচাই করতে সাহায্য করব।",
    },
    Route.CLARIFICATION: {
        "en": "Could you tell me a bit more? You can paste the suspicious message you received, "
        "or tell me if you lost money or shared an OTP/PIN.",
        "hinglish": "Thoda aur batayenge? Jo shak wala message aaya hai use yahan paste karein, ya batayein ki paise gaye hain ya OTP/PIN share hua hai.",
        "hi": "क्या आप थोड़ा और बता सकते हैं? जो संदिग्ध संदेश आया है उसे यहाँ पेस्ट करें, या बताएं कि पैसे गए हैं या OTP/PIN बता दिया है।",
        "mr": "थोडे अधिक सांगाल का? आलेला संशयास्पद मेसेज इथे पेस्ट करा, किंवा पैसे गेले आहेत का किंवा OTP/PIN दिला आहे का ते सांगा.",
        "ta": "இன்னும் கொஞ்சம் சொல்ல முடியுமா? உங்களுக்கு வந்த சந்தேகமான செய்தியை இங்கே ஒட்டுங்கள், அல்லது பணம் போனதா, OTP/PIN பகிர்ந்தீர்களா என்று சொல்லுங்கள்.",
        "bn": "আর একটু বলবেন? যে সন্দেহজনক মেসেজ পেয়েছেন তা এখানে পেস্ট করুন, অথবা বলুন টাকা গেছে কি না বা OTP/PIN দিয়েছেন কি না।",
    },
}

SAFE_ERROR_REPLY = (
    "Sorry, I couldn't process that right now. If you have lost money or shared an OTP/PIN, "
    "call your bank immediately."
)
_ERROR = {
    "en": SAFE_ERROR_REPLY,
    "hinglish": "Maaf kijiye, abhi yeh process nahi ho paya. Agar paise gaye hain ya OTP/PIN share hua hai, to turant apne bank ko call karein.",
    "hi": "माफ़ कीजिए, अभी यह प्रोसेस नहीं हो पाया। अगर पैसे गए हैं या OTP/PIN बता दिया है, तो तुरंत अपने बैंक को कॉल करें।",
    "mr": "माफ करा, आत्ता यावर प्रक्रिया करता आली नाही. पैसे गेले असतील किंवा OTP/PIN दिला असेल, तर लगेच तुमच्या बँकेला कॉल करा.",
    "ta": "மன்னிக்கவும், இப்போது இதைச் செயல்படுத்த முடியவில்லை. பணம் போயிருந்தால் அல்லது OTP/PIN பகிர்ந்திருந்தால், உடனே உங்கள் வங்கியை அழையுங்கள்.",
    "bn": "দুঃখিত, এখন এটি প্রসেস করা গেল না। টাকা গিয়ে থাকলে বা OTP/PIN দিয়ে থাকলে এখনই আপনার ব্যাংকে কল করুন।",
}


def route_reply(route: Route, lang: str) -> str:
    texts = _ROUTE_REPLIES.get(route) or _ROUTE_REPLIES[Route.CLARIFICATION]
    return texts.get(lang) or texts["en"]


def safe_error_reply(message: str) -> str:
    """The "something crashed" reply in the language of the message (no database, no Gemini)."""
    return _ERROR[lang_key(main_language(message) if re.search(r"[\u0900-\u0DFF]", message) else detect_language(message))]


def build_reply(result: TriageResult) -> str:
    lang = lang_key(result.language)
    if result.urgency == Urgency.CRITICAL:
        return _CRITICAL[lang]
    if result.urgency == Urgency.HIGH:
        return _HIGH[lang]
    return route_reply(result.route, lang)
