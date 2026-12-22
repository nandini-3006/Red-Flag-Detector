# LangGraph integration + Redis + Celery + Docker: report

Written for: the Red Flag Detector team (developers who will run, review or extend the backend).
Testing steps are in [langgraph-testing-guide.md](langgraph-testing-guide.md). Diagrams are Mermaid.

## 1. Architecture

```mermaid
flowchart LR
  WA[WhatsApp / Kipps<br/>for now: scripts/chat.py] -->|POST /api/v1/message| API[FastAPI api]
  API --> SVC[Agent3Service.handle]
  SVC -->|1 reply cache: duplicate webhook?| R[(Redis<br/>cache only)]
  SVC -->|2 SELECT ... FOR UPDATE| PG[(PostgreSQL<br/>conversations = source of truth)]
  SVC -->|3 run one turn| G[LangGraph graph]
  G -->|checkpoint per turn| CP[(LangGraph checkpoint<br/>Postgres tables)]
  SVC -->|4 commit, then| R
  SVC -->|5 enqueue| Q[Celery queue on Redis]
  Q --> W[worker] ; B[scheduler / beat] --> Q
  DASH[dashboard] -->|/api/v1/support/*| API
```

- **PostgreSQL `conversations` table is the source of truth** (history, Panic Mode progress, facts, summary). The
  row lock (`SELECT … FOR UPDATE`) is the only lock: one message per conversation is processed at a time.
- **The LangGraph checkpoint records each turn's graph run** (`thread_id` = hashed conversation key). It holds only
  redacted JSON; services and the raw message are passed through LangGraph's runtime `context`, which is never stored.
  If the checkpoint and the table ever disagree, the table wins.
- **Redis is a cache**: history, state and summary of recent conversations, and replies to already-processed
  message ids. Everything in Redis can be rebuilt from PostgreSQL.
- **Celery** runs background jobs; a chat reply never waits for a job.

## 2. Nodes and edges

The graph follows the team's architecture diagram (Conversation Manager → "Agents 1 & 2 already ran?" →
Triage → Investigation → Save Findings / Reuse Saved Findings → Decide Action → Next Action).

```mermaid
flowchart TD
  S([Incoming message]) --> L[load_conversation] --> CM[conversation_manager<br/>Agent 3: Conversation Manager]
  CM -->|"Agents 1 & 2 needed (new story / emergency)"| T[run_triage<br/>Agent 1]
  CM -->|"already ran: follow-up, small talk, Panic answer"| RU[reuse_findings]
  T --> I[run_investigation<br/>Agent 2]
  I --> SF[save_findings]
  SF --> D[decide_action<br/>Agent 3: Decide Action]
  RU --> D
  D -->|new suspicious evidence, once per message| I
  D -->|normal response| R[respond]
  D -->|Panic Mode| IC[incident_collector]
  D -->|human handoff| SC[support_case<br/>Create / Update Support Case]
  R -->|case already open| SC
  R -->|no case| SV
  IC --> SC
  SC --> SV[save_state] --> E([END])
```

| Node | Does |
|---|---|
| `load_conversation` | Incoming message: loads the locked conversation; history from Redis if its version equals `message_count`, else from the DB (and rebuilds the cache). |
| `conversation_manager` | Agent 3's Conversation Manager: route + whether Agent 1 must run (new story or emergency words → yes; follow-ups, small talk, Panic Mode answers → reuse); facts + summary; notes if a case is already open. |
| `run_triage` | Agent 1. Sets the reply language. Always followed by Agent 2. |
| `run_investigation` | Agent 2 against the stored reports. Failure = a note, never a crash. |
| `save_findings` | This turn's Agent 1/2 results become the conversation's saved findings. Evidence checked during Panic Mode goes to `facts.evidence_checks` and never replaces the incident's investigation. |
| `reuse_findings` | Agent 1 skipped: carries the saved intent only (never old emergency signals, so a finished incident cannot restart itself). |
| `decide_action` | New suspicious evidence not yet checked in this message → Agent 2 (once), then decides again. Otherwise the deterministic Action Selector: NORMAL / PANIC / HANDOFF. |
| `respond` | Reply (Gemini with deterministic fallback) using the conversation summary. Agent 2's verdict line is shown only for messages that are something to check. |
| `incident_collector` | Panic Mode: start / resume / validated answers / new evidence without losing progress. |
| `support_case` | Create / update the support case (SAVEPOINT). Writes the handoff reply for a handoff. Reached from handoff, Panic Mode, and a normal reply when a case is already open. |
| `save_state` | Saves history, state, facts, summary (reply redacted in the checkpoint). |

