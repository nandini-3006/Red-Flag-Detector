"""IN SIMPLE WORDS:
One-command test for the six languages (English, Hinglish, Hindi, Marathi, Tamil, Bengali) and the voice URLs. It runs
the real API in-process on a throw-away SQLite database, Gemini switched off. The speech service is replaced by a
stand-in that returns fixed transcripts; scripts/test_speech.py tests the real models.
FLOW: temp DB -> scam / harmless message per language -> language switching -> Panic Mode per language (collection,
      corrections, draft, follow-up) -> completeness of the translations -> voice routes
Run:  .venv\\Scripts\\python scripts\\test_multilingual.py   [--verbose]"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

parser = argparse.ArgumentParser(description="Six-language and voice-route test on a temporary SQLite database.")
parser.add_argument("--verbose", action="store_true")
args = parser.parse_args()

tmp = Path(tempfile.mkdtemp(prefix="rfd-lang-test-"))
DB = tmp / "lang_test.db"
AUTO_KEY = "test-automation-key"
SUPPORT_KEY = "test-support-key"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{DB.as_posix()}",
    "APP_ENV": "development",
    "TRIAGE_ENABLED": "true",
    "AGENT3_ENABLED": "true",
    "AGENT3_DEBUG_ENDPOINT": "true",
    "AGENT3_RUN_INVESTIGATION": "true",
    "AGENT3_USE_GEMINI": "false",
    "INVESTIGATION_USE_GEMINI": "false",
    "SUPPORT_CASES_ENABLED": "true",
    "SUPPORT_API_ENABLED": "true",
    "SUPPORT_API_KEY": SUPPORT_KEY,
    "SUPPORT_SEED_DEMO_TEAMS": "true",
    "AUTOMATION_API_KEY": AUTO_KEY,
    "DB_AUTO_MIGRATE": "true",
    "INTEL_SCHEDULER_ENABLED": "false",
    "PGVECTOR_ENABLED": "false",
    "EMBEDDING_ENABLED": "false",
    "VOICE_ENABLED": "true",
    "REDIS_URL": "",
    "CELERY_BROKER_URL": "",
    "LANGGRAPH_CHECKPOINT": "memory",
    "CONVERSATION_HASH_SALT": "lang-test-salt",
    "FOLLOW_UP_FIRST_HOURS": "24",
    "FOLLOW_UP_REMINDER_HOURS": "24",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

if not args.verbose:
    import logging

    logging.disable(logging.WARNING)

from app.agents.response_agent import _language_mismatch  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.services import agent3_messages as M  # noqa: E402
from app.services.investigation_texts import localize  # noqa: E402
from app.services.language_policy import switch_request  # noqa: E402
from app.utils.input_normalizer import main_language  # noqa: E402
from app.services.gemini_service import GeminiService, GeminiUnavailableError  # noqa: E402


def _gemini_down(self, **_kw):
    raise GeminiUnavailableError("disabled by test_multilingual.py")


GeminiService.generate_structured = _gemini_down

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail and not ok else ""))

LANGS = {"en": "English", "hinglish": "Hinglish", "hi": "Hindi", "mr": "Marathi", "ta": "Tamil", "bn": "Bengali"}
SCRIPT = {"en": "", "hinglish": "", "hi": "\u0900-\u097F", "mr": "\u0900-\u097F", "ta": "\u0B80-\u0BFF", "bn": "\u0980-\u09FF"}
LINK = "http://sbi-kyc-update.xyz"
_count = 0


def new_user() -> str:
    global _count
    _count += 1
    return f"+9198220{_count:05d}"


def chat(client: TestClient, user: str, text: str, **extra) -> dict:
    d = client.post("/api/v1/agent3", json={"message": text, "user_id": user, **extra}).json()
    if args.verbose:
        print(f"    >> {text}\n    << [{d.get('detected_language')} -> {d.get('preferred_language')}] {str(d.get('reply'))[:300]}")
    return d


def in_language(text: str, lang: str) -> bool:
    """Right script, and (Hindi / Marathi share a script) the right language."""
    letters = re.findall(r"[\u0900-\u0963\u0966-\u0DFF]", text)  # without "।", which Bengali uses too
    if not SCRIPT[lang]:
        return not letters
    own = re.findall(f"[{SCRIPT[lang]}]", "".join(letters))
    return bool(own) and len(own) == len(letters) and main_language(text).value == LANGS[lang]


SCAM = {
    "en": f"Your SBI account will be blocked today. Update KYC at {LINK} or call 9876543210",
    "hinglish": f"mujhe ye message aaya hai: aapka SBI account aaj band ho jayega, KYC update karne ke liye {LINK} par click karein",
    "hi": f"मुझे यह मैसेज आया: आपका SBI खाता आज बंद हो जाएगा, KYC अपडेट करने के लिए {LINK} पर क्लिक करें",
    "mr": f"मला हा मेसेज आला आहे: तुमचे SBI खाते आज बंद होईल, KYC अपडेट करण्यासाठी {LINK} वर क्लिक करा",
    "ta": f"எனக்கு இந்த செய்தி வந்தது: உங்கள் SBI கணக்கு இன்று முடக்கப்படும், KYC புதுப்பிக்க {LINK} கிளிக் செய்யவும்",
    "bn": f"আমি এই মেসেজ পেয়েছি: আপনার SBI অ্যাকাউন্ট আজ বন্ধ হয়ে যাবে, KYC আপডেট করতে {LINK} ক্লিক করুন",
}
HARMLESS = {
    "en": "My sister is coming home for dinner tomorrow at 7", "hinglish": "kal meri behen ghar khane par aa rahi hai",
    "hi": "कल मेरी बहन घर खाने पर आ रही है", "mr": "उद्या माझी बहीण घरी जेवायला येणार आहे",
    "ta": "நாளை என் அக்கா வீட்டுக்கு சாப்பிட வருகிறாள்", "bn": "কাল আমার বোন বাড়িতে খেতে আসছে",
}
GREETING = {"en": "hello", "hinglish": "namaste", "hi": "नमस्ते", "mr": "नमस्कार", "ta": "வணக்கம்", "bn": "নমস্কার"}
SWITCH = {
    "en": "please reply in English", "hinglish": "Hinglish me baat karo", "hi": "हिंदी में बात करो",
    "mr": "मराठीत बोला", "ta": "தமிழில் பேசுங்கள்", "bn": "বাংলায় বলুন",
}
# First message, then (answer, field it must fill, text the saved value must contain).
PANIC = {
    "en": ("I lost 15000 rupees by UPI after clicking a link", [("PhonePe", "bank_or_provider", "PhonePe"), ("123456789012", "transaction_reference", "123456789012")], "15,000", "change amount to 18000", "18,000"),
    "hinglish": ("maine OTP bata diya bank wale ko aur 25000 kat gaye", [("UPI", "payment_method", "UPI"), ("HDFC", "bank_or_provider", "HDFC"), ("kal shaam", "incident_datetime", "kal shaam")], "25,000", "galti se, 18000", "18,000"),
    "hi": ("मेरे खाते से UPI से ₹15000 कट गए, मैंने लिंक पर क्लिक किया था", [("पेटीएम से", "bank_or_provider", "Paytm"), ("१२३४५६७८९०१२", "transaction_reference", "123456789012"), ("आज सुबह", "incident_datetime", "आज सुबह")], "15,000", "गलती से, 18000", "18,000"),
    "mr": ("माझ्या खात्यातून UPI ने 2 लाख 50 हजार रुपये गेले", [("एचडीएफसी", "bank_or_provider", "HDFC"), ("123456789012", "transaction_reference", "123456789012"), ("आज सकाळी", "incident_datetime", "आज सकाळी")], "2,50,000", "SBI नाही, ICICI", "ICICI"),
    "ta": ("என் கணக்கிலிருந்து UPI மூலம் 2 லட்சம் ரூபாய் போய்விட்டது", [("எஸ்பிஐ", "bank_or_provider", "SBI"), ("123456789012", "transaction_reference", "123456789012"), ("இன்று காலை", "incident_datetime", "இன்று காலை")], "2,00,000", "change amount to 18000", "18,000"),
    "bn": ("আমার অ্যাকাউন্ট থেকে UPI দিয়ে ২০০০০ টাকা চলে গেছে", [("এসবিআই", "bank_or_provider", "SBI"), ("123456789012", "transaction_reference", "123456789012"), ("আজ সকালে", "incident_datetime", "আজ সকালে")], "20,000", "change amount to 18000", "18,000"),
}


def replies(client: TestClient) -> None:
    for lang, text in SCAM.items():
        d = chat(client, new_user(), text)
        inv, reply = d.get("investigation") or {}, d["reply"]
        check(f"{lang}: language detected and saved", d["detected_language"] == d["preferred_language"] == LANGS[lang], str(d["detected_language"]))
        check(f"{lang}: scam recognised, reply in the same language", inv.get("risk_score", 0) >= 50 and in_language(reply, lang), reply[:300])
        check(f"{lang}: the link is not translated or changed", "sbi-kyc-update.xyz" in reply)
        d = chat(client, new_user(), HARMLESS[lang])
        check(f"{lang}: harmless message is no scam and no Panic Mode",
              d["action"] == "NORMAL_RESPONSE" and (d.get("investigation") or {}).get("risk_score", 0) < 30 and in_language(d["reply"], lang), str(d["reply"]))
        u = new_user()
        chat(client, u, GREETING[lang], language=lang)
        d = chat(client, u, GREETING[lang])
        check(f"{lang}: greeting answered without Agents 1 and 2", not {"run_triage", "run_investigation"} & set(d["graph_path"]), str(d["graph_path"]))


def switching(client: TestClient) -> None:
    u = new_user()
    chat(client, u, SCAM["hi"])
    for lang in ("ta", "mr", "bn", "hinglish", "en", "hi"):
        d = chat(client, u, SWITCH[lang])
        check(f"'{SWITCH[lang]}' switches to {LANGS[lang]}", d["preferred_language"] == LANGS[lang] and in_language(d["reply"], lang), d["reply"][:200])
        check("  ... and shows the last scam check again in it", "sbi-kyc-update.xyz" in d["reply"], d["reply"][:200])
    d = chat(client, u, "My brother also received a strange call about his parcel yesterday")
    check("explicit choice beats detection", d["detected_language"] == "English" and d["preferred_language"] == "Hindi")
    d = chat(client, u, "My brother also received a strange call about his parcel yesterday", language="auto")
    check("'auto' follows the messages again", d["preferred_language"] == "English", str(d["preferred_language"]))
    d = chat(client, u, "kya haal hai", language="bn")
    check("language picker", d["preferred_language"] == "Bengali" and in_language(d["reply"], "bn"), d["reply"][:150])

    u = new_user()
    chat(client, u, HARMLESS["ta"])
    for text in ("ok", "OTP", "UPI PIN", "SBI bank"):
        d = chat(client, u, text)
        check(f"'{text}' does not change Tamil", d["preferred_language"] == "Tamil", str(d["preferred_language"]))
    d = chat(client, new_user(), "मला bank मधून call आला and they asked for my account details, हे खरे आहे का?")
    check("mixed Marathi + English is Marathi", d["preferred_language"] == "Marathi", str(d["preferred_language"]))
    for text in ("The caller was speaking in Hindi and asked for my OTP", "He told me to talk in Tamil"):
        check(f"not a switch request: '{text}'", switch_request(text)[0] is None)


def panic(client: TestClient) -> None:
    for lang, (first, answers, amount, fix, fixed) in PANIC.items():
        u = new_user()
        d = chat(client, u, first)
        check(f"{lang}: Panic Mode, steps in the language, no 1930 or cybercrime.gov.in", d["action"] == "PANIC_MODE" and "🏦" in d["reply"] and "1930" not in d["reply"] and "cybercrime.gov.in" not in d["reply"] and in_language(d["reply"], lang), d["reply"][:200])
        check(f"{lang}: amount read from the first message", amount in str(d["collected"].get("amount_lost")), str(d["collected"]))
        for answer, field, value in answers:
            d = chat(client, u, answer)
            check(f"{lang}: '{answer}' saved as {field}", value in str(d["collected"].get(field)), str(d["collected"]))
        other = "ta" if lang != "ta" else "mr"
        before, pending = d["collected"], d["pending_question"]
        d = chat(client, u, SWITCH[other])
        check(f"{lang}: switching keeps the answers and the open question",
              d["collected"] == before and d["pending_question"] == pending and in_language(d["reply"], other), d["reply"][:200])
        d = chat(client, u, SWITCH[lang])
        check(f"{lang}: and back", d["collected"] == before and in_language(d["reply"], lang), d["reply"][:200])
        d = chat(client, u, fix)
        check(f"{lang}: correction '{fix}'", fixed in str(d["collected"]), str(d["collected"]))
        for _ in range(8):
            if d["workflow_status"] != "collecting":
                break
            d = chat(client, u, "skip")
        check(f"{lang}: complaint draft in the language, numbers unchanged",
              d["workflow_status"] == "awaiting_review" and fixed in d["reply"] and in_language(re.sub(r"http\S+", "", d["reply"]), lang), d["reply"][:400])
        d = chat(client, u, "CONFIRM")
        check(f"{lang}: confirmed", d["workflow_status"] == "confirmed" and in_language(d["reply"], lang), d["reply"][:200])
        client.post("/api/v1/test/followups/run-due", json={"hours_ahead": 25})
        notes = client.get("/api/v1/test/notifications", params={"user_id": u, "channel": "whatsapp"}).json()["notifications"]
        check(f"{lang}: notifications and follow-up in the language",
              {"case_created", "follow_up_due"} <= {n["event"] for n in notes} and all(in_language(n["text"], lang) for n in notes),
              str([n["text"][:80] for n in notes]))
    d = chat(client, new_user(), "माझे व्हॉट्सअॅप हॅक झाले आहे आणि मी OTP दिला")
    check("Marathi account compromise -> Panic Mode", d["action"] == "PANIC_MODE" and in_language(d["reply"], "mr"), d["reply"][:200])
    d = chat(client, new_user(), "पुलिस वाले ने वीडियो कॉल पर डिजिटल अरेस्ट बोलकर मुझसे 50000 रुपये ट्रांसफर करवा लिए")
    check("Hindi digital arrest with a loss -> Panic Mode", d["action"] == "PANIC_MODE" and "50,000" in str(d["collected"]), str(d["action"]))
    u = new_user()
    chat(client, u, PANIC["mr"][0])
    d = chat(client, u, "change amount")
    d = chat(client, u, "वीस हजार")
    check("a number written in words is asked again, never guessed", "20,000" not in str(d["collected"]) and "₹1" not in str(d["collected"].get("amount_lost")), str(d["collected"]))


def completeness() -> None:
    missing = [f"{k}/{lang}" for k, t in M._TEXTS.items() for lang in LANGS if not t.get(lang)]
    check("every Agent 3 text exists in six languages", not missing, str(missing))
    source = (ROOT / "app/agents/risk_analyzer_agent.py").read_text(encoding="utf-8")
    from app.intelligence.taxonomy import TACTIC_LABELS

    actions = source[source.index("def _actions"):]
    actions = actions[: actions.index("return", actions.index("sancharsaathi"))]
    sentences = list(TACTIC_LABELS.values()) + re.findall(r'"(Matches the [^"]+)"', source) + \
        re.findall(r'"((?:You may|Claims to be)[^"]+)"', source) + re.findall(r'"([A-Z][^"]{30,})"', actions)
    untranslated = [s for s in sentences if localize(s, "ta") == s]
    check(f"all {len(sentences)} warning signs and actions of Agent 2 are translated", len(sentences) > 35 and not untranslated, str(untranslated))
    good = {"Hindi": "बैंक कभी OTP नहीं मांगता। किसी को न बताएं।", "Marathi": "बँक कधीही OTP मागत नाही. कोणालाही सांगू नका.",
            "Tamil": "வங்கி OTP கேட்காது. 1930 அழையுங்கள்.", "Bengali": "ব্যাংক কখনও OTP চায় না। কাউকে বলবেন না।"}
    wrong = [f"{a}/{b}" for a in good for b in good if _language_mismatch(good[a], b) != (a != b)]
    check("a Gemini reply in another language or script is refused", not wrong and _language_mismatch("பணம் \u0D28\u0D37்டப்பட்டால்", "Tamil")
          and _language_mismatch("Bank kabhi OTP nahi maangta", "Hindi"), str(wrong))
    check("English texts stay as they are", localize(sentences[0], "en") == sentences[0])
    check("identifiers are never translated", "evil.xyz" in localize("Suspicious link evil.xyz: uses the .xyz domain ending", "bn"))


def voice(client: TestClient) -> None:
    import app.routes.voice as V

    heard = {"text": "", "language": "hi", "language_probability": 0.9, "confidence": 0.9, "duration_seconds": 3.0}
    real_call = V._call

    asked: list[str] = []

    def fake(_settings, path, body, _type, _lang):
        asked.append(path)
        return json.dumps(heard).encode()

    def post(path: str, user: str, text: str = "", confidence: float = 0.9, audio: bytes = b"x" * 100, spoken_in: str = "hi", sure: float = 0.95, **headers):
        heard.update(text=text, confidence=confidence, language=spoken_in, language_probability=sure)
        return client.post(f"/api/v1/voice/{path}", content=audio, headers={"Content-Type": "audio/webm;codecs=opus", "X-User-Id": user, **headers})

    V._call = fake
    try:
        for lang, text in HARMLESS.items():
            text = text.replace(" at 7", "")
            u = new_user()
            code = "hi" if lang == "hinglish" else lang
            d = post("message", u, text, spoken_in=code).json()
            if lang in ("mr", "bn"):
                check(f"voice {lang}: transcript must be checked first", not d["processed"] and in_language(d["reply"], lang) and text in d["reply"], str(d)[:300])
                continue
            check(f"voice {lang}: same pipeline, text reply in the language", d["processed"] and in_language(d["reply"], lang), str(d)[:300])
        u = new_user()
        d = chat(client, u, PANIC["hi"][0])
        r = post("message", u, "पेटीएम").json()
        check("voice answer in Panic Mode is not saved before the user checks it", not r["processed"] and "incident_details" in r["confirmation_reasons"] and "पेटीएम" in r["reply"], str(r))
        r = post("message", u, "मेरे खाते से 51000 रुपये गए", confidence=0.95).json()
        d2 = chat(client, u, "skip")
        check("a wrongly heard amount never changes the saved one", d2["collected"]["amount_lost"] == d["collected"]["amount_lost"] and not r["processed"], str(d2["collected"]))
        d3 = chat(client, u, "123456789012")
        check("typed answers continue the same incident after voice", "123456789012" in str(d3["collected"]), str(d3["collected"]))
        u = new_user()
        check("first voice note with an amount needs a check, opens no case",
              not post("message", u, "मेरे पंद्रह हजार रुपये चले गए").json()["processed"] and not chat(client, u, GREETING["hi"]).get("support_case"))
        check("unclear speech needs a check", post("transcribe", u, HARMLESS["hi"], confidence=0.3).json()["confirmation_reasons"] == ["low_confidence"])
        u = new_user()
        one = post("message", u, HARMLESS["ta"], spoken_in="ta", **{"X-Message-Id": "v-1"}).json()
        two = post("message", u, HARMLESS["ta"], spoken_in="ta", **{"X-Message-Id": "v-1"}).json()
        count = len(client.get("/api/v1/test/notifications", params={"user_id": u, "channel": "whatsapp"}).json().get("cases", []))
        check("same message_id is processed once", one["reply"] == two["reply"] and count == 0)
        d = chat(client, u, "ok")
        check("voice then text: same conversation and language", d["preferred_language"] == "Tamil")
        check("the conversation's language is the hint for the next voice note", post("transcribe", u).status_code == 200 and asked[-1] == "/transcribe?hint=ta", asked[-1])
        r = post("message", new_user(), HARMLESS["hi"], **{"X-Language": "ta"}).json()
        check("language picker works for voice", r["preferred_language"] == "Tamil" and asked[-1] == "/transcribe?language=ta", str(r)[:200])
        chat(client, u, SWITCH["bn"])
        post("transcribe", u)
        check("a language chosen by message is used for voice", asked[-1] == "/transcribe?language=bn&hint=bn", asked[-1])
        check("unsure language -> transcript must be checked", post("transcribe", new_user(), HARMLESS["hi"], sure=0.5).json()["needs_confirmation"])

        r = post("transcribe", u, "UTR 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 1, 2 है, 2 लाख 50 हजार, 25,000").json()
        check("a UTR read out digit by digit is joined, amounts are not", r["transcript"] == "UTR 123456789012 है, 2 लाख 50 हजार, 25,000", r["transcript"])
        check("empty recording refused", post("transcribe", u, audio=b"").status_code == 422)
        check("too large recording refused", post("transcribe", u, audio=b"x" * 5_000_001).status_code == 413)
        r = client.post("/api/v1/voice/transcribe", content=b"MZ", headers={"Content-Type": "application/octet-stream", "X-Language": "ta"})
        check("other file types refused, message in the chosen language", r.status_code == 415 and in_language(r.json()["detail"]["message"], "ta"), r.text)
        check("no spoken replies", client.post("/api/v1/voice/speak", json={}).status_code in (404, 405))
    finally:
        V._call = real_call
    settings = get_settings()
    url, settings.speech_service_url = settings.speech_service_url, "http://127.0.0.1:9"
    try:
        r = post("message", u, "")
        check("speech service down: clear 503, typing still works", r.status_code == 503 and "1930" not in r.text and chat(client, u, "ok")["reply"], r.text)
        check("health says unavailable", client.get("/api/v1/voice/health").json() == {"status": "unavailable"})
        settings.voice_enabled = False
        check("VOICE_ENABLED=false -> 404", client.get("/api/v1/voice/health").status_code == 404)
    finally:
        settings.speech_service_url, settings.voice_enabled = url, True


def main() -> int:
    with TestClient(app) as client:
        print("\n1. Scam, harmless and greeting messages")
        replies(client)
        print("\n2. Language switching, mixed and short messages")
        switching(client)
        print("\n3. Panic Mode")
        panic(client)
        print("\n4. Translations")
        completeness()
        print("\n5. Voice routes (speech service replaced by a stand-in)")
        voice(client)
    print(f"\nRESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    for name in FAILED:
        print("  FAILED:", name)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    code = main()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(code)
