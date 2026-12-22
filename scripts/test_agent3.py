"""IN SIMPLE WORDS:
One command that tests Agent 3 from end to end and prints PASS / FAIL for every check. It sends real chat
messages through the real API (Agent 1 -> Agent 2 -> Agent 3 -> database -> support case) and checks the
answers, the saved conversation state and the database. It never touches your real database: it always works
on a throw-away SQLite file in a temporary folder, deleted at the end.
FLOW: temp SQLite DB -> set test settings -> start the FastAPI app in-process (TestClient) -> scripted chats
      -> check every reply / state / DB row -> summary -> exit code 0 (all pass) or 1 (some failed)
WHAT'S INSIDE (technical, in easy words):
- Default mode = Gemini OFF (every Gemini call raises GeminiUnavailableError), so the result is the same on
  every run and no API key or internet is needed. This also tests the "Gemini is down" fallback path.
  --use-gemini lets Agents 1-3 call Gemini with the GEMINI_API_KEY from your .env (replies then vary).
- --intel-db PATH: COPY an existing SQLite intelligence DB into the temp folder first, so Agent 2 can match
  official reports (the original file is never opened for writing). Without it Agent 2 starts empty.
- --verbose: print every reply.
- Panic Mode answer validation: a date sent to the UTR question is filed as the date, "UPI" is not a UTR,
  a second unfit reply leaves the field blank, a time is not a scammer identifier.
- LangGraph checks follow the architecture diagram: Agent 1 is always followed by Agent 2 + save findings,
  reuse of saved findings, the once-per-message evidence loop, handoff -> support case, which agents run per
  message (graph_path), the SBI follow-up example, new
  evidence during Panic Mode, Redis hit / Redis restart (rebuild from PostgreSQL) / Redis down / duplicate
  webhook (fakeredis, no server needed), one LangGraph checkpoint per turn, no raw OTP in checkpoints.
- Scenarios: normal chat, hypothetical question, forwarded scam (no Panic Mode), full Panic Mode
  (questions, retry with the same message_id, restart + resume, human handoff, change, CONFIRM), cancel,
  stateless /message, support case + priority + routing, and privacy checks on the stored rows
  (no raw OTP, no raw phone number).
Run from the project folder:  .venv\\Scripts\\python scripts\\test_agent3.py   (or:  python scripts/test_agent3.py)
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

parser = argparse.ArgumentParser(description="End-to-end Agent 3 test on a temporary SQLite database.")
parser.add_argument("--use-gemini", action="store_true", help="call Gemini (needs GEMINI_API_KEY in .env)")
parser.add_argument("--intel-db", help="SQLite intelligence DB to COPY and use (original is not modified)")
parser.add_argument("--verbose", action="store_true", help="print every reply")
args = parser.parse_args()

tmp = Path(tempfile.mkdtemp(prefix="rfd-agent3-test-"))
DB = tmp / "agent3_test.db"
if args.intel_db:
    shutil.copyfile(args.intel_db, DB)

# Environment variables win over .env, so these settings apply only to this test run.
os.environ.update({
    "DATABASE_URL": f"sqlite:///{DB.as_posix()}",
    "APP_ENV": "development",
    "TRIAGE_ENABLED": "true",
    "AGENT3_ENABLED": "true",
    "AGENT3_DEBUG_ENDPOINT": "true",  # POST /api/v1/agent3 returns the full Agent 3 result as JSON
    "AGENT3_RUN_INVESTIGATION": "true",
    "INVESTIGATION_DEBUG_ENDPOINT": "true",  # POST /api/v1/investigate for the Agent 2 pattern check
    "SUPPORT_CASES_ENABLED": "true",
    "SUPPORT_SEED_DEMO_TEAMS": "true",
    "DB_AUTO_MIGRATE": "true",
    "INTEL_SCHEDULER_ENABLED": "false",
    "PGVECTOR_ENABLED": "false",
    "EMBEDDING_ENABLED": "false",  # no model download; Agent 2 uses keyword/rule matching
    "CONVERSATION_HASH_SALT": "agent3-test-salt",
})
if not args.use_gemini:
    os.environ.update({"AGENT3_USE_GEMINI": "false", "INVESTIGATION_USE_GEMINI": "false"})

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

if not args.verbose:  # keep the output to PASS / FAIL lines (the app's INFO logs are shown with --verbose)
    import logging

    logging.disable(logging.WARNING)

if not args.use_gemini:
    from app.services.gemini_service import GeminiService, GeminiUnavailableError

    def _gemini_down(self, **_kw):
        raise GeminiUnavailableError("disabled by test_agent3.py")

    GeminiService.generate_structured = _gemini_down  # simulate an outage for Agents 1, 2 and 3

# Redis: an in-process fake Redis (fakeredis) stands in for the real server, so the cache, its rebuild after a
# Redis restart and the Redis-down fallback can all be tested without installing Redis.
import fakeredis  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.services import conversation_cache  # noqa: E402

FAKE_SERVER = fakeredis.FakeServer()
FAKE_CACHE = conversation_cache.ConversationCache(get_settings(), client=fakeredis.FakeRedis(server=FAKE_SERVER, decode_responses=True))
conversation_cache.get_cache = lambda: FAKE_CACHE  # noqa: E731

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail and not ok else ""))


def send(client: TestClient, message: str, user: str | None = None, mid: str | None = None,
         endpoint: str = "/api/v1/agent3", **extra) -> dict:
    body = {"message": message, **extra}
    if user:
        body["user_id"] = user
    if mid:
        body["message_id"] = mid
    r = client.post(endpoint, json=body)
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    data["_status"] = r.status_code
    if args.verbose:
        print(f"\n    >> {message[:90]}\n    << {str(data.get('reply'))[:300]}")
    return data


def main() -> int:
    print(f"Agent 3 test  (gemini={'ON' if args.use_gemini else 'OFF'}, temp db={DB})\n")
    with TestClient(app) as client:  # runs the app's start-up (creates the tables in the temp DB)
        U1, U2, U3, U5 = "+919800000001", "+919800000002", "+919800000003", "+919800000005"

        print("1. Normal conversation")
        d = send(client, "Hi", U1)
        check("greeting answered (HTTP 200)", d["_status"] == 200 and bool(d.get("reply")))
        check("greeting -> NORMAL_RESPONSE", d.get("action") == "NORMAL_RESPONSE", d.get("action"))
        check("greeting saved (persisted=true)", d.get("persisted") is True)
        check("no support case for small talk", d.get("support_case") is None)

        print("\n2. Questions and forwarded scams must NOT start Panic Mode")
        d = send(client, "What happens if someone gets my OTP?", U1)
        check("hypothetical OTP question -> not PANIC_MODE", d.get("action") != "PANIC_MODE", d.get("action"))
        d = send(client, "Sir, this is Narcotics Control Bureau. Your Aadhaar is linked to a money laundering case. "
                         "You are under digital arrest. Join WhatsApp video call now. Do not tell anyone. Transfer "
                         "Rs 2,50,000 to the RBI safe account for verification, it will be refunded.", U2)
        inv = d.get("investigation") or {}
        check("forwarded scam -> NORMAL_RESPONSE", d.get("action") == "NORMAL_RESPONSE", d.get("action"))
        check("forwarded scam -> Agent 2 ran", bool(inv), "no investigation in result")
        check("forwarded scam -> verdict is not SAFE", inv.get("verdict") in {"KNOWN_SCAM", "SUSPICIOUS"},
              inv.get("verdict"))
        if not args.use_gemini:
            check("Gemini down -> fixed fallback reply used", d.get("response_source") == "fallback",
                  d.get("response_source"))

        print("\n3. Panic Mode: victim reports OTP shared + money lost")
        d = send(client, "Maine OTP 482913 de diya tha aur ab Rs 20,000 kat gaye mere SBI account se, please help",
                 U3, mid="m1")
        check("loss report -> PANIC_MODE", d.get("action") == "PANIC_MODE", d.get("action"))
        check("workflow started (collecting)", d.get("workflow_status") == "collecting", d.get("workflow_status"))
        check("asks one question (pending_question set)", bool(d.get("pending_question")))
        amount = (d.get("collected") or {}).get("amount_lost", {})
        check("amount pre-filled from first message", "20" in str(amount.get("value")), str(amount))
        check("reply has the bank step and no 1930 helpline", "🏦" in d.get("reply", "") and "1930" not in d.get("reply", ""))
        check("OTP digits not echoed back", "482913" not in d.get("reply", ""))
        case = d.get("support_case") or {}
        check("support case opened", bool(case.get("case_ref")), str(case))
        check("case priority = critical (money lost)", case.get("priority") == "critical", case.get("priority"))
        check("case routed to a team", bool(case.get("team_code")), str(case))
        check("reply mentions the case reference", bool(case.get("case_ref")) and case["case_ref"] in d.get("reply", ""))
        check("case creation message has NO dashboard link", "/#/cases/" not in d.get("reply", ""), d.get("reply", "")[-160:])
        first_q = d.get("pending_question")

        d = send(client, "UPI se gaye", U3, mid="m2")
        check("answer accepted -> next question", d.get("pending_question") not in (None, first_q),
              f"{first_q} -> {d.get('pending_question')}")
        reply_m2 = d.get("reply")
        check("ordinary Panic Mode question has NO dashboard link", "/#/cases/" not in reply_m2, reply_m2[-160:])
        d = send(client, "UPI se gaye", U3, mid="m2")
        check("Kipps retry (same message_id) -> stored reply, not reprocessed",
              d.get("response_source") == "duplicate" and d.get("reply") == reply_m2, d.get("response_source"))

        # Simulate a server restart: drop cached services, new client, same user continues.
        from app.routes import message as message_route
        from app.services import agent3_service
        agent3_service.get_agent3_service.cache_clear()
        message_route._build_agent.cache_clear()
        from app.graph.builder import reset_graphs
        from app.graph.checkpointer import reset_checkpointer
        reset_graphs()
        reset_checkpointer()

    with TestClient(app) as client:
        print("\n4. Restart + resume, human handoff, review, change, confirm")
        for i, text in enumerate(["pata nahi", "kal shaam 6 baje", "unka number 9123456789 tha aur UPI ID refund.help@ybl"], 3):
            d = send(client, text, U3, mid=f"m{i}")
        check("conversation resumed after restart (still collecting)",
              d.get("action") == "PANIC_MODE" and d.get("workflow_status") in {"collecting", "awaiting_review"},
              f"{d.get('action')} {d.get('workflow_status')}")
        d = send(client, "I want to talk to a human", U3, mid="m6")
        check("'talk to a human' -> HUMAN_HANDOFF", d.get("action") == "HUMAN_HANDOFF", d.get("action"))
        check("handoff message has the case reference but NO dashboard link",
              case.get("case_ref", "?") in d.get("reply", "") and "/#/cases/" not in d.get("reply", ""), d.get("reply", "")[:200])
        check("handoff reuses the SAME case", (d.get("support_case") or {}).get("case_ref") == case.get("case_ref"),
              str(d.get("support_case")))
        d = send(client, "continue", U3, mid="m7")
        check("'continue' resumes Panic Mode questions", d.get("action") == "PANIC_MODE", d.get("action"))

        mid = 8
        for _ in range(8):  # answer the remaining questions until the draft is shown
            if d.get("workflow_status") == "awaiting_review":
                break
            d = send(client, "none", U3, mid=f"m{mid}")
            mid += 1
        check("all questions done -> complaint draft for review", d.get("workflow_status") == "awaiting_review",
              d.get("workflow_status"))
        check("complaint draft present", bool(d.get("complaint")))
        cid = (d.get("support_case") or {}).get("id")
        check("draft message carries the dashboard case link", f"/#/cases/{cid}" in d.get("reply", ""), d.get("reply", "")[-160:])

        d = send(client, "change amount", U3, mid=f"m{mid}"); mid += 1
        check("CHANGE asks that field again", d.get("pending_question") == "amount_lost", d.get("pending_question"))
        d = send(client, "25000", U3, mid=f"m{mid}"); mid += 1
        check("changed amount saved in draft", "25" in str((d.get("complaint") or {}).get("amount")),
              str((d.get("complaint") or {}).get("amount")))
        d = send(client, "CONFIRM", U3, mid=f"m{mid}"); mid += 1
        check("CONFIRM -> workflow confirmed", d.get("workflow_status") == "confirmed", d.get("workflow_status"))
        check("draft status = confirmed", (d.get("complaint") or {}).get("status") == "confirmed")
        check("confirmation message has the case reference and dashboard link", "/#/cases/" in d.get("reply", "") and "RFD-" in d.get("reply", ""), d.get("reply", "")[-160:])
        before_findings = d.get("saved_findings")
        d = send(client, "can you give me the link of my complaint on the dashboard", U3, mid=f"m{mid}"); mid += 1
        check("'link of my complaint' -> case reference + link", f"/#/cases/{cid}" in d.get("reply", "")
              and case.get("case_ref", "?") in d.get("reply", ""), d.get("reply", "")[-200:])
        check("that question leaves the saved findings unchanged",
              d.get("saved_findings") == before_findings, str(d.get("saved_findings"))[:120])
        d = send(client, "thank you", U3, mid=f"m{mid}"); mid += 1
        check("message after confirm does not restart Panic Mode", d.get("action") != "PANIC_MODE", d.get("action"))

        print("\n5. Cancel")
        d = send(client, "Someone took 3000 rupees from my account after I clicked a link", U5)
        check("second victim -> PANIC_MODE", d.get("action") == "PANIC_MODE", d.get("action"))
        d = send(client, "cancel", U5)
        check("'cancel' stops the workflow", d.get("workflow_status") == "cancelled", d.get("workflow_status"))

        print("\n6. Public endpoint (what WhatsApp/Kipps calls)")
        r = client.post("/api/v1/message", json={"message": "I lost 10000 after sharing my UPI PIN"})
        body = r.json()
        check("stateless /message answers with {reply} only", r.status_code == 200 and list(body) == ["reply"],
              str(list(body)))
        check("stateless emergency reply tells to call the bank, no 1930", "bank" in body.get("reply", "").lower() and "1930" not in body.get("reply", ""), body.get("reply", "")[:200])
        r = client.post("/api/v1/message", json={})
        check("bad request -> clean 422", r.status_code == 422, str(r.status_code))

        ran = lambda d, node: node in (d.get("graph_path") or [])  # noqa: E731

        print("\n8. LangGraph: Agent 3 decides which agents run")
        d = send(client, "Hello", "+919800000010")
        check("greeting -> Agent 1 and Agent 2 skipped, saved findings reused",
              not ran(d, "run_triage") and not ran(d, "run_investigation") and ran(d, "reuse_findings"), str(d.get("graph_path")))
        check("greeting -> controller route smalltalk", (d.get("controller") or {}).get("route") == "smalltalk",
              str(d.get("controller")))
        d = send(client, "How do UPI frauds usually work?", "+919800000010")
        check("general question -> Agent 1 then Agent 2 (always), findings saved",
              (d.get("graph_path") or [])[2:5] == ["run_triage", "run_investigation", "save_findings"], str(d.get("graph_path")))
        check("general question -> no 'this message looks safe/suspicious' verdict line",
              "warning signs and no matching" not in str(d.get("reply")) and "looks suspicious" not in str(d.get("reply")),
              str(d.get("reply"))[:160])
        d = send(client, "Your SBI account will be blocked today. Update KYC now: http://sbi-kyc-update.xyz/login", "+919800000010")
        check("suspicious message with link -> Agent 1 + Agent 2", ran(d, "run_triage") and ran(d, "run_investigation"),
              str(d.get("graph_path")))
        d = send(client, "I lost 5000 rupees after sharing my OTP", "+919800000011")
        check("money lost -> Agent 1 + Agent 2, then Panic Mode (Incident Collector) + support case",
              d.get("action") == "PANIC_MODE" and ran(d, "run_investigation")
              and (d.get("graph_path") or [])[-3:] == ["incident_collector", "support_case", "save_state"], str(d.get("graph_path")))
        d = send(client, "I want to talk to a human", "+919800000010")
        check("human request -> handoff, Agent 1/2 skipped",
              d.get("action") == "HUMAN_HANDOFF" and not ran(d, "run_triage"), str(d.get("graph_path")))
        check("handoff -> decide_action goes straight to Create/Update Support Case",
              (d.get("graph_path") or [])[-3:] == ["decide_action", "support_case", "save_state"], str(d.get("graph_path")))
        d = send(client, "thanks", "+919800000017")
        check("normal reply with no open case -> no support case step",
              (d.get("graph_path") or [])[-2:] == ["respond", "save_state"], str(d.get("graph_path")))

        print("\n9. Conversation memory: the SBI call example (no repeating the story)")
        U6 = "+919800000012"
        send(client, "Someone called me claiming to be from SBI.", U6)
        d = send(client, "They asked for my OTP.", U6)
        bot_q = [{"role": "user", "text": "They asked for my OTP."},
                 {"role": "assistant", "text": "Never share it. Did you already share the OTP with them?"}]
        d = send(client, "No", U6, context=bot_q)
        check("'No' to 'did you share the OTP?' -> follow-up, Agent 1 skipped",
              (d.get("controller") or {}).get("route") == "follow_up" and not ran(d, "run_triage"), str(d.get("controller")))
        check("'No' -> not Panic Mode", d.get("action") == "NORMAL_RESPONSE", d.get("action"))
        d = send(client, "Yes, they sent this link http://sbi-secure-otp.xyz/verify", U6)
        check("new link in the same chat -> investigated (Agent 2)", ran(d, "run_investigation"), str(d.get("graph_path")))
        U7 = "+919800000013"
        send(client, "A man said he is from my bank and asked for OTP", U7)
        d = send(client, "haan", U7, context=[{"role": "assistant", "text": "Did you share the OTP with him?"}])
        check("'haan' to 'did you share the OTP?' -> Panic Mode", d.get("action") == "PANIC_MODE",
              f"{d.get('action')} {d.get('controller')}")

        print("\n10. New evidence during Panic Mode keeps the incident")
        U8 = "+919800000014"
        d = send(client, "Rs 15,000 kat gaye mere HDFC account se, maine OTP de diya tha", U8)
        d = send(client, "UPI", U8)
        before = d.get("collected") or {}
        pending_before = d.get("pending_question")
        d = send(client, "Ek aur baat, unhone is number se bhi call kiya tha 9876543210", U8)
        after = d.get("collected") or {}
        check("evidence mid-incident -> route workflow_evidence", (d.get("controller") or {}).get("route") == "workflow_evidence",
              str(d.get("controller")))
        check("evidence mid-incident -> diagram loop: reuse > decide > Agent 2 > save findings > decide (once)",
              (d.get("graph_path") or [])[2:7] == ["reuse_findings", "decide_action", "run_investigation", "save_findings", "decide_action"]
              and (d.get("graph_path") or []).count("run_investigation") == 1, str(d.get("graph_path")))
        check("evidence mid-incident -> Agent 2 ran, still PANIC_MODE",
              ran(d, "run_investigation") and d.get("action") == "PANIC_MODE", str(d.get("graph_path")))
        check("new number added to scammer identifiers",
              "9876543210" in str((after.get("suspicious_identifiers") or {}).get("value")), str(after.get("suspicious_identifiers")))
        check("earlier answers kept", all(k in after for k in before), f"{sorted(before)} -> {sorted(after)}")
        check("same pending question resumed", d.get("pending_question") == pending_before,
              f"{pending_before} -> {d.get('pending_question')}")

        print("\n10b. Panic Mode: answers sent to the wrong question are never saved there")
        U10 = "+919800000016"
        send(client, "He told me to pay for RBI verification. I sent Rs 50,000 by UPI and now he has blocked my number.", U10)
        d = send(client, "PhonePe", U10)  # bank -> next question: UTR
        check("answer validation: next question is the UTR", d.get("pending_question") == "transaction_reference", str(d.get("pending_question")))
        d = send(client, "Yesterday at 4 pm", U10)  # the DATE, while we ask for the UTR
        got = d.get("collected") or {}
        check("date sent to the UTR question -> saved as the date, not the UTR",
              (got.get("incident_datetime") or {}).get("value") == "Yesterday at 4 pm" and "transaction_reference" not in got, str(got.get("transaction_reference")))
        check("... and the UTR question is asked again", d.get("pending_question") == "transaction_reference", str(d.get("pending_question")))
        d = send(client, "UPI", U10)  # not a UTR, payment method already known -> ask again
        check("'UPI' is not accepted as a UTR (asked again)",
              "transaction_reference" not in (d.get("collected") or {}) and d.get("pending_question") == "transaction_reference",
              str((d.get("collected") or {}).get("transaction_reference")))
        d = send(client, "50000", U10)  # second reply that does not fit (not a skip word) -> left blank
        utr = (d.get("collected") or {}).get("transaction_reference") or {}
        check("second unfit reply -> UTR left blank (not the user's words)", utr.get("status") == "skipped" and not utr.get("value"), str(utr))
        check("... Panic Mode continues and says how to fix it later",
              d.get("action") == "PANIC_MODE" and d.get("persisted") is True and "change utr" in str(d.get("reply")),
              f"{d.get('action')} persisted={d.get('persisted')} {str(d.get('reply'))[:120]}")
        d = send(client, "Yesterday 4 pm", U10)  # pending: scammer identifiers -> a time is not an identifier
        ids = (d.get("collected") or {}).get("suspicious_identifiers")
        check("a time is not saved as the scammer's number / ID", ids is None, str(ids))
        d = send(client, "+91 9123456780 and rbi.verify@ybl", U10)
        ids = ((d.get("collected") or {}).get("suspicious_identifiers") or {}).get("value") or ""
        check("real scammer number + UPI ID accepted", "9123456780" in ids and "rbi.verify@ybl" in ids, ids)

        print("\n10f. Panic Mode: correcting an earlier answer (the current question stays pending)")
        U11 = "+919800000019"
        d = send(client, "Someone took 20000 rupees from my account after I clicked a link", U11)
        for ans in ("yesterday at 4 pm", "UPI"):
            d = send(client, ans, U11)
        check("bank question asked", d.get("pending_question") == "bank_or_provider", str(d.get("pending_question")))
        d = send(client, "sbi", U11)
        bank = lambda r: ((r.get("collected") or {}).get("bank_or_provider") or {}).get("value")
        check("bank 'sbi' saved, UTR question next", bank(d) == "State Bank of India (SBI)" and d.get("pending_question") == "transaction_reference",
              f"{bank(d)} {d.get('pending_question')}")
        check("collection messages have NO dashboard link", "/#/cases/" not in d.get("reply", ""))
        d = send(client, "sorry hdfc", U11)
        check("'sorry hdfc' -> bank updated to HDFC Bank", bank(d) == "HDFC Bank", str(bank(d)))
        check("... UTR question still pending", d.get("pending_question") == "transaction_reference", str(d.get("pending_question")))
        check("... UTR not touched and the reply says what changed",
              "transaction_reference" not in (d.get("collected") or {}) and "HDFC Bank" in d.get("reply", ""), d.get("reply", "")[:160])
        d = send(client, "UPI", U11)  # repeat of a saved value: still a reply that does not fit -> asked again (1st attempt)
        check("a repeat of a saved answer is not a correction (UTR asked again)",
              d.get("pending_question") == "transaction_reference" and "transaction_reference" not in (d.get("collected") or {}))
        d = send(client, "hdfc bank", U11)  # no cue, already HDFC -> same value, would be the 2nd failed attempt
        utr = ((d.get("collected") or {}).get("transaction_reference") or {})
        check("'hdfc bank' again (same value) follows the normal rules", bank(d) == "HDFC Bank", str(bank(d)))
        U12 = "+919800000020"
        send(client, "Someone took 20000 rupees from my account after I clicked a link", U12)
        for ans in ("yesterday at 4 pm", "UPI", "sbi"):
            d = send(client, ans, U12)
        d = send(client, "sorry hdfc", U12)
        d = send(client, "hdfc bank", U12)  # same value again: counts as ONE failed attempt (the correction did not count)
        check("corrections did not use up the UTR attempts (UTR still pending, not skipped)",
              d.get("pending_question") == "transaction_reference" and "transaction_reference" not in (d.get("collected") or {}),
              f"{d.get('pending_question')} {(d.get('collected') or {}).get('transaction_reference')}")
        d = send(client, "412345678901", U12)
        got = d.get("collected") or {}
        check("valid UTR saved after the correction", (got.get("transaction_reference") or {}).get("value") == "412345678901",
              str(got.get("transaction_reference")))
        check("bank is still HDFC Bank", bank(d) == "HDFC Bank", str(bank(d)))
        check("next question is the scammer's identifiers", d.get("pending_question") == "suspicious_identifiers", str(d.get("pending_question")))
        d = send(client, "not SBI, ICICI", U12)
        check("'not SBI, ICICI' -> bank ICICI, identifiers still pending",
              bank(d) == "ICICI Bank" and d.get("pending_question") == "suspicious_identifiers", f"{bank(d)} {d.get('pending_question')}")
        d = send(client, "sorry it was 25000", U12)
        check("'sorry it was 25000' -> amount corrected", "25,000" in str(((d.get("collected") or {}).get("amount_lost") or {}).get("value")),
              str((d.get("collected") or {}).get("amount_lost")))
        d = send(client, "actually it was 5 pm", U12)
        check("'actually it was 5 pm' -> date corrected", ((d.get("collected") or {}).get("incident_datetime") or {}).get("value") == "5 pm",
              str((d.get("collected") or {}).get("incident_datetime")))
        d = send(client, "oops utr 512345678902", U12)
        check("'oops utr ...' -> UTR corrected", ((d.get("collected") or {}).get("transaction_reference") or {}).get("value") == "512345678902")
        check("... identifiers question still pending", d.get("pending_question") == "suspicious_identifiers", str(d.get("pending_question")))
        d = send(client, "give me my case link", U12)
        check("link request during Panic Mode -> case reference + link, then the same question",
              "/#/cases/" in d.get("reply", "") and d.get("pending_question") == "suspicious_identifiers"
              and "suspicious_identifiers" not in (d.get("collected") or {}), d.get("reply", "")[-220:])
        d = send(client, "skip", U12)
        check("'skip' still skips the current question", ((d.get("collected") or {}).get("suspicious_identifiers") or {}).get("status") == "skipped")
        for _ in range(4):
            if d.get("workflow_status") == "awaiting_review":
                break
            d = send(client, "none", U12)
        check("draft displayed -> dashboard link present", d.get("workflow_status") == "awaiting_review" and "/#/cases/" in d.get("reply", ""),
              f"{d.get('workflow_status')} {d.get('reply', '')[-120:]}")
        d = send(client, "sorry the bank was axis", U12)
        check("correction during review -> bank updated and draft shown again",
              bank(d) == "Axis Bank" and d.get("workflow_status") == "awaiting_review" and "Axis" in str((d.get("complaint") or {})),
              f"{bank(d)} {d.get('workflow_status')}")
        amount_before = (d.get("collected") or {}).get("amount_lost")
        d = send(client, "Someone took 15000 rupees from my account through UPI after I clicked a link", U12)
        check("a new story during review does not overwrite the saved amount",
              (d.get("collected") or {}).get("amount_lost") == amount_before, str((d.get("collected") or {}).get("amount_lost")))
        d = send(client, "change utr", U12)
        check("'change utr' still works", d.get("pending_question") == "transaction_reference", str(d.get("pending_question")))
        d = send(client, "612345678903", U12)
        d = send(client, "CONFIRM", U12)
        check("CONFIRM still works", d.get("workflow_status") == "confirmed", d.get("workflow_status"))
        got = d.get("complaint") or {}
        check("confirmed complaint: bank Axis, UTR 612345678903", "Axis" in str(got) and "612345678903" in str(got))

        print("\n10c. Saved findings: same scam -> merged, stronger different scam -> replaced, weak check -> kept")
        from app.graph.nodes import merge_findings
        story = {"verdict": "SUSPICIOUS", "risk_score": 47, "scam_category": "digital_arrest",
                 "matched_reports": [{"record_id": 44, "title": "Digital arrest advisory", "match_type": "keyword"},
                                     {"record_id": 68, "title": "I4C alert", "match_type": "keyword"}]}
        loss = {"verdict": "SUSPICIOUS", "risk_score": 40, "scam_category": "digital_arrest",
                "matched_reports": [{"record_id": 69, "title": "Mann Ki Baat", "match_type": "category"}]}
        m = merge_findings(story, loss)
        check("same scam: official reports from the story are kept (not wiped by the loss message)",
              [r["record_id"] for r in m["matched_reports"]] == [44, 68, 69], str(m["matched_reports"]))
        check("same scam: stronger verdict / risk kept", m["risk_score"] == 47, str(m["risk_score"]))
        other = {"verdict": "SUSPICIOUS", "risk_score": 70, "scam_category": "kyc_update",
                 "matched_reports": [{"record_id": 7, "title": "KYC advisory", "match_type": "keyword"}]}
        check("different, stronger scam: new findings replace the old ones", merge_findings(story, other) is other)
        weaker = dict(other, risk_score=20)
        check("different, weaker scam: saved findings are kept", merge_findings(story, weaker) is story)
        safe = {"verdict": "SAFE", "risk_score": 0, "scam_category": "unknown", "matched_reports": []}
        check("unrelated question (SAFE / unknown, e.g. 'give me my case link') does not wipe the findings",
              merge_findings(story, safe) is story)

        print("\n10d. Support case keeps the most urgent Agent 1 result")
        from app.services.support_case_service import _urgency_rank
        check("critical outranks low", _urgency_rank({"urgency": "critical"}) > _urgency_rank({"urgency": "low"}))
        check("missing triage ranks lowest", _urgency_rank(None) < _urgency_rank({"urgency": "low"}))

        print("\n10e. Agent 2 scam patterns (rules only, no Gemini)")
        from app.intelligence.taxonomy import detect_tactics
        from app.schemas.intelligence import Tactic as _T
        tac = {h.tactic for h in detect_tactics("he said i must not tell anyone and transfer my savings to the rbi verification account")}
        check("'must not tell anyone' -> secrecy", _T.SECRECY_ISOLATION in tac, str(tac))
        check("'transfer savings to the RBI verification account' -> payment request", _T.PAYMENT_REQUEST in tac, str(tac))
        tac = {h.tactic for h in detect_tactics("the court hearing for my property case is next monday")}
        check("harmless court sentence -> no secrecy / payment", not tac & {_T.SECRECY_ISOLATION, _T.PAYMENT_REQUEST}, str(tac))
        r = client.post("/api/v1/investigate", json={"message": "CBI officer: you are under digital arrest for money laundering. "
                                                                "You must not tell anyone. Transfer your money to the RBI safe account."})
        if r.status_code == 200:
            inv = r.json()["investigation"]
            codes = [f["code"] for f in inv.get("risk_factors", [])]
            check("digital-arrest scheme -> pattern factor and score >= 60",
                  "pattern:digital_arrest" in codes and inv["risk_score"] >= 60, f"{inv['risk_score']} {codes}")
        else:
            check("investigate endpoint available", False, str(r.status_code))

        print("\n11. Redis cache (fake Redis) and recovery from PostgreSQL")
        d = send(client, "pata nahi", U8)
        check("next message reads history from Redis", d.get("cache") == "redis_hit", d.get("cache"))
        FAKE_SERVER.connected = True
        FAKE_CACHE._client.flushall()  # Redis restarted / evicted: cache is empty
        d = send(client, "kal raat 9 baje", U8)
        check("empty Redis -> history rebuilt from PostgreSQL", d.get("cache") == "rebuilt", d.get("cache"))
        check("incident still active after cache loss", d.get("workflow_status") in ("collecting", "awaiting_review"),
              d.get("workflow_status"))
        FAKE_SERVER.connected = False  # Redis down
        d = send(client, "skip", U8)
        check("Redis down -> still answers from PostgreSQL", d.get("_status") == 200 and d.get("cache") == "database",
              f"{d.get('_status')} {d.get('cache')}")
        FAKE_SERVER.connected = True
        FAKE_CACHE._down_until = 0.0
        d1 = send(client, "skip", U8, mid="dup-1")
        d2 = send(client, "skip", U8, mid="dup-1")
        check("duplicate webhook -> answered from Redis, graph not run",
              d2.get("response_source") == "duplicate" and d2.get("graph_path") == [] and d2.get("reply") == d1.get("reply"))

        print("\n12. LangGraph checkpoints (one per turn, no raw secrets)")
        from app.graph.builder import get_graph
        from app.services.conversation_store import conversation_identity

        key = conversation_identity(get_settings(), U8, None, "whatsapp")[0]
        snap = get_graph(stateful=True).get_state({"configurable": {"thread_id": key}})
        values = snap.values if snap else {}
        check("checkpoint exists for the conversation thread", bool(values.get("path")), str(values)[:200])
        check("checkpoint records the last turn's nodes",
              values.get("path", [None])[0] == "load_conversation" and values.get("path", [None])[-1] == "save_state",
              str(values.get("path")))

    print("\n7. Database and privacy checks")
    con = sqlite3.connect(DB)
    q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    users = q("select count(*) from conversations")
    check("one conversation per user (13 users)", users == 13, str(users))
    from app.config import get_settings as _gs
    from app.services.conversation_store import conversation_identity as _ci
    sbi_key = _ci(_gs(), "+919800000012", None, "whatsapp")[0]
    row = con.execute("select facts, summary from conversations where conversation_key = ? and summary like '%SBI%' "
                      "and summary like '%OTP%'", (sbi_key,)).fetchone()
    check("SBI chat remembered: organisation + OTP request in facts/summary", row is not None, "no summary with SBI and OTP")
    check("summary records that the user did NOT share the OTP", row is not None and "did NOT" in (row[1] or ""),
          str(row[1] if row else None))
    check("retried message stored once", q("select count(*) from conversation_messages where external_message_id='m2'") == 1)
    check("raw OTP 482913 stored nowhere",
          q("select count(*) from conversation_messages where text like '%482913%'") == 0
          and q("select count(*) from conversations where collected like '%482913%' or complaint_draft like '%482913%'") == 0)
    check("raw phone numbers not stored as user id",
          q("select count(*) from conversations where conversation_key like '%9800000%' or user_ref like '%9800000%'") == 0)
    cases = q("select count(*) from support_cases")
    check("one support case per escalated conversation (9)", cases == 9, str(cases))
    con.close()
    ckpt = DB.with_suffix("").as_posix() + ".langgraph.sqlite"
    raw = Path(ckpt).read_bytes() if Path(ckpt).exists() else b""
    check("checkpoint file exists (separate from the main DB)", bool(raw), ckpt)
    check("raw OTP 482913 not in any checkpoint", b"482913" not in raw)

    print(f"\nRESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    for name in FAILED:
        print(f"  FAILED: {name}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        try:  # close every DB connection, otherwise Windows keeps the SQLite file locked
            import gc

            from app.db.session import get_database
            get_database().engine.dispose()
            from app.graph.checkpointer import reset_checkpointer
            reset_checkpointer()
            get_database.cache_clear()
            gc.collect()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(code)
