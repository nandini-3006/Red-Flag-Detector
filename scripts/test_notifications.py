"""IN SIMPLE WORDS:
One-command test for case notifications and follow-ups (services/case_notifications.py, routes/automation.py and
the follow-up answer handling in Agent 3). It runs the real API in-process (FastAPI TestClient) on a throw-away
SQLite database, Gemini switched off, and calls the same endpoints n8n and the test chat use. No WhatsApp, no
Kipps, no n8n needed: the test plays n8n's part (claim -> deliver -> delivered, run-due).
FLOW: temp DB -> Panic Mode chat opens a case -> events (claim, reply, status, resolve) -> outbox checks
      -> n8n delivery loop -> follow-up schedule (clock moved forward) -> user answers -> opt-out -> simulated events
WHAT'S CHECKED: event triggering, duplicate prevention, follow-up scheduling (24 h, one reminder, no_response),
category-specific questions (no money question without a loss), user replies (ok / help / stop), resolution and
opt-out stopping follow-ups, simulated events never changing a case, access control of the new endpoints.
Run:  .venv\\Scripts\\python scripts\\test_notifications.py   [--verbose]"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

parser = argparse.ArgumentParser(description="Case notifications + follow-ups test on a temporary SQLite database.")
parser.add_argument("--verbose", action="store_true")
args = parser.parse_args()

tmp = Path(tempfile.mkdtemp(prefix="rfd-notif-test-"))
DB = tmp / "notif_test.db"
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
    "REDIS_URL": "",
    "CELERY_BROKER_URL": "",
    "LANGGRAPH_CHECKPOINT": "memory",
    "CONVERSATION_HASH_SALT": "notif-test-salt",
    "FOLLOW_UP_FIRST_HOURS": "24",
    "FOLLOW_UP_REMINDER_HOURS": "24",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

if not args.verbose:
    import logging

    logging.disable(logging.WARNING)

from app.services.gemini_service import GeminiService, GeminiUnavailableError  # noqa: E402


def _gemini_down(self, **_kw):
    raise GeminiUnavailableError("disabled by test_notifications.py")


GeminiService.generate_structured = _gemini_down

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail and not ok else ""))


AUTO = {"X-Automation-Key": AUTO_KEY}


def sup(agent: str = "demo.supervisor") -> dict:
    return {"X-Support-Key": SUPPORT_KEY, "X-Support-Agent": agent}


def chat(client: TestClient, user: str, text: str) -> dict:
    r = client.post("/api/v1/agent3", json={"message": text, "user_id": user})
    d = r.json()
    if args.verbose:
        print(f"    >> {text}\n    << {str(d.get('reply'))[:200]}")
    return d


def mine(client: TestClient, user: str) -> dict:
    return client.get("/api/v1/test/notifications", params={"user_id": user, "channel": "whatsapp"}).json()


def events(n: dict) -> list[str]:
    return [x["event"] for x in n["notifications"] if not x["simulated"]]


def run_due(client: TestClient, hours: float) -> dict:
    return client.post("/api/v1/test/followups/run-due", json={"hours_ahead": hours}).json()


def main() -> int:
    with TestClient(app) as client:
        print("\n1. Case created -> one notification, follow-up scheduled")
        U1 = "+919811100001"
        d = chat(client, U1, "I shared my OTP and now Rs 20,000 was taken from my SBI account, please help")
        case = d.get("support_case") or {}
        cid = case.get("id")
        check("Panic Mode opened a case", bool(cid), str(case))
        n = mine(client, U1)
        check("exactly one 'case_created' notification", events(n) == ["case_created"], str(events(n)))
        check("text says the case is registered with its Case ID",
              n["notifications"] and "registered" in n["notifications"][0]["text"] and case.get("case_ref", "?") in n["notifications"][0]["text"])
        fu = n["cases"][0]["follow_up"] or {}
        check("follow-up scheduled about 24 h after creation", fu.get("status") == "scheduled" and fu.get("due_at"), str(fu))
        chat(client, U1, "UPI")
        chat(client, U1, "UPI")
        check("more messages on the same case -> still one 'case_created'", events(mine(client, U1)).count("case_created") == 1)

        print("\n2. n8n delivery loop (claim -> deliver -> delivered), access control")
        check("automation endpoints need the key (401)", client.post("/api/v1/automation/notifications/claim", json={}).status_code == 401)
        check("wrong key -> 401", client.post("/api/v1/automation/notifications/claim", json={}, headers={"X-Automation-Key": "x"}).status_code == 401)
        claimed = client.post("/api/v1/automation/notifications/claim", json={"limit": 50}, headers=AUTO).json()["items"]
        check("claim returns the pending notification", any(i["case_id"] == cid and i["event"] == "case_created" for i in claimed), str(claimed)[:200])
        again = client.post("/api/v1/automation/notifications/claim", json={"limit": 50}, headers=AUTO).json()["items"]
        check("a second claim does not hand out the same rows (no double delivery)", not any(i["id"] in {c["id"] for c in claimed} for i in again))
        nid = claimed[0]["id"]
        r1 = client.post(f"/api/v1/automation/notifications/{nid}/delivered", json={"channel": "simulated"}, headers=AUTO).json()
        r2 = client.post(f"/api/v1/automation/notifications/{nid}/delivered", json={"channel": "other"}, headers=AUTO).json()
        check("delivered is recorded (simulated channel)", r1["status"] == "delivered" and r1["delivery_channel"] == "simulated")
        check("repeated 'delivered' callback changes nothing", r2["delivery_channel"] == "simulated" and r2["delivered_at"] == r1["delivered_at"])
        for item in claimed[1:]:
            client.post(f"/api/v1/automation/notifications/{item['id']}/delivered", json={}, headers=AUTO)

        print("\n3. Human assigned / status / human response / duplicates")
        r = client.post(f"/api/v1/support/cases/{cid}/claim", headers=sup())
        check("supervisor claims the case", r.status_code == 200, str(r.status_code))
        ev = events(mine(client, U1))
        check("claim -> 'human_assigned' + 'status_changed' (being investigated)",
              ev.count("human_assigned") == 1 and ev.count("status_changed") == 1, str(ev))
        txt = {x["event"]: x["text"] for x in mine(client, U1)["notifications"]}
        check("assigned / investigating texts", "representative has been assigned" in txt.get("human_assigned", "")
              and "being investigated" in txt.get("status_changed", ""))
        client.post(f"/api/v1/support/cases/{cid}/claim", headers=sup())
        ev = events(mine(client, U1))
        check("claiming again -> no duplicate notifications", ev.count("human_assigned") == 1 and ev.count("status_changed") == 1, str(ev))
        r = client.post(f"/api/v1/support/cases/{cid}/reply", headers=sup(), json={"message": "We have contacted your bank's fraud team. OTP 123456 never share."})
        check("reply-to-user endpoint works", r.status_code == 200, r.text[:200])
        resp = [x for x in mine(client, U1)["notifications"] if x["event"] == "human_response"]
        check("'human_response' notification carries the team's message",
              len(resp) == 1 and "received an update" in resp[0]["text"] and "fraud team" in resp[0]["text"], str(resp)[:200])
        check("secrets in the team's message are redacted", resp and "123456" not in resp[0]["text"])
        check("reply-to-user also shown in the case audit", any(e["event_type"] == "user_message_sent" for e in r.json()["events"]))
        check("notes are still internal (no notification)",
              client.post(f"/api/v1/support/cases/{cid}/notes", headers=sup(), json={"body": "internal"}).status_code == 201
              and len([x for x in mine(client, U1)["notifications"] if x["event"] == "human_response"]) == 1)
        check("case detail lists follow-up + notifications for the dashboard",
              "follow_up" in r.json() and len(r.json()["notifications"]) >= 4)

        print("\n4. Follow-up schedule: 24 h, one reminder, then no_response")
        out = run_due(client, 0)
        check("nothing due right after creation", out["follow_ups_sent"] == 0, str(out))
        out = run_due(client, 25)
        check("after ~24 h -> follow-up sent", out["follow_ups_sent"] >= 1, str(out))
        n = mine(client, U1)
        fu = n["cases"][0]["follow_up"]
        check("follow-up now awaiting the user's reply", fu["status"] == "awaiting_reply", str(fu))
        due = [x for x in n["notifications"] if x["event"] == "follow_up_due"]
        check("follow-up text: 'checking whether you still need assistance' + money question (money was lost)",
              len(due) == 1 and "still need assistance" in due[0]["text"] and "money back" in due[0]["text"], str(due)[:200])
        run_due(client, 26)
        check("running again -> no second follow-up", len([x for x in mine(client, U1)["notifications"] if x["event"] == "follow_up_due"]) == 1)
        run_due(client, 50)
        run_due(client, 51)
        n = mine(client, U1)
        check("no reply for 24 h -> exactly ONE reminder", len([x for x in n["notifications"] if x["event"] == "follow_up_reminder"]) == 1)
        run_due(client, 80)
        n = mine(client, U1)
        check("still no reply -> follow-up closed as no_response, no more reminders",
              n["cases"][0]["follow_up"]["status"] == "no_response"
              and len([x for x in n["notifications"] if x["event"] == "follow_up_reminder"]) == 1, str(n["cases"][0]["follow_up"]))

        print("\n5. User replies to the follow-up (recorded on the case)")
        U2 = "+919811100002"
        chat(client, U2, "Someone took 5000 rupees from my account after I clicked a link")
        run_due(client, 25)
        d = chat(client, U2, "yes I got my money back")
        fu = mine(client, U2)["cases"][0]["follow_up"]
        check("'yes I got my money back' -> recorded ok, follow-up completed",
              fu["status"] == "completed" and fu["replies"][-1]["outcome"] == "ok", str(fu))
        check("... user gets a thank-you reply", "Thank you" in str(d.get("reply")), str(d.get("reply"))[:120])
        check("... Panic Mode was unfinished: its question is repeated, the answer is NOT saved as a Panic Mode detail",
              d.get("pending_question") is not None and "yes I got" not in str(d.get("collected")) and "?" in str(d.get("reply")).split("\n\n")[-1],
              f"{d.get('pending_question')} {str(d.get('reply'))[-120:]}")
        run_due(client, 60)
        check("answered follow-up -> no reminder", "follow_up_reminder" not in events(mine(client, U2)))

        U3 = "+919811100003"
        d3 = chat(client, U3, "Someone took 5000 rupees from my account after I clicked a link")
        run_due(client, 25)
        d = chat(client, U3, "no, still not received, please help")
        n = mine(client, U3)
        fu = n["cases"][0]["follow_up"]
        check("'still not received' -> needs help recorded", fu["status"] == "completed" and fu.get("needs_attention") is True, str(fu))
        detail = client.get(f"/api/v1/support/cases/{d3['support_case']['id']}", headers=sup()).json()
        ev = [e for e in detail["events"] if e["event_type"] == "follow_up_needs_help"]
        check("... routed to the case's team (audit event with the team)", ev and ev[0]["details"].get("team") == detail["team_code"], str(ev)[:200])
        check("... user told the team will get back", "support team" in str(d.get("reply")), str(d.get("reply"))[:120])

        print("\n6. Opt-out and resolution stop follow-ups")
        U4 = "+919811100004"
        d4 = chat(client, U4, "Someone took 5000 rupees from my account after I clicked a link")
        d = chat(client, U4, "stop follow ups")
        fu = mine(client, U4)["cases"][0]["follow_up"]
        check("'stop follow ups' -> opted out (even before the first follow-up)", fu.get("opted_out") is True and fu["status"] == "stopped", str(fu))
        run_due(client, 100)
        check("opted out -> nothing sent", not {"follow_up_due", "follow_up_reminder"} & set(events(mine(client, U4))))
        check("... and the user is told", "stop follow-up" in str(d.get("reply")), str(d.get("reply"))[:120])

        U6 = "+919811100006"
        chat(client, U6, "Someone took 5000 rupees from my account after I clicked a link")
        d = chat(client, U6, "stop")
        fu = mine(client, U6)["cases"][0]["follow_up"]
        check("bare 'stop' in Panic Mode (no follow-up waiting) still cancels Panic Mode, not the follow-ups",
              d.get("workflow_status") == "cancelled" and not fu.get("opted_out"), f"{d.get('workflow_status')} {fu}")

        U5 = "+919811100005"
        d5 = chat(client, U5, "Someone took 5000 rupees from my account after I clicked a link")
        c5 = d5["support_case"]["id"]
        client.post(f"/api/v1/support/cases/{c5}/claim", headers=sup())
        r = client.post(f"/api/v1/support/cases/{c5}/status", headers=sup(), json={"status": "RESOLVED", "note": "Bank reversed the payment"})
        n = mine(client, U5)
        check("resolve -> 'case_resolved' notification", events(n).count("case_resolved") == 1 and "marked resolved" in
              [x for x in n["notifications"] if x["event"] == "case_resolved"][0]["text"], str(events(n)))
        check("resolve -> follow-up stopped", n["cases"][0]["follow_up"]["status"] == "stopped", str(n["cases"][0]["follow_up"]))
        run_due(client, 100)
        check("resolved case -> no follow-up sent", "follow_up_due" not in events(mine(client, U5)))
        check("messaging the user on a resolved case -> 409",
              client.post(f"/api/v1/support/cases/{c5}/reply", headers=sup(), json={"message": "hello"}).status_code == 409)
        client.post(f"/api/v1/support/cases/{c5}/status", headers=sup(), json={"status": "IN_PROGRESS", "note": "reopened"})
        n = mine(client, U5)
        check("reopen -> 'being investigated' again + a new follow-up round",
              events(n).count("status_changed") == 2 and n["cases"][0]["follow_up"]["status"] == "scheduled"
              and n["cases"][0]["follow_up"]["round"] == 2, f"{events(n)} {n['cases'][0]['follow_up']}")
        client.post(f"/api/v1/support/cases/{c5}/status", headers=sup(), json={"status": "RESOLVED", "note": "Done again"})
        check("second resolution -> a second 'case_resolved' (new resolution, not a duplicate)", events(mine(client, U5)).count("case_resolved") == 2)

        print("\n7. Category-specific follow-up questions")
        from app.db.models import SupportCase
        from app.services.case_notifications import choose_question, money_lost, question_text

        def q(category: str, industry: str = "general", amount: str | None = None) -> str:
            panic = {"collected": {"amount_lost": {"value": amount, "status": "provided"}}} if amount else None
            return choose_question(SupportCase(scam_category=category, industry=industry, panic=panic, complaint_draft=None))

        expect = [
            (("upi_payment_fraud", "banking_finance", "₹20,000"), "money_back", "banking + loss -> money back"),
            (("digital_arrest", "government_services", "₹95,000"), "threats", "digital arrest -> threats / calls"),
            (("government_impersonation", "government_services"), "gov_contact", "government impersonation -> contacted again"),
            (("job_task_scam", "jobs_employment", "₹500"), "recruiter", "job scam -> recruiter contacted again"),
            (("sim_swap", "telecom_internet"), "sim_restored", "telecom -> SIM restored"),
            (("utility_bill", "utilities"), "utility_verified", "utility -> verified with official provider"),
            (("marketplace_scam", "ecommerce_delivery"), "order_refund", "e-commerce -> order or refund"),
            (("otp_credential_theft", "banking_finance"), "account_secured", "account compromise, no loss -> secured account"),
            (("unknown", "telecom_internet"), "sim_restored", "unknown category, telecom industry -> telecom question"),
            (("unknown", "general"), "general", "nothing known -> general 'still need help?'"),
        ]
        for argsq, want, name in expect:
            got = q(*argsq)
            check(name, got == want, got)
        check("no money question without a loss (banking, amount 'none')", q("upi_payment_fraud", "banking_finance", "none") != "money_back")
        check("money_lost reads the Panic Mode amount", money_lost(SupportCase(panic={"collected": {"amount_lost": {"value": "₹5,000"}}}, complaint_draft=None)))
        check("questions exist in Hindi", "पैसा" in question_text("money_back", "hi"))

        print("\n8. Test interface: preview + simulated events never change the case")
        p = client.get("/api/v1/test/notifications/preview", params={"user_id": U2, "channel": "whatsapp"}).json()
        check("preview renders all six notification types", [i["event"] for i in p["items"]] ==
              ["case_created", "human_assigned", "human_response", "status_changed", "case_resolved", "follow_up_due"], str(p)[:200])
        before = mine(client, U2)
        r = client.post("/api/v1/test/notifications/simulate", json={"user_id": U2, "event": "case_resolved", "channel": "whatsapp"}).json()
        after = mine(client, U2)
        check("simulated event is stored and labelled SIMULATED", r.get("simulated") is True and r["text"].startswith("🧪 [SIMULATED]"), str(r)[:160])
        check("simulated 'resolved' does not change the case status or follow-up",
              after["cases"][0]["status"] == before["cases"][0]["status"] and after["cases"][0]["follow_up"] == before["cases"][0]["follow_up"])
        check("simulated events are separate from real ones", events(after) == events(before))
        r2 = client.post("/api/v1/test/notifications/simulate", json={"user_id": U2, "event": "case_resolved", "channel": "whatsapp"}).json()
        check("each simulation is its own message (button clicked twice)", r2.get("id") != r.get("id"))
        check("unknown event -> 422", client.post("/api/v1/test/notifications/simulate", json={"user_id": U2, "event": "x", "channel": "whatsapp"}).status_code == 422)
        out = client.post("/api/v1/test/notifications/deliver-pending").json()
        check("'deliver pending' (what n8n does) delivers queued rows", out["delivered"] >= 1, str(out))
        check("nothing left pending after delivery",
              all(x["status"] == "delivered" for x in mine(client, U2)["notifications"]))

        print("\n9. Opt-out carries over to a new case in the same chat; endpoints off outside testing")
        from sqlalchemy import select as _select

        from app.config import get_settings
        from app.db.models import SupportCase as _SC
        from app.db.session import get_database
        client.post(f"/api/v1/support/cases/{d4['support_case']['id']}/claim", headers=sup())
        client.post(f"/api/v1/support/cases/{d4['support_case']['id']}/status", headers=sup(), json={"status": "RESOLVED", "note": "closed by test"})
        d = chat(client, U4, "I lost 3000 rupees again, they took it through UPI")
        new_id = (d.get("support_case") or {}).get("id")
        with get_database().session() as s:
            new_fu = s.execute(_select(_SC.follow_up).where(_SC.id == new_id)).scalar_one_or_none() if new_id else None
        check("new case after an opt-out -> no follow-ups planned", new_id and new_id != d4["support_case"]["id"]
              and (new_fu or {}).get("opted_out") is True, f"{new_id} {new_fu}")
        os.environ["AGENT3_DEBUG_ENDPOINT"] = "false"
        get_settings.cache_clear()
        check("test endpoints are 404 when AGENT3_DEBUG_ENDPOINT=false",
              client.get("/api/v1/test/notifications", params={"user_id": U1}).status_code == 404)
        os.environ["AGENT3_DEBUG_ENDPOINT"] = "true"
        os.environ["AUTOMATION_API_KEY"] = ""
        get_settings.cache_clear()
        check("automation endpoints are 503 when AUTOMATION_API_KEY is empty",
              client.post("/api/v1/automation/followups/run-due", headers=AUTO).status_code == 503)
        os.environ["AUTOMATION_API_KEY"] = AUTO_KEY
        get_settings.cache_clear()
        out = client.post("/api/v1/automation/followups/run-due", headers=AUTO)
        check("n8n run-due endpoint answers with counts", out.status_code == 200 and "follow_ups_sent" in out.json(), out.text[:120])

    print(f"\nRESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    for name in FAILED:
        print(f"  FAILED: {name}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        try:
            import gc

            from app.db.session import get_database
            get_database().engine.dispose()
            get_database.cache_clear()
            gc.collect()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(code)
