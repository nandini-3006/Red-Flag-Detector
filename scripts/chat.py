"""IN SIMPLE WORDS:
A temporary WhatsApp stand-in for testing: you chat with the bot in the terminal, and every message goes to the
REAL backend (the same POST /api/v1/message that Kipps/WhatsApp will call, or /api/v1/agent3 with --debug).
Your test user id is remembered in a small file, so closing and reopening the terminal continues the same
conversation (like WhatsApp). With --debug you see what Agent 3's LangGraph did for each message: the controller's
route, which nodes ran (Agent 1? Agent 2?), the action, Panic Mode progress and the support case.
--demo plays ready-made conversations (test data already filled in) so you can watch the whole flow.
FLOW: you type -> POST {message, user_id, message_id (new uuid), channel} -> backend LangGraph -> reply
WHAT'S INSIDE (technical, in easy words):
- Options: --url (default http://127.0.0.1:8000), --user ID (default: remembered random 'terminal-xxxx' id),
  --new (start a new conversation), --debug (needs AGENT3_DEBUG_ENDPOINT=true),
  --demo NAME | all (sbi-call, panic-evidence, forwarded-scam, handoff, hindi), --pause SECONDS (demo speed).
- Commands while chatting: /new (new user id), /debug (toggle), /id (show user id), /quit.
- Standard library only (urllib); no secrets are stored (only the random test user id).
Run:  .venv\\Scripts\\python scripts\\chat.py --debug
      .venv\\Scripts\\python scripts\\chat.py --debug --demo all"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ID_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "red-flag-detector" / "chat_user_id.txt"

DEMOS: dict[str, dict] = {
    "sbi-call": {
        "about": "Same conversation, no repeating: SBI call -> OTP request -> 'No' -> link (Agent 2 checks it)",
        "messages": [
            "Someone called me claiming to be from SBI.",
            "They asked for my OTP.",
            "No, I did not share it.",
            "They also sent this link: http://sbi-kyc-verify.xyz/login",
        ],
    },
    "panic-evidence": {
        "about": "Money lost -> Panic Mode -> answers -> NEW number mid-way (investigated, progress kept) -> draft -> CONFIRM",
        "messages": [
            "Maine OTP de diya tha aur ab Rs 20,000 kat gaye mere SBI account se, please help",
            "UPI se gaye",
            "UTR 412345678901",
            "Ek aur baat, unhone 9876543210 number se bhi call kiya tha",
            "kal shaam 6 baje",
            "Bank ko call karke card block kara diya",
            "change amount",
            "25000",
            "CONFIRM",
        ],
    },
    "forwarded-scam": {
        "about": "A forwarded scam is checked (Agent 1 + Agent 2) but the user is NOT treated as a victim",
        "messages": [
            "Sir, this is Narcotics Control Bureau. Your Aadhaar is linked to a money laundering case. You are under "
            "digital arrest. Join WhatsApp video call now. Transfer Rs 2,50,000 to the RBI safe account for verification.",
            "What should I do?",
            "Thanks",
        ],
    },
    "handoff": {
        "about": "Human handoff: support case reference; the case appears in the dashboard",
        "messages": [
            "Hi",
            "Someone from Airtel said my SIM will be blocked and asked me to install AnyDesk",
            "I want to talk to a human",
        ],
    },
    "hindi": {
        "about": "Hindi emergency: Panic Mode in Hindi",
        "messages": ["मेरे खाते से पैसे कट गए, किसी ने लिंक भेजा था", "10000", "रद्द"],
    },
}


def _user_id(new: bool) -> str:
    if not new and ID_FILE.exists():
        value = ID_FILE.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = f"terminal-{secrets.token_hex(4)}"
    ID_FILE.parent.mkdir(parents=True, exist_ok=True)
    ID_FILE.write_text(value, encoding="utf-8")
    return value


def _post(url: str, body: dict, timeout: float = 60) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return exc.code, {"error": exc.reason}


def _show_debug(d: dict) -> None:
    c = d.get("controller") or {}
    inv = d.get("investigation") or {}
    case = d.get("support_case") or {}
    path = d.get("graph_path") or []
    agents = []
    agents.append("Agent1:yes" if "run_triage" in path else "Agent1:skipped")
    agents.append("Agent2:yes" if "run_investigation" in path else "Agent2:skipped")
    print(f"   ├ controller : {c.get('route')}  ({'; '.join(c.get('reasons') or [])})")
    print(f"   ├ graph      : {' > '.join(path) or '(duplicate: graph not run)'}")
    print(f"   ├ agents     : {'  '.join(agents)}   cache={d.get('cache')}")
    print(f"   ├ action     : {d.get('action')}  safety={((d.get('decision') or {}).get('safety_level'))}  source={d.get('response_source')}")
    if inv:
        print(f"   ├ Agent 2    : {inv.get('verdict')} risk={inv.get('risk_score')} category={inv.get('scam_category')}")
    if d.get("workflow_status") not in (None, "idle"):
        got = [k for k, v in (d.get("collected") or {}).items() if v.get("status") == "provided"]
        print(f"   ├ Panic Mode : {d.get('workflow_status')}  pending={d.get('pending_question')}  collected={got}")
    if case:
        print(f"   ├ case       : {case.get('case_ref')}  priority={case.get('priority')}  team={case.get('team_code')}  status={case.get('status')}")
    print(f"   └ saved      : persisted={d.get('persisted')}")


def send(base: str, user: str, text: str, *, debug: bool) -> bool:
    body = {"message": text, "user_id": user, "message_id": str(uuid.uuid4()), "channel": "terminal"}
    endpoint = "/api/v1/agent3" if debug else "/api/v1/message"
    started = time.monotonic()
    try:
        status, d = _post(base.rstrip("/") + endpoint, body)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        print(f"   ! backend not reachable at {base} ({exc}). Is the API running?")
        return False
    ms = int((time.monotonic() - started) * 1000)
    if status == 404 and debug:
        print("   ! /api/v1/agent3 is off. Set AGENT3_DEBUG_ENDPOINT=true (or run without --debug).")
        return False
    if status != 200:
        print(f"   ! HTTP {status}: {d}")
        return False
    print(f"\nBot ({ms} ms):\n{d.get('reply')}")
    if debug:
        _show_debug(d)
    return True


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Chat with Red Flag Detector from the terminal (WhatsApp stand-in).")
    ap.add_argument("--url", default=os.environ.get("RFD_API_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--user")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--demo", help="play a ready-made conversation: " + ", ".join(DEMOS) + ", or all")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between demo messages")
    args = ap.parse_args()

    if args.demo:
        names = list(DEMOS) if args.demo == "all" else [args.demo]
        for name in names:
            if name not in DEMOS:
                print(f"unknown demo {name!r}; choose from: {', '.join(DEMOS)}, all")
                return 2
            demo = DEMOS[name]
            user = f"demo-{name}-{secrets.token_hex(3)}"  # a fresh conversation per demo run
            print("\n" + "=" * 100 + f"\nDEMO {name}: {demo['about']}\nuser_id={user}" + "\n" + "=" * 100)
            for text in demo["messages"]:
                print(f"\nYou: {text}")
                if not send(args.url, user, text, debug=args.debug):
                    return 1
                time.sleep(args.pause)
        return 0

    user = args.user or _user_id(args.new)
    print(f"Red Flag Detector terminal chat  (backend {args.url}, user_id={user}, debug={'on' if args.debug else 'off'})")
    print("Commands: /new  /debug  /id  /quit\n")
    debug = args.debug
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text == "/quit":
            return 0
        if text == "/new":
            user = _user_id(True)
            print(f"   new conversation, user_id={user}")
            continue
        if text == "/debug":
            debug = not debug
            print(f"   debug {'on' if debug else 'off'}")
            continue
        if text == "/id":
            print(f"   user_id={user}")
            continue
        send(args.url, user, text, debug=debug)
        print()


if __name__ == "__main__":
    raise SystemExit(main())
