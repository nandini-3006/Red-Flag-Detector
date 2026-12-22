"""IN SIMPLE WORDS:
One-command test of what Kipps does: it calls the gateway, POST /api/v1/kipps, with the X-Api-Key header and needs an answer
within 10 seconds. Runs in-process on a throw-away database; Gemini is replaced by one that hangs for 20 s.
CHECKS: password, no other routes, reply time with a slow Gemini, phone numbers, memory, repeats, voice text, long
replies, support cases.
Run:  .venv\\Scripts\\python scripts\\test_kipps.py   [--verbose]"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

parser = argparse.ArgumentParser(description="Kipps connection test on a temporary SQLite database.")
parser.add_argument("--verbose", action="store_true")
args = parser.parse_args()

tmp = Path(tempfile.mkdtemp(prefix="rfd-kipps-test-"))
DB = tmp / "kipps_test.db"
AUTO_KEY = "test-automation-key"
SUPPORT_KEY = "test-support-key"
KEY = "test-message-key-123"
os.environ.update({
    "DATABASE_URL": f"sqlite:///{DB.as_posix()}",
    "APP_ENV": "development",
    "TRIAGE_ENABLED": "true",
    "AGENT3_ENABLED": "true",
    "AGENT3_DEBUG_ENDPOINT": "true",
    "AGENT3_RUN_INVESTIGATION": "true",
    "AGENT3_USE_GEMINI": "true",
    "INVESTIGATION_USE_GEMINI": "true",
    "SUPPORT_CASES_ENABLED": "true",
    "SUPPORT_API_ENABLED": "true",
    "SUPPORT_API_KEY": SUPPORT_KEY,
    "SUPPORT_SEED_DEMO_TEAMS": "true",
    "AUTOMATION_API_KEY": AUTO_KEY,
    "DB_AUTO_MIGRATE": "true",
    "INTEL_SCHEDULER_ENABLED": "false",
    "PGVECTOR_ENABLED": "false",
    "EMBEDDING_ENABLED": "false",
    "GEMINI_API_KEY": "not-a-real-key",
    "GEMINI_MODEL": "none",
    "MESSAGE_API_KEY": KEY,
    "MESSAGE_GEMINI_SECONDS": "0",  # the gateway default (7.5 s)
    "REDIS_URL": "",
    "CELERY_BROKER_URL": "",
    "LANGGRAPH_CHECKPOINT": "memory",
    "CONVERSATION_HASH_SALT": "kipps-test-salt",
    "FOLLOW_UP_FIRST_HOURS": "24",
    "FOLLOW_UP_REMINDER_HOURS": "24",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.kipps_gateway import app, phone_user_id, split_reply  # noqa: E402

if not args.verbose:
    import logging

    logging.disable(logging.WARNING)

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail and not ok else ""))


from types import SimpleNamespace  # noqa: E402

from app.services.gemini_service import GeminiService  # noqa: E402

GeminiService._get_client = lambda self: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_k: time.sleep(20)))


PANIC = "मेरे खाते से UPI से ₹15000 कट गए"


def main() -> int:
    check("the gateway has no other routes", {r.path for r in app.routes} == {"/health", "/api/v1/kipps"})
    with TestClient(app) as client:
        def kipps(message: str | None, key: str | None = KEY, **extra):
            started = time.monotonic()
            r = client.post("/api/v1/kipps", json={"message": message, **extra}, headers={"X-Api-Key": key} if key else {})
            if args.verbose:
                print(f"    >> {message}\n    << {time.monotonic() - started:.1f} s {r.text[:200]}")
            return r, time.monotonic() - started

        def reply(message: str | None, **extra) -> str:
            return kipps(message, **extra)[0].json()["reply"]

        print("\n1. Password and closed doors")
        check("no key -> 401", kipps("hello", key=None)[0].status_code == 401)
        check("wrong key -> 401", kipps("hello", key="wrong")[0].status_code == 401)
        r, _ = kipps("hello", user_id="+919800000001")
        check("right key -> reply, remembered", r.status_code == 200 and r.json()["reply"] and r.json()["remembered"] is True, r.text)
        os.environ["MESSAGE_API_KEY"] = ""
        get_settings.cache_clear()
        check("no password set -> no header needed", kipps("hello", key=None)[0].status_code == 200)
        os.environ["MESSAGE_API_KEY"] = KEY
        get_settings.cache_clear()
        for path in ("/docs", "/openapi.json", "/api/v1/message", "/api/v1/agent3", "/api/v1/support/cases", "/health/details"):
            check(f"{path} -> 404", client.get(path).status_code == 404 and client.post(path, json={}).status_code == 404)

        print("\n2. Reply time while Gemini hangs")
        r, seconds = kipps("Your SBI account will be blocked today, update KYC at http://sbi-kyc-update.xyz", user_id="+919800000002")
        check(f"scam check answered in {seconds:.1f} s (limit 10)", seconds < 9.5 and "sbi-kyc-update.xyz" in r.json()["reply"], r.text[:200])
        r, seconds = kipps(PANIC, user_id="+919800000003")
        check(f"Panic Mode answered in {seconds:.1f} s (limit 10)", seconds < 9.5 and "🏦" in r.json()["reply"] and "1930" not in r.json()["reply"], r.text[:200])

        os.environ["MESSAGE_GEMINI_SECONDS"] = "0.5"  # the time limit is checked above; the rest need not wait for it
        get_settings.cache_clear()
        print("\n3. Phone number = user id")
        check("same number written as 91...: the next Panic question", "UTR" in reply("SBI", user_id="919800000003"))
        check("another number: not that conversation", "UTR" not in reply("SBI", user_id="+919800000004"))
        for value, expected in {"+91 98000-00001": "+919800000001", "9800000001": "+919800000001", 919800000001: "+919800000001",
                                "+14155550123": "+14155550123", "Rahul": None, "{{phone_number}}": None, "": None, "12345": None}.items():
            check(f"phone {value!r} -> {expected}", phone_user_id(value) == expected, str(phone_user_id(value)))
        r, _ = kipps(PANIC, user_id="{{phone}}", message_id="{{message_id}}")
        check("number not filled in -> still answers, remembered=false", "🏦" in r.json()["reply"] and r.json()["remembered"] is False)
        check("... and is never shared between users", "UTR" not in reply("SBI", user_id="{{phone}}", message_id="{{message_id}}"))
        a = kipps("hello", user_id="+919800000005", message_id="m1")[0].json()
        check("a repeat with the same message_id gets the same reply", a == kipps("hello", user_id="+919800000005", message_id="m1")[0].json())

        print("\n4. Voice text, empty and long messages")
        text = reply("[Voice note transcript] " + PANIC, user_id="+919800000006")
        check("voice text: shows what was heard and starts Panic Mode", text.startswith("🎤") and "15000" in text and "Voice note" not in text and "🏦" in text, text[:200])
        check("voice text continues with typed text", "UTR" in reply("SBI", user_id="+919800000006"))
        text = reply("[Voice note transcript]: my OTP is 482913 and it was shared", user_id="+919800000007")
        check("an OTP said aloud is not repeated", "482913" not in text, text[:200])
        for empty in (None, "", "[Voice note transcript]", "{{message}}"):
            check(f"message {empty!r} -> asks for text", "text" in reply(empty, user_id="+919800000008"))
        first, second = split_reply("word " * 1200)
        check("a long reply is split into two WhatsApp messages", len(first) <= 4096 and 0 < len(second) <= 4096 and split_reply("hi") == ("hi", ""))

        print("\n5. Session id")
        from app.services.agent3_service import get_agent3_service

        def saved(session_id: str):
            return get_agent3_service().peek(None, session_id, "whatsapp")

        first = kipps(PANIC)[0].json()
        a = first["session_id"]
        check("no session id -> a new UUID in the answer", uuid.UUID(a).version == 4 and list(first) == ["reply", "reply_2", "remembered", "session_id", "rfd_contact"])
        r = kipps("SBI", session_id=a)[0].json()
        check("same session id: next Panic question, same id back", "UTR" in r["reply"] and r["session_id"] == a, str(r))
        details = " ".join(str(f.value) for f in saved(a).collected.values()).replace(",", "")
        from app.kipps_gateway import contact_code
        from app.services.conversation_store import conversation_identity
        key = conversation_identity(get_settings(), None, a, "whatsapp")[0]
        check("rfd_contact: stable, and computable from the stored conversation", r["rfd_contact"] == first["rfd_contact"] == contact_code(get_settings(), key))
        check("collected details are kept", "15000" in details and ("SBI" in details or "State Bank" in details), details)
        b = kipps("Your SBI account will be blocked today, update KYC at http://sbi-kyc-update.xyz", session_id="")[0].json()["session_id"]
        verdict = (saved(b).last_investigation or {}).get("verdict")
        check("empty session id -> another UUID", b != a)
        check("another user: another rfd_contact", kipps("hi", session_id=b)[0].json()["rfd_contact"] != first["rfd_contact"])
        check("rfd_contact cannot be used as a session id", kipps("SBI", session_id=first["rfd_contact"])[0].json()["session_id"] != a)
        check("two sessions are isolated", not saved(b).collected and saved(b).workflow is None and saved(a).workflow == "incident_collection")
        kipps("thanks", session_id=b)
        check("investigation result is kept", verdict and (saved(b).last_investigation or {}).get("verdict") == verdict, str(verdict))
        for bad in ("{{session_id}}", "abc", "' OR 1=1 --", 12, ["x"], str(uuid.UUID(int=0)), str(uuid.uuid4())):
            r = kipps("SBI", session_id=bad)[0]
            check(f"session id {str(bad)[:18]!r} -> safe new session", r.status_code == 200 and r.json()["session_id"] not in (a, b, bad) and "UTR" not in r.json()["reply"], r.text[:200])
        unknown = str(uuid.uuid4())
        check("the same unknown id is never shared", kipps("hi", session_id=unknown)[0].json()["session_id"] != kipps("hi", session_id=unknown)[0].json()["session_id"])
        check("a photo keeps the session", kipps("", session_id=a)[0].json()["session_id"] == a)
        by_phone = kipps("SBI", user_id="+919800000003")[0].json()["session_id"]
        check("phone callers: their session id opens the same conversation", saved(by_phone).workflow == "incident_collection" and by_phone == kipps("skip", user_id="9800000003", session_id=by_phone)[0].json()["session_id"])

        print("\n6. Case for the dashboard")
        from sqlalchemy import select
        from app.db.models import Conversation, SupportCase
        from app.db.session import get_database
        with get_database(get_settings()).session() as session:
            cases = session.scalars(select(SupportCase)).all()
            channels = set(session.scalars(select(Conversation.channel)).all())
        check("Panic Mode messages created support cases", len(cases) >= 2, str(len(cases)))
        check("every conversation is stored as whatsapp", channels == {"whatsapp"}, str(channels))

        print("\n7. Notifications carry the same rfd_contact (n8n finds the Kipps contact by it)")
        from app.db.models import CaseNotification
        from app.services.case_notifications import notification_out
        with get_database(get_settings()).session() as session:
            outs = [notification_out(n) for n in session.scalars(select(CaseNotification)).all()]
        mine = [o for o in outs if o["rfd_contact"] == first["rfd_contact"]]
        check("a notification of this chat's case has the gateway's rfd_contact", bool(mine), str(len(outs)))
        check("every WhatsApp notification has an rfd_contact", all(o["rfd_contact"] for o in outs if o["channel"] == "whatsapp"))
        check("template text: one line, no final full stop, case number kept",
              all("\n" not in o["template_text"] and not o["template_text"].endswith(".") and "RFD-" in o["template_text"] for o in mine),
              mine[0]["template_text"] if mine else "")
    print(f"\nRESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    code = main()
    shutil.rmtree(tmp, ignore_errors=True)
    sys.stdout.flush()
    os._exit(code)  # do not wait for the hanging stand-in calls