## 3. Routing logic (controller, in order)

1. User asks for a human → `human_request` (no Agent 1/2).
2. Panic Mode active: control words / "show draft" → `workflow_control`; new links/numbers/UTRs → `workflow_evidence` (Agent 2 only); otherwise → `workflow_answer` (answer to the current question, no agents).
3. Fresh harm (money lost, OTP shared…) → `emergency_report`: **Agent 1 always runs** (safety invariant).
4. Bot asked "did you share X?" and user says yes → `harm_confirmed` (Agent 1 on a restated message); "no" → `follow_up` (denial recorded).
5. New indicators (link, phone, UPI id) → `new_evidence`: Agent 1 + Agent 2.
6. Small talk → `smalltalk` (no agents).
7. Short answer to a bot question with no new signals → `follow_up` (no agents).
8. Anything else → `new_message`: Agent 1, then Agent 2 if Agent 1 needs it.

Example (the SBI call): "Someone called saying they are from SBI" → `new_message`; "They asked for my OTP" →
`follow_up`, reply *"Did you share the OTP?"*; "No" → `follow_up`, fact *did NOT share OTP*; later message with a link →
`new_evidence`, Agent 2 says SUSPICIOUS, and the reply does not ask about the call again.

## 4. Redis key design

| Key | Value | TTL |
|---|---|---|
| `conversation:{hash}:history` | list of the last `REDIS_HISTORY_TURNS` turns (redacted) | `REDIS_TTL_SECONDS` (7 days) |
| `conversation:{hash}:state` | `{"v": version, …}` light metadata | same |
| `conversation:{hash}:summary` | rolling summary text | same |
| `conversation:{hash}:reply:{sha256(message_id)}` | reply already sent for that message id | 24 h |
| `lock:intel-collection` | Celery job lock (SET NX) | 3 h |

- `{hash}` is the salted conversation hash, never a phone number.
- Version = `conversations.message_count`. On a mismatch, the cache is ignored and rebuilt from the DB.
- Updates run only after the DB commit (WATCH/MULTI). A conflict deletes the keys.
- A 30-second circuit breaker skips Redis after a failure.
- No OTP/PIN is ever cached: the text is redacted before storage.

## 5. PostgreSQL / checkpoint design

- New nullable columns `conversations.facts` (JSON) and `conversations.summary` (text), added by the existing automatic migration.
- `LANGGRAPH_CHECKPOINT=auto` selects the checkpointer:
  - PostgreSQL → `PostgresSaver` (own pool, its own `checkpoints*` tables)
  - SQLite → a separate `<db>.langgraph.sqlite` file
  - otherwise → memory
- `LANGGRAPH_CHECKPOINT=off` disables checkpoints. `LANGGRAPH_CHECKPOINT_URL` can point to another database.
- One checkpoint per turn (`durability="exit"`). Old threads are deleted by `prune_checkpoints` after `LANGGRAPH_CHECKPOINT_RETENTION_DAYS`.
- Setup: `python -m app.graph.checkpointer setup` (the compose `init` service runs it).
- Verified: the raw message and services are not in the checkpoint; a test confirms that no OTP is stored there.

## 6. Recovery and failure handling

