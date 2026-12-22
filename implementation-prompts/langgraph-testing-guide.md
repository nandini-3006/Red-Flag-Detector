# How to test everything (LangGraph flow, all APIs, dashboard)

Written for: you (and teammates) testing the backend by hand. All test data is built in: you only run commands.
Commands are PowerShell, run from the `red-flag-detector` folder. Use **a development database**, never production.

---

## Option A: without Docker (works today)

### A1. One-time: a throw-away database + settings (this terminal only)

```powershell
$env:DATABASE_URL = "sqlite:///./data/test_langgraph.db"   # new file, safe to delete later
$env:TRIAGE_ENABLED = "true"
$env:AGENT3_DEBUG_ENDPOINT = "true"           # /api/v1/agent3 shows the graph path
$env:TRIAGE_DEBUG_ENDPOINT = "true"
$env:INVESTIGATION_DEBUG_ENDPOINT = "true"
$env:SUPPORT_API_ENABLED = "true"
$env:SUPPORT_API_KEY = "local-test-key"
$env:OBSERVATIONS_ENDPOINT_ENABLED = "true"; $env:OBSERVATION_HASH_SALT = "local-obs-salt"
$env:CONVERSATION_HASH_SALT = "local-test-salt"
$env:REDIS_URL = ""                           # no Redis locally: the app uses the database only
# Gemini: leave GEMINI_API_KEY from your .env to test live replies, or set $env:GEMINI_API_KEY="" for fixed replies.
```

### A2. Offline self-test (no server needed): 69 checks

```powershell
.\.venv\Scripts\python scripts\test_agent3.py
```

Expected: `RESULT: 123 passed, 0 failed`.

Case notifications + follow-ups: `.venv\Scripts\python scripts\test_notifications.py` → `RESULT: 70 passed, 0 failed`.
- It uses its own temporary database and a fake Redis.
- It covers which agent runs for which message, the SBI memory example, evidence sent during Panic Mode, Redis hit/rebuild/down/duplicate, and checkpoints.

### A3. Start the API and fill the dashboard with demo cases

