"""IN SIMPLE WORDS:
Checks EVERY HTTP API of a RUNNING Red Flag Detector server (local uvicorn or Docker) with ready-made test data,
and prints PASS / FAIL for each check. It talks to the real server over HTTP, exactly like Kipps / the dashboard.
It creates its own test conversations (user ids 'apitest-<random>'), so it never edits the demo cases.
FLOW: health -> health/details -> chat APIs (/message, /agent3 graph path, /triage) -> Agent 2 APIs
      (/investigate, /intel/status, /intel/explain) -> a handoff creates a support case -> every support API
      on that case (detail, conversation, claim, priority, note, incident edit, invalid status 409, resolve,
      reopen, supervisor assign) -> lists, filters, overview, meta, teams, agents, trends, observations
      -> optional: dashboard proxy (--dashboard URL)
WHAT'S INSIDE (technical, in easy words):
- Options: --url (default http://127.0.0.1:8000), --key (SUPPORT_API_KEY; default env SUPPORT_API_KEY),
  --dashboard URL (also test the dashboard proxy, e.g. http://127.0.0.1:8080), --with-observation (also POST
  /observations: this STORES one user-reported observation, so use it only on a development database; the server
  also needs OBSERVATIONS_ENDPOINT_ENABLED=true and OBSERVATION_HASH_SALT, otherwise the check is skipped).
- Needs on the server: TRIAGE_ENABLED=true, AGENT3_DEBUG_ENDPOINT=true, TRIAGE_DEBUG_ENDPOINT=true,
  INVESTIGATION_DEBUG_ENDPOINT=true, SUPPORT_API_ENABLED=true, SUPPORT_API_KEY set (Docker Compose sets
  most of these for you; TRIAGE_DEBUG_ENDPOINT is optional: that check is skipped on 404).
- Standard library only. Exit code 0 = all passed.
Run:  .venv\\Scripts\\python scripts\\test_all_apis.py --key <your SUPPORT_API_KEY> --dashboard http://127.0.0.1:8080"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
import uuid

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail and not ok else ""))
    return ok


def call(method: str, url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 90) -> tuple[int, object]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        return 0, str(exc)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--key", default=os.environ.get("SUPPORT_API_KEY", ""))
    ap.add_argument("--dashboard")
    ap.add_argument("--with-observation", action="store_true")
    args = ap.parse_args()
    base = args.url.rstrip("/")
    run = secrets.token_hex(3)

    def msg(path: str, text: str, user: str | None = None, **extra) -> tuple[int, dict]:
        body = {"message": text, "message_id": str(uuid.uuid4()), **extra}
        if user:
            body["user_id"] = user
        return call("POST", base + path, body)  # type: ignore[return-value]

    print(f"Testing {base}  (run {run})\n\n1. Health")
    st, d = call("GET", base + "/health")
    if not check("GET /health -> ok", st == 200 and d == {"status": "ok"}, f"{st} {d}"):
        print("\nServer not reachable: start it first (see the testing guide).")
        return 1
    st, d = call("GET", base + "/health/details")
    check("GET /health/details -> database ok", st == 200 and d.get("database") == "ok", f"{st} {d}")
    print(f"     details: {d}")

    print("\n2. Chat APIs (the LangGraph)")
    st, d = msg("/api/v1/message", "Hi", f"apitest-{run}-a")
    check("POST /message -> {reply} only", st == 200 and isinstance(d, dict) and list(d) == ["reply"], f"{st} {d}")
    st, d = call("POST", base + "/api/v1/message", {"wrong": "body"})
    check("POST /message bad body -> 422", st == 422, str(st))
    st, d = msg("/api/v1/agent3", "Your SBI KYC has expired. Update now at http://sbi-kyc-update.xyz or your account is blocked", f"apitest-{run}-b")
    path = d.get("graph_path", []) if isinstance(d, dict) else []
    if check("POST /agent3 -> 200 with graph_path", st == 200 and bool(path), f"{st} {str(d)[:200]}"):
        check("  scam SMS: Agent 1 + Agent 2 ran", "run_triage" in path and "run_investigation" in path, " > ".join(path))
        check("  scam SMS: verdict not SAFE", (d.get("investigation") or {}).get("verdict") in ("KNOWN_SCAM", "SUSPICIOUS"),
              str(d.get("investigation")))
    st, d = msg("/api/v1/agent3", "thanks", f"apitest-{run}-b")
    check("POST /agent3 'thanks' -> Agent 1/2 skipped", st == 200 and "run_triage" not in d.get("graph_path", []),
          str(d.get("graph_path")))
    st, d = msg("/api/v1/triage", "I shared my OTP and money was debited")
    if st == 404:
        print("  [SKIP] POST /triage (TRIAGE_DEBUG_ENDPOINT=false)")
    else:
        check("POST /triage -> recover / critical", st == 200 and d.get("urgency") == "critical", f"{st} {d}")

    print("\n3. Agent 2 / intelligence APIs")
    st, d = msg("/api/v1/investigate", "Dear customer your electricity will be disconnected tonight, call 8260000000")
    check("POST /investigate -> verdict", st == 200 and bool((d.get("investigation") or {}).get("verdict")), f"{st} {str(d)[:200]}")
    st, d = call("GET", base + "/api/v1/intel/status")
    check("GET /intel/status -> counts", st == 200 and isinstance(d, dict), f"{st}")
    st, d = msg("/api/v1/intel/explain", "You are under digital arrest, transfer money to the RBI safe account")
    check("POST /intel/explain -> diagnosis", st == 200 and isinstance(d, dict), f"{st}")
    if args.with_observation:
        st, d = call("POST", base + "/api/v1/observations", {
            "message": "Fake FedEx parcel call: drugs found in your parcel, pay to clear customs 9123400000",
            "consent": True, "submitter_id": f"apitest-{run}", "channel": "apitest"})
        if st == 404:
            print("  [SKIP] POST /observations (OBSERVATIONS_ENDPOINT_ENABLED=false on the server)")
        else:
            check("POST /observations (stored or counted as duplicate; never verified)",
                  st == 200 and (d.get("stored") or d.get("duplicate")) and d.get("verified") is False, f"{st} {d}")

    print("\n4. A conversation that ends in a support case")
    user = f"apitest-{run}-case"
    st, d = msg("/api/v1/agent3", "Mere SBI account se Rs 12,000 kat gaye, maine OTP de diya tha", user)
    check("loss report -> PANIC_MODE + critical case", d.get("action") == "PANIC_MODE" and (d.get("support_case") or {}).get("priority") == "critical",
          f"{d.get('action')} {d.get('support_case')}")
    st, d = msg("/api/v1/agent3", "I want to talk to a human", user)
    case = d.get("support_case") or {}
    check("handoff -> same case reference in reply", d.get("action") == "HUMAN_HANDOFF" and case.get("case_ref", "?") in d.get("reply", ""),
          str(case))
    case_id, team = case.get("id"), case.get("team_code")

    if not args.key:
        print("\n(no --key / SUPPORT_API_KEY: support API checks skipped)")
    else:
        sup = base + "/api/v1/support"

        def s(method: str, path: str, agent: str = "demo.supervisor", body: dict | None = None):
            return call(method, sup + path, body, {"X-Support-Key": args.key, "X-Support-Agent": agent})

        print("\n5. Support API (dashboard backend)")
        st, d = call("GET", sup + "/overview", headers={"X-Support-Key": "wrong", "X-Support-Agent": "demo.supervisor"})
        check("wrong key -> 401", st == 401, str(st))
        st, d = s("GET", "/overview", agent="nobody.here")
        check("unknown agent -> 403", st == 403, str(st))
        st, d = s("GET", "/overview")
        check("GET /overview -> totals", st == 200 and d.get("total_cases", 0) >= 1, f"{st} {str(d)[:150]}")
        st, d = s("GET", "/meta")
        check("GET /meta -> statuses + transitions", st == 200 and "transitions" in d, str(st))
        st, teams = s("GET", "/teams")
        check("GET /teams", st == 200 and len(teams) >= 1, str(st))
        st, agents = s("GET", "/agents")
        check("GET /agents", st == 200 and len(agents) >= 1, str(st))
        st, d = s("GET", "/me")
        check("GET /me -> supervisor", st == 200 and d.get("role") == "supervisor", f"{st} {d}")
        st, d = s("GET", "/cases?priority=critical&status=NEW&page_size=5")
        check("GET /cases with filters", st == 200 and "items" in d, f"{st}")
        st, d = s("GET", f"/cases/{case_id}")
        check("GET /cases/{id} -> evidence + panic + summary",
              st == 200 and d.get("panic") is not None and bool((d.get("conversation_info") or {}).get("summary")), f"{st} {str(d)[:150]}")
        st, d = s("GET", f"/cases/{case_id}/conversation")
        check("GET /cases/{id}/conversation (redacted)", st == 200 and "OTP de diya" in json.dumps(d, ensure_ascii=False), f"{st}")
        team_agent = next((a["handle"] for a in agents if a.get("team_code") == team and a.get("role") == "agent"), None)
        other_agent = next((a["handle"] for a in agents if a.get("team_code") not in (team, None) and a.get("role") == "agent"), None)
        if other_agent:
            st, d = s("POST", f"/cases/{case_id}/claim", agent=other_agent, body={})
            check("claim by another team's agent -> 403", st == 403, str(st))
        st, d = s("POST", f"/cases/{case_id}/status", body={"status": "RESOLVED", "note": "skip straight to resolved"})
        check("invalid transition NEW -> RESOLVED -> 409", st == 409, f"{st} {d}")
        actor = team_agent or "demo.supervisor"
        st, d = s("POST", f"/cases/{case_id}/claim", agent=actor, body={})
        check(f"claim by {actor} -> IN_PROGRESS", st == 200 and d.get("status") == "IN_PROGRESS", f"{st} {str(d)[:150]}")
        st, d = s("POST", f"/cases/{case_id}/priority", agent=actor, body={"priority": "high", "reason": "api test lowers priority"})
        check("priority change", st == 200 and d.get("priority") == "high", f"{st} {str(d)[:120]}")
        st, d = s("POST", f"/cases/{case_id}/notes", agent=actor, body={"body": "Called the user back. [API TEST]"})
        check("add note -> 201", st == 201, f"{st} {d}")
        st, d = s("PATCH", f"/cases/{case_id}/incident", agent=actor, body={"transaction_reference": "412345678901"})
        check("edit incident (UTR)", st == 200, f"{st} {str(d)[:120]}")
        st, d = s("POST", f"/cases/{case_id}/status", agent=actor, body={"status": "RESOLVED"})
        check("resolve without note -> 409", st == 409, f"{st} {d}")
        st, d = s("POST", f"/cases/{case_id}/status", agent=actor, body={"status": "RESOLVED", "note": "Guided the user to 1930. [API TEST]"})
        check("resolve with note", st == 200 and d.get("status") == "RESOLVED", f"{st}")
        st, d = s("POST", f"/cases/{case_id}/status", body={"status": "IN_PROGRESS", "note": "reopen for test"})
        check("supervisor reopens", st == 200 and d.get("status") == "IN_PROGRESS", f"{st} {str(d)[:120]}")
        st, d = s("POST", f"/cases/{case_id}/assign", body={"agent_handle": None, "reason": "api test unassign"})
        check("supervisor unassigns -> NEW", st == 200 and d.get("status") == "NEW", f"{st} {str(d)[:120]}")
        st, d = s("GET", "/trends")
        check("GET /trends", st == 200, str(st))
        st, d = s("GET", "/observations")
        check("GET /observations", st == 200, str(st))

        if args.dashboard:
            print("\n6. Dashboard (proxy to the support API; key added server-side)")
            dash = args.dashboard.rstrip("/")
            st, _ = call("GET", dash + "/healthz")
            check("dashboard /healthz", st == 200, str(st))
            st, d = call("GET", dash + "/api/overview", headers={"X-Support-Agent": "demo.supervisor"})
            check("dashboard /api/overview (real data)", st == 200 and d.get("total_cases", 0) >= 1, f"{st}")
            st, d = call("GET", dash + f"/api/cases/{case_id}", headers={"X-Support-Agent": "demo.supervisor"})
            check("dashboard /api/cases/{id}", st == 200 and d.get("id") == case_id, f"{st}")
            st, _ = call("GET", dash + "/api/../health", headers={"X-Support-Agent": "demo.supervisor"})
            check("dashboard blocks path tricks", st in (400, 404), str(st))

    print(f"\nRESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    for name in FAILED:
        print(f"  FAILED: {name}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