| Failure | Behaviour |
|---|---|
| Redis down / slow (0.5 s timeout) | Reads the DB, reply still sent; circuit breaker skips Redis 30 s. `/health/details` shows `redis: error`. |
| Redis stale / lost | Version mismatch → read DB → cache rebuilt. |
| Duplicate webhook | Redis reply cache; if Redis is down, the DB duplicate check (message id in history). |
| PostgreSQL down | Cache invalidated; the graph runs stateless (no memory) and the reply is still sent, `persisted=false`. |
| Checkpoint write fails | Ignored when the turn already reached `save_state` (the table is the truth). |
| Gemini down / no key | Deterministic replies and rule-based triage. |
| Agent 2 error | Note in the turn; reply without the verdict. |
| Worker / broker down | `enqueue` returns False after a short timeout; the chat reply is unaffected. |
| Production without a salt | API refuses to start. |

## 7. Workers (Celery)

- Broker: `CELERY_BROKER_URL`, falling back to `REDIS_URL`. JSON messages only, no result backend, `acks_late`, prefetch 1.
- Jobs:
  - `collect_intelligence`: beat, every `INTEL_COLLECTION_INTERVAL_MINUTES`, Redis lock
  - `refresh_trends`
  - `prune_checkpoints`: beat, daily
  - `notify_support_case`: queued when a case is created or becomes critical; it writes a `notification_queued` case event. The channel is log-only for now; retries 3 times.
- Compose: `worker` (`celery … worker`, ping healthcheck) and `scheduler` (`celery … beat`).

## 8. Frontend

- **No user chat page** (your decision: WhatsApp integration comes later). For testing, `scripts/chat.py` is a terminal
  chat that sends exactly what Kipps would send. `--debug` shows the route, graph path, which agents ran, cache status,
  Panic progress and case.
- **Dashboard**: unchanged apart from "What Agent 3 knows: …" (the conversation summary) on the case page. No login (your decision).

## 9. Docker Compose

Services:
- `db`: Postgres + pgvector
- `init`: schema and checkpoint setup
- `redis`: 7.4, AOF, `maxmemory` with `volatile-lru`
- `api`
- `worker`
- `scheduler`
- `dashboard`

Health checks exist for db, redis, api, worker and dashboard. Redis and Postgres have no published ports. The API and the dashboard are bound to 127.0.0.1. `docker compose config` validates.

## 10. Changed files

**New:**
- `app/graph/` (`state.py`, `nodes.py`, `builder.py`, `checkpointer.py`)
- `app/services/conversation_controller.py`, `conversation_cache.py`
- `app/tasks/` (`__init__.py`, `celery_app.py`, `jobs.py`)
- `scripts/chat.py`, `scripts/test_all_apis.py`
- this report and the testing guide

**Changed:**
- `app/services/agent3_service.py` (rewritten around the graph); `app/graph/` restructured to the architecture diagram (Agent 2 always after Agent 1, save / reuse findings, once-per-message evidence loop, one support-case node)
- `app/config.py`, `app/main.py` (`/health/details`, salt guard, checkpointer warm-up)
- `app/db/models.py`, `app/schemas/agent3.py`
- `app/services/conversation_store.py`, `agent3_messages.py`, `complaint_generator.py` (category-only matches no longer cited as evidence), `support_case_service.py`
- `app/agents/incident_collector.py` (`add_evidence`; answer validation: a reply to the wrong question is filed under the right one, never saved where it does not fit), `response_agent.py`, `app/prompts/response_prompt.py`
- `app/routes/support.py`: write endpoints commit before answering. This fixes a race found by the API test: the next click could see old data.
- `dashboard/static/js/views/case.js`
- `docker-compose.yml`, `.env.example`, `requirements.txt`
- `scripts/test_agent3.py`
- `README.md`, `docs/file-guide.md`, `agent3-report.md`

## 11. Environment variables (new)