```powershell
.\.venv\Scripts\python -m app.demo.seed_support          # 8 labelled demo cases (idempotent)
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Check: open http://127.0.0.1:8000/health/details. You should see:
- `database: ok`
- `redis: not_configured`
- `langgraph_checkpoint: {mode: sqlite, ready: true}`

### A4. Watch the LangGraph conversation happen (2nd terminal)

```powershell
.\.venv\Scripts\python scripts\chat.py --debug --demo all --pause 1
```

Each demo prints, for every message, the reply plus a debug line: the controller route, graph path, whether Agent 1 and Agent 2 ran or were skipped, cache, action, Agent 2 verdict, Panic Mode progress, and the case.

What to look for:

| Demo | Messages (pre-filled) | What should happen |
|---|---|---|
| `sbi-call` | "Someone called me claiming to be from SBI." → "They asked for my OTP." → "No, I did not share it." → a link | The story is remembered: the bot never asks you to repeat it. With Gemini off, turn 2 is `follow_up` (saved findings reused) and the bot asks *did you share the OTP?*; with Gemini on it may rerun Agent 1 → Agent 2. Turn 4: `new_evidence`, `run_triage > run_investigation > save_findings`, SUSPICIOUS. |
| `panic-evidence` | money lost → answers → a **new number** mid-way → time → card blocked → change amount → CONFIRM | Turn 1: `emergency_report`, `run_triage > run_investigation > save_findings > decide_action > incident_collector > support_case` (critical case). Answers: `reuse_findings > decide_action > incident_collector`, no agents. New number: the evidence loop `reuse_findings > decide_action > run_investigation > save_findings > decide_action`, **only Agent 2**, "evidence noted", same question resumes. Ends with the complaint draft and CONFIRM. |
| `forwarded-scam` | a "digital arrest" scam message → "What should I do?" → "Thanks" | Agent 1 + 2 run on the scam text, warning reply, **no** Panic Mode (no money lost); "Thanks" → `reuse_findings`, no agents. |
| `handoff` | "I want to talk to a human" | HUMAN_HANDOFF, reply includes a case reference such as `RFD-0000xx`. |
| `hindi` | Hindi loss report → amount → "रद्द" (cancel) | Panic Mode in Hindi, then cancelled. |

Chat yourself:
- Run `.\.venv\Scripts\python scripts\chat.py --debug`.
- Commands: `/new` starts a fresh conversation, `/debug` toggles the debug line, `/quit` exits.
- Try: *"I got a call from HDFC asking for my card details"*, then *"yes I gave them"*. Expect the route `harm_confirmed` and Panic Mode.

**Memory across a restart:**
- Stop the API (Ctrl+C), start it again, and continue the same chat. The bot still knows the story, because the conversation is loaded from the database.
- The checkpoint file `data/test_langgraph.langgraph.sqlite` keeps one record per turn.
- `python -m app.graph.checkpointer status` shows the mode.

### A4b. Chat in the browser (test-only page) and open the case in the dashboard

```powershell
.\.venv\Scripts\python scripts\chat_web.py --api http://127.0.0.1:8001 --dashboard http://127.0.0.1:8081
```

Open http://127.0.0.1:8095. Pick a scenario on the left, click each step and press Send (or type your own).
The right panel shows the route, the LangGraph path, Agent 1/2 (ran or reused), Agent 2's matching reports,
Panic Mode progress and the support case with an "Open this case in the dashboard" link.

### A5. Every API in one command (3rd terminal; API still running)

Start the dashboard first:

```powershell
$env:BACKEND_URL = "http://127.0.0.1:8000"; $env:SUPPORT_API_KEY = "local-test-key"
.\.venv\Scripts\python dashboard\server.py              # http://127.0.0.1:8080
```

Then, in another terminal:

```powershell
.\.venv\Scripts\python scripts\test_all_apis.py --key local-test-key --dashboard http://127.0.0.1:8080 --with-observation
```

Expected: `RESULT: 41 passed, 0 failed`. It covers:
- health
- `/message`, `/agent3` (graph path), `/triage`
- `/investigate`, `/intel/status`, `/intel/explain`, `/observations`
- a loss report and handoff that create a case
- every support action on that case: claim, priority, note, incident, an invalid status giving 409, resolve without a note giving 409, resolve, reopen, unassign
- 401 and 403 checks
- lists, filters, overview, meta, teams, agents, trends, observations
- the dashboard proxy

### A6. Dashboard by hand (seeded data + your chats)

1. Open http://127.0.0.1:8080 and pick `demo.supervisor` in the sidebar.
2. **Overview**: totals, critical cases, cases by team.
3. **Cases**:
   - Filter by priority `critical`, then by status `NEW`.
   - The 8 demo cases plus the ones from the chat demos (users `demo-handoff-…`, `apitest-…`) are listed.
4. **Open a case**:
   - Evidence, Agent 2 verdict, Agent 1 triage, Panic Mode fields, complaint draft, conversation
   - **"What Agent 3 knows: …"** (the summary built by the graph)
5. **Actions**: switch to the case's team agent (e.g. `demo.bank.mh1`), then try:
   - Claim, change priority, add a note, edit the UTR, resolve (needs a note).
   - Switch to an agent from another team: claim is refused (403).

---

## Option B: with Docker (after Docker Desktop is repaired)

```powershell
# .env: SUPPORT_API_KEY, CONVERSATION_HASH_SALT, POSTGRES_PASSWORD set; optional GEMINI_API_KEY
docker compose up --build -d
docker compose ps                                    # db, redis, api, worker, dashboard "healthy"; init "exited (0)"
docker compose exec api python -m app.demo.seed_support
curl http://127.0.0.1:8000/health/details            # redis: ok, langgraph_checkpoint mode: postgres, celery_broker: ok
```

Then run A4, A5 and A6 unchanged against `http://127.0.0.1:8000` and `:8080`, with `--key <your SUPPORT_API_KEY>`. Additional Docker-only checks:

| Test | Command | Expected |
|---|---|---|
| Redis keys exist (hashed, no phone numbers) | `docker compose exec redis redis-cli --scan --pattern "conversation:*"` | `conversation:<hash>:history/state/summary` |
| TTL is set | `docker compose exec redis redis-cli ttl conversation:<hash>:history` | ≈ 604800 |
| Cache loss is harmless | `docker compose exec redis redis-cli flushall`, then continue a chat | bot still remembers (cache `rebuilt`/`database` in `--debug`) |
| Redis down | `docker compose stop redis`, chat a message, `docker compose start redis` | reply still sent; `/health/details` shows redis error while stopped |
| Checkpoints in Postgres | `docker compose exec db psql -U redflag -d redflag -c "select thread_id, count(*) from checkpoints group by 1"` | one thread per conversation (hashed ids) |
| Worker | `docker compose logs worker` after a handoff | `notify_support_case` received; case timeline shows `notification_queued` |
| Scheduler | `docker compose logs scheduler` | beat sending `collect-intelligence` / `prune-checkpoints` |
| Not exposed | `docker compose ps` | only 127.0.0.1:8000 and 127.0.0.1:8080 are published |

(Adjust the `psql` user/db names to your `.env` if different.)

---

## Cleanup

- Stop servers with Ctrl+C.
- Delete `data/test_langgraph.db` and `data/test_langgraph.langgraph.sqlite`.
- Close the terminal, or clear the `$env:` variables.
- Docker: `docker compose down`. Adding `-v` also deletes the database and Redis volumes.