| Variable | Default | Meaning |
|---|---|---|
| `LANGGRAPH_CHECKPOINT` | `auto` | `auto`/`postgres`/`sqlite`/`memory`/`off` |
| `LANGGRAPH_CHECKPOINT_URL` | empty | separate DB for checkpoints (default: `DATABASE_URL`) |
| `LANGGRAPH_CHECKPOINT_RETENTION_DAYS` | 90 | pruning age |
| `REDIS_URL` | empty | empty = no cache |
| `REDIS_HISTORY_TURNS` / `REDIS_TTL_SECONDS` / `REDIS_SOCKET_TIMEOUT_SECONDS` | 20 / 604800 / 0.5 | cache size, lifetime, timeout |
| `CELERY_BROKER_URL` | empty | falls back to `REDIS_URL` |
| `WORKER_CONCURRENCY`, `REDIS_MAXMEMORY` | 2, 256mb | compose only |
| `CONVERSATION_SUMMARY_MAX_CHARS` | 600 | summary length |
| `CONVERSATION_HASH_SALT` | (none) | **required in production** |
| `DASHBOARD_PUBLIC_URL` | `http://127.0.0.1:8081` | case link sent to the user (`<url>/#/cases/<id>`); empty = no link. **The dashboard has no login, so anyone with the link can read every case** (a startup warning is logged in production) |

## 12. Commands

```powershell
.\.venv\Scripts\python -m app.graph.builder                 # graph as Mermaid
.\.venv\Scripts\python -m app.graph.checkpointer setup      # create checkpoint tables
.\.venv\Scripts\python -m app.graph.checkpointer status
.\.venv\Scripts\python scripts\test_agent3.py               # 80 offline checks
.\.venv\Scripts\python scripts\chat.py --debug --demo all   # scripted conversations against a running API
.\.venv\Scripts\python scripts\test_all_apis.py --key <SUPPORT_API_KEY> --dashboard http://127.0.0.1:8080
docker compose up --build
docker compose exec api python -m app.demo.seed_support
docker compose exec redis redis-cli --scan --pattern 'conversation:*'
```

## 13. Verification results (only checks that were actually run)

All on scratch SQLite databases in the scratchpad, Gemini off, Redis = fakeredis unless stated.

| Check | Result |
|---|---|
| `scripts/test_agent3.py` (Agent-run matrix, SBI memory, evidence in Panic Mode, Redis hit/rebuild/down/duplicate, checkpoints, no OTP in checkpoints) | 123/123 PASS (incl. Panic Mode answer validation and corrections of earlier answers, the diagram's graph paths, findings merge, case-link rules, Agent 2 scam patterns) |
| `scripts/test_all_apis.py` against a live scratch API + dashboard over HTTP (all endpoints incl. observations, support actions, 401/403/409 cases, dashboard proxy) | 41/41 PASS; 5 repeated runs after the commit fix, no failures, 0 tracebacks |
| Support regression `verify_m2.py` (after the commit fix, rerun after the case-link change) | 98 PASS / 0 FAIL |
| Live digital-arrest chat through `chat_web.py` (embeddings on, Gemini on) | Agent 2 93/100 KNOWN_SCAM, 3 matched reports; case RFD-000030 critical; link in the case note, draft and confirmation; "give me the link of my complaint" keeps 93/100 |
| Live `chat.py --demo all` over HTTP | SBI, panic + evidence, forwarded scam, handoff, Hindi: expected routes and paths |
| 6 parallel messages, same user | all 200, one case |
| Celery tasks (eager) + beat schedule + `celery report` | OK |
| Demo seed | 8 cases, intelligence tables unchanged, rerun idempotent |
| Production salt guard, `/health/details` | OK |
| `compileall`, `node --check` on dashboard JS, `docker compose config` | OK |

**Not verified here:**
- a real Redis server
- a real Celery worker and beat with a broker
- PostgresSaver on PostgreSQL / pgvector
- `docker compose up` (Docker Desktop's engine returns errors on this machine)
- the Kipps webhook end to end
- live Gemini through the graph

## 13b. Agent 2 scoring and case-link update

- **Why a case showed SAFE 0/100:** the user's last message ("give the link of my complaint") was checked by Agent 2,
  which correctly found nothing, and that empty result replaced the saved findings; its Agent 1 result also replaced
  the case's urgency. Now `merge_findings` keeps the saved findings when a new check is SAFE / unknown or weaker, and
  the support case keeps the most urgent Agent 1 result.
- **Scam patterns** (`risk_analyzer_agent.SCAM_PATTERNS`): digital arrest, account block / KYC, utility
  disconnection, task job, prize fee, investment, refund trick. A complete scheme adds up to 20 points; found by
  the rules it sets a minimum of 60. Non-official links and phone numbers count towards a scheme.
- **New rule phrases** (`taxonomy.py`): secrecy ("must not tell anyone", "told me not to tell") and payment to a
  "safe / RBI / verification account".
- Measured without Gemini or embeddings (same 12 messages): 7 scam messages went from 31-88 to 60-100; the 5
  harmless messages kept their scores (0, 38, 32, 15, 0).
- **Case link:** `DASHBOARD_PUBLIC_URL`; added ONLY when the complaint draft is displayed and when the user asks for
  the case / dashboard link (also in the middle of Panic Mode: the pending question is repeated after it). Case
  creation (Panic Mode start, handoff) shows only the RFD reference; questions and the confirmation have no link.
- **Corrections in Panic Mode:** "sorry hdfc", "I meant HDFC", "not SBI, HDFC" or "HDFC bank" (when it does not answer
  the current question) update the earlier answer (bank, amount, date/time, payment method, UTR, scammer ID); the
  current question stays pending and no failed attempt is counted. Also works while the draft is being reviewed.
- **Debug output:** `/api/v1/agent3` now also returns `investigation_detail` (the full Agent 2 result) and
  `saved_findings`; the `chat_web.py` sidebar shows them (risk factors with points, tactics, indicators, every
  matched report, evidence, confidence notes, raw JSON) next to the full Agent 1 result.

## 13c. Case notifications and follow-ups (n8n, simulated delivery)

- **Outbox:** `case_notifications` table (unique `dedupe_key`, `simulated` flag, pending → sending → delivered /
  failed). Written by `support_case_service` in the same transaction as the case change.
- **Events:** case created (on creation) · human assigned (claim / assign, per agent) · "being investigated"
  (status becomes IN_PROGRESS, once per investigation round) · human responds (`POST /support/cases/{id}/reply`,
  dashboard "Message to user") · resolved (once per resolution) · follow-up due / one reminder.
- **Follow-ups:** `support_cases.follow_up` (JSON). Scheduled at creation (`FOLLOW_UP_FIRST_HOURS`, 24), one reminder
  after `FOLLOW_UP_REMINDER_HOURS`, then `no_response`. Question by category / industry; the money question only
  when a loss is recorded. Stopped on resolution or opt-out (an opt-out carries over to the chat's next case);
  a reopen starts one new round.
- **Replies:** Agent 3 (`graph/nodes.py`) recognises the answer (yes / no by question, "got my money back", "still
  …", "stop") even when Panic Mode is unfinished (its question is repeated after). `support_case` records it; "help"
  sets `needs_attention` and writes a `follow_up_needs_help` event with the team.
- **n8n:** claims pending rows and marks them delivered (NoOp = simulated delivery), calls `run-due` every 15 min.
  The backend decides everything; no webhooks; no case data in n8n.
- **Verification:** `scripts/test_notifications.py` 70/70; live over HTTP (test chat + dashboard proxy + automation
  API with the key, the same calls n8n makes): all 6 types created and delivered, follow-up + "still need help"
  recorded and shown in the dashboard. Not verified: a running n8n instance importing the workflow files.

## 14. Production gaps

- The dashboard and support API have no login. This was your choice for now; access uses a shared key plus a trusted agent handle.
- Notifications are log-only: no SMS, email or WhatsApp channel yet.
- The checkpoint write is not in the same transaction as the conversation row. The table wins, but a checkpoint can be missing for a turn.
- Redis has no password and is reachable only on the internal compose network. Add `requirepass` / TLS for managed deployments.
- The Postgres checkpointer, a real Redis server and Celery were not run in this environment (see section 13).
- The SQLite checkpoint file is for development only.
