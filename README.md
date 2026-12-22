# Red Flag Detector (backend)

This is a FastAPI backend for the Red Flag Detector WhatsApp assistant. Kipps.AI calls it through a small gateway.
It contains **Agent 1 (Triage)**, **Agent 2 (Investigation & Risk)** with its Scam Intelligence Platform, and **Agent 3 (Response, Panic Mode, conversation state)**: Milestone 1, see [implementation-prompts/checkpoint-01.md](implementation-prompts/checkpoint-01.md). Milestone 3 adds the **Human Support Dashboard** and demo data (see [implementation-prompts/final-delivery-report.md](implementation-prompts/final-delivery-report.md)). Milestone 2 adds **human support cases** (routing to simulated demo teams, support API, observations and trend reports): see [implementation-prompts/checkpoint-02.md](implementation-prompts/checkpoint-02.md).

## WhatsApp through Kipps: the gateway

[app/kipps_gateway.py](app/kipps_gateway.py) is a separate small app with one chat route, `POST /api/v1/kipps`. It is the
only part exposed through ngrok. Body `message` and
`session_id` (from our previous answer; empty the first time), optionally `user_id` (the WhatsApp number) and
`message_id`. It answers `{"reply", "reply_2", "remembered", "session_id", "rfd_contact"}`: `reply_2` is filled only
when the text is over 4,096 characters, `remembered: false` means no usable phone number arrived. Kipps must save
`session_id` and send it with the next message; a missing, invalid or unknown id starts a new, separate conversation.
`rfd_contact` is saved on the Kipps contact (Update Contact box), so notifications can find the person later.

1. `powershell -ExecutionPolicy Bypass -File scripts\start_kipps.ps1` (port 8000).
2. In another window: `ngrok http 8000`. In the Kipps API / Webhook box use `https://<ngrok address>/api/v1/kipps`.

Optional password: set `MESSAGE_API_KEY` in `.env` and send it from Kipps in the header `X-Api-Key`. Without it, anyone
who knows the ngrok address can send messages as any phone number, so set it before real users.

Test without Kipps: `.venv\Scripts\python scripts\test_kipps.py`.

## Chat endpoint for our own tools

`POST /api/v1/message`

Request (`message` is required; everything else is optional and backwards-compatible):

```json
{ "message": "Maine OTP de diya aur 20000 kat gaye", "user_id": "<phone number>", "message_id": "<message id>" }
```

| Field | Purpose |
|---|---|
| `user_id` | Lets Agent 3 remember the conversation (incident details, pending question). Stored only as a salted hash. |
| `conversation_id` | Used instead of `user_id` when no user id is available. |
| `message_id` | Webhook retries with the same id get the stored reply instead of being processed twice. |
| `context` | Earlier turns, only if the caller has them (the stored history is used otherwise). |

The response always has the same shape: `{"reply": "..."}`.

- `TRIAGE_ENABLED=false` (the default) gives the Day 1 behaviour: `"hello"` if the message contains `hi`, otherwise `"I received your message."`.
- `TRIAGE_ENABLED=true` and `AGENT3_ENABLED=true` (default): Agent 1 -> Agent 2 (when the message needs checking) -> Agent 3 Action Selector -> normal reply / **Panic Mode** (fixed emergency steps, then one question at a time to build a complaint draft the user reviews) / human handoff note. The conversation is saved in the database.
- `AGENT3_ENABLED=false`: Agent 1 only, with the old fixed-reply adapter ([app/services/triage_reply_adapter.py](app/services/triage_reply_adapter.py)).
- Without `user_id`/`conversation_id` Agent 3 still answers (including emergency steps), but cannot remember the conversation.

Errors: `422` means the body is invalid. With triage enabled, unexpected failures still return a `reply` (containing the 1930 helpline) instead of a `500`, so the WhatsApp flow never breaks.

Other endpoints:
- `GET /health` returns `{"status": "ok"}`.
- `POST /api/v1/triage` returns Agent 1's structured classification. It's for debugging only and returns `404` unless `TRIAGE_DEBUG_ENDPOINT=true`.
- When Agent 3 enters Panic Mode or the user asks for a human, a **support case** is opened (one open case per conversation; later messages update it) and routed to a team. The handoff reply gives the case reference (e.g. `RFD-000012`) and still points to 1930, because humans do not reply inside WhatsApp yet.
- `/api/v1/support/*`: the support-team API (overview, case list with filters, case detail, conversation, claim, assign, priority, status, notes, incident edits, teams, agents, observations, trends). `404` unless `SUPPORT_API_ENABLED=true`; needs `SUPPORT_API_KEY` (header `X-Support-Key`) and a demo agent handle (header `X-Support-Agent`, e.g. `demo.supervisor`). Demo-level access control only. Example:
  `curl -H "X-Support-Key: $KEY" -H "X-Support-Agent: demo.supervisor" "http://127.0.0.1:8000/api/v1/support/cases?status=NEW&priority=critical"`
- `POST /api/v1/agent3` (same body as `/message`) returns the full Agent 3 result: action, reasons, triage, Agent 2 summary, workflow status, pending question, collected details, complaint draft. `404` unless `AGENT3_DEBUG_ENDPOINT=true`.

### Test Agent 3

```powershell
.\.venv\Scripts\python scripts\test_agent3.py          # 123 PASS/FAIL checks, temporary SQLite DB, Gemini off
.\.venv\Scripts\python scripts\test_notifications.py  # 70 checks: case notifications + follow-ups (no n8n needed)
.\.venv\Scripts\python scripts\test_multilingual.py   # 155 checks: six languages + voice URLs (no speech models needed)
.\.venv\Scripts\python scripts\test_speech.py         # the real speech model (speech service must be running)
.\.venv\Scripts\python scripts\test_agent3.py --verbose  # also print every reply
```

Full Agent 3 report, flowcharts and manual test steps: [implementation-prompts/agent3-report.md](implementation-prompts/agent3-report.md).

## LangGraph conversation flow, Redis, Celery (current architecture)

Every WhatsApp message (`/api/v1/message`, `/api/v1/agent3`) runs through **one LangGraph graph** ([app/graph/](app/graph/)).
Agent 3's Conversation Manager reads every message first. If Agents 1 & 2 must look at it (new story, emergency)
Agent 1 runs, always followed by Agent 2, and the findings are saved; otherwise the saved findings are reused.
Agent 3 then decides the next action (new suspicious evidence goes to Agent 2 once first) and one branch runs.

```
load_conversation -> conversation_manager --needed--> run_triage -> run_investigation -> save_findings -> decide_action
                                          --already ran--> reuse_findings -----------------------------> decide_action
decide_action --new evidence (once)--> run_investigation -> save_findings -> decide_action
              --normal--> respond [-> support_case if a case is open] -> save_state
              --panic---> incident_collector -> support_case -> save_state
              --handoff-> support_case -> save_state
```

- **PostgreSQL `conversations` table = source of truth** (history, Panic Mode progress, facts, summary).
- **LangGraph checkpoint** = a record of each turn's graph run (`thread_id` = hashed conversation key). `LANGGRAPH_CHECKPOINT=auto`
  uses PostgresSaver on Postgres, else a separate `<db>.langgraph.sqlite`; `off` disables it. Note: `auto` creates the
  checkpoint tables in the configured database on start.
- **Redis = cache only** (`conversation:{hash}:history|state|summary`, duplicate-webhook replies). Optional: if it is
  down the API reads PostgreSQL and keeps working (`GET /health/details` shows each part).
- **Celery** (`worker` + `scheduler` services): intelligence collection, checkpoint pruning, case notifications (log only).

```powershell
.\.venv\Scripts\python -m app.graph.builder                    # print the graph as Mermaid
.\.venv\Scripts\python -m app.graph.checkpointer status        # which checkpointer is used
.\.venv\Scripts\python scripts\chat_web.py --api http://127.0.0.1:8001 --dashboard http://127.0.0.1:8081   # browser test chat: http://127.0.0.1:8095
.\.venv\Scripts\python scripts\chat.py --debug                  # terminal chat (stand-in for WhatsApp)
.\.venv\Scripts\python scripts\chat.py --debug --demo all       # scripted conversations: SBI call, panic + evidence, handoff, Hindi
.\.venv\Scripts\python scripts\test_all_apis.py --key <SUPPORT_API_KEY> --dashboard http://127.0.0.1:8080   # every API
```

Step-by-step testing guide: [implementation-prompts/langgraph-testing-guide.md](implementation-prompts/langgraph-testing-guide.md).
Full design report: [implementation-prompts/langgraph-integration-report.md](implementation-prompts/langgraph-integration-report.md).

## Case notifications and follow-ups (n8n, simulated delivery)

Case events queue a message for the user in the `case_notifications` outbox (same transaction, duplicate-safe):
case created · human assigned · human responds (dashboard "Message to user") · being investigated · resolved ·
follow-up due. About 24 h after a case opens the user is asked a question that fits the case (money back?
still getting threats? SIM restored? order/refund received? account secured? ...), with at most one reminder.
Answers typed in the chat are recorded on the case ("still need help" goes to the case's team); follow-ups stop
on resolution or "stop". **No WhatsApp and no Kipps yet:** n8n (`n8n/workflows/*.json`, see `n8n/README.md`)
claims pending messages and marks them delivered (simulated) and calls `run-due` on a schedule; it calls
`/api/v1/automation/*` with `X-Automation-Key` (= `AUTOMATION_API_KEY`). In the test chat the 📣 panel previews
all six messages, simulates events (labelled SIMULATED, the case is never changed), runs due follow-ups with the
clock moved forward and delivers pending messages, which then appear as 📣 bubbles.

## Languages

English, Hindi, Hinglish (Hindi in Roman letters), Marathi, Tamil and Bengali. The bot answers in the language of the
message and keeps it for short or unclear messages ("ok", "SBI"). Users can write "reply in Tamil" / "हिंदी में बात करो"
at any point, or the caller sends `"language": "ta"` (`en hi hinglish mr ta bn`, `auto` = follow the messages again);
an explicit choice wins until the next one. Switching repeats the open question in the new language and changes nothing
else. Panic Mode, complaint draft, handoff, notifications and follow-ups use the same language; links, numbers, UPI IDs,
UTRs and case IDs are never translated. Amounts written in words ("वीस हजार") are asked again instead of guessed.

## Voice messages (optional, local)

Users can speak in any of the languages; the bot understands the voice note and **replies in text**. `speech/` is a
separate local service with its own Python 3.12 environment that runs Faster-Whisper (large-v3-turbo, int8). Audio
never leaves the computer and is never stored; the transcript is then handled like typed text (including Gemini, if
enabled).

```powershell
# once: environment and model (about 1.6 GB)
cd speech
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\hf download deepdml/faster-whisper-large-v3-turbo-ct2 --local-dir models/whisper-large-v3-turbo
# every time
.\.venv\Scripts\python -m uvicorn service:app --host 127.0.0.1 --port 8096
```

Set `VOICE_ENABLED=true` for the API. The test chat then shows 🎤 (record) and 📎 (audio file).

| URL | What it does |
|---|---|
| `POST /api/v1/voice/transcribe` | audio -> text. Saves nothing. |
| `POST /api/v1/voice/message` | audio -> text -> the same pipeline as `/message` -> text reply. |
| `GET /api/v1/voice/health` | speech service and model |

The body is the audio itself (WebM, OGG/Opus, MP3, M4A, WAV; up to 5 MB / 2 minutes). Headers: `Content-Type`,
`X-User-Id` or `X-Conversation-Id`, `X-Message-Id`, `X-Channel`, `X-Language`.
With `needs_confirmation: true` nothing was processed: show the transcript and send the checked text to `/message`.
This happens for amounts, numbers and banks, for every answer in Panic Mode, for unclear speech, and always for
Marathi and Bengali. Measured with synthetic voices: without a chosen language, Marathi and Bengali speech is taken
for Hindi, so let the user choose the language first.

## Human Support Dashboard (Milestone 3)

A separate web app in [dashboard/](dashboard/) (own Dockerfile and compose service). It talks only to the FastAPI support API; the API key stays on the dashboard server and never reaches the browser.

```powershell
# 1. In .env: SUPPORT_API_KEY=<long random value>   (python -c "import secrets; print(secrets.token_hex(32))")
docker compose up --build                     # db, init, redis, api, worker, scheduler, dashboard
# 2. Optional demo cases (development only, idempotent, refused when APP_ENV=production):
docker compose exec api python -m app.demo.seed_support
# 3. Open http://127.0.0.1:8080  (DASHBOARD_PORT changes the port)
```

Without Docker: run the API with `SUPPORT_API_ENABLED=true` and `SUPPORT_API_KEY=...`, then
`$env:BACKEND_URL="http://127.0.0.1:8000"; $env:SUPPORT_API_KEY="..."; python dashboard/server.py` (port 8080).

Pick the acting agent in the sidebar (demo identities such as `demo.supervisor`, `demo.bank.mh1`); the backend decides what each agent may do. Pages: overview, cases (filters + pagination), case detail (evidence, Agent 1/2 results, supporting intelligence, Panic Mode fields, complaint draft, conversation, notes, audit trail) and actions (claim, assign, priority, status, notes, incident edits). The dashboard has no login of its own; keep it on 127.0.0.1.

## Agent 1: hybrid triage

| Layer | File | Role |
|---|---|---|
| A. Input normalization | [app/utils/input_normalizer.py](app/utils/input_normalizer.py) | Unicode NFKC, strips invisible/control chars, keeps the original, truncates for the LLM (head and tail), script-based language detection, masking |
| B. Context manager | [app/agents/context_manager.py](app/agents/context_manager.py) | Uses caller-supplied history only. Carries emergencies forward, detects corrections and follow-up questions |
| C. Gemini NLU | [app/services/gemini_service.py](app/services/gemini_service.py), [app/prompts/triage_prompt.py](app/prompts/triage_prompt.py) | `google-genai`, structured output validated by Pydantic, timeout, bounded retries with backoff and jitter, total time budget |
| D. Emergency rules | [app/utils/emergency_detection.py](app/utils/emergency_detection.py) | English, Hinglish, Hindi, Marathi, Bengali and Tamil packs. Handles negation, hypotheticals and quoted lures |
| E/F. Priority and routing | [app/agents/triage_rules.py](app/agents/triage_rules.py) | Deterministic urgency and routing. Rule-detected emergencies override Gemini |
| Agent | [app/agents/triage_agent.py](app/agents/triage_agent.py) | `TriageAgent.run(TriageInput) -> TriageResult`, with no FastAPI dependency |
| Schemas | [app/schemas/triage.py](app/schemas/triage.py) | Enums for intent, urgency, route, language and signal |

Routing:

| Condition | Route |
|---|---|
| Urgency `high`/`critical`, or intent `recover` | `agent_3_urgent` |
| `verify` | `agent_2_investigation` |
| `learn` | `info_response` |
| `grounded` | `trusted_info_response` |
| `chitchat` | `chitchat_response` |
| `unclear` | `clarification` |

If Gemini is not configured or fails, the agent uses deterministic signals. It never labels a message as safe because Gemini failed, and it never drops an emergency the rules detected.

## Setup (Windows, PowerShell)

```powershell
cd red-flag-detector
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   # then edit .env (never commit it)
```

## Run locally

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Try it

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/message -H "Content-Type: application/json" -d '{\"message\": \"Mere account se 5000 rupaye kat gaye\"}'
# With TRIAGE_DEBUG_ENDPOINT=true:
curl.exe -X POST http://127.0.0.1:8000/api/v1/triage -H "Content-Type: application/json" -d '{\"message\": \"I clicked the link but did not enter anything\"}'
```

## Expose temporarily with ngrok

```powershell
ngrok http 8000
```

Use the `https://...ngrok-free.app` forwarding URL plus `/api/v1/message`. Keep `TRIAGE_DEBUG_ENDPOINT=false` while the tunnel is public.
Your ngrok authtoken stays in ngrok's own config file and must never be committed. This setup is for development and demos only.


## Agent 2: Investigation & Risk

`InvestigationService.investigate(InvestigationInput) -> InvestigationResult` ([app/services/investigation_service.py](app/services/investigation_service.py)) takes the
message, Agent 1's `TriageResult` and the context, then runs the Investigator and the Risk Analyzer. See [docs/agent-2-architecture.md](docs/agent-2-architecture.md).

| Part | File |
|---|---|
| Schemas | [app/schemas/investigation.py](app/schemas/investigation.py), [app/schemas/intelligence.py](app/schemas/intelligence.py) |
| Investigator | [app/agents/investigator_agent.py](app/agents/investigator_agent.py) |
| Risk Analyzer | [app/agents/risk_analyzer_agent.py](app/agents/risk_analyzer_agent.py) |
| Collectors (RBI, CERT-In, I4C, PIB via I4C, news) | [app/intelligence/collectors/](app/intelligence/collectors/) |
| Extraction, normalization, indicators | [app/intelligence/extraction.py](app/intelligence/extraction.py), [normalization.py](app/intelligence/normalization.py), [indicators.py](app/intelligence/indicators.py), [taxonomy.py](app/intelligence/taxonomy.py) |
| Embeddings and hybrid search | [embeddings.py](app/intelligence/embeddings.py), [search.py](app/intelligence/search.py) |
| Campaigns | [similarity.py](app/intelligence/similarity.py), [clustering.py](app/intelligence/clustering.py), [campaign_tracker.py](app/intelligence/campaign_tracker.py), [trend_detector.py](app/intelligence/trend_detector.py) |
| User observations (consent-based) | [app/intelligence/observations.py](app/intelligence/observations.py) |
| Database | [app/db/](app/db/) (SQLAlchemy; PostgreSQL with pgvector, or SQLite for a local trial) |
| Scheduler and CLI | [app/intelligence/worker.py](app/intelligence/worker.py) |

Setup:

```powershell
pip install -r requirements.txt
# in .env: DATABASE_URL=postgresql+psycopg://...   (or sqlite:///./data/intel.db for a local trial)
python -m app.intelligence.worker init-db
python -m app.intelligence.worker warmup      # downloads the embedding model once (~470 MB)
python -m app.intelligence.worker collect     # one collection cycle
python -m app.intelligence.worker run         # continuous collection (separate terminal)
python -m app.intelligence.worker status
```

Debug endpoints (each returns `404` unless its flag is on; keep them off on a public tunnel):
- `POST /api/v1/investigate` with `INVESTIGATION_DEBUG_ENDPOINT=true` runs Agent 1, then Agent 2.
- `GET /api/v1/intel/status` with `INVESTIGATION_DEBUG_ENDPOINT=true` shows sources, checkpoints, counts and campaigns.
- `POST /api/v1/observations` with `OBSERVATIONS_ENDPOINT_ENABLED=true` stores a consented, redacted user report.

## Run everything with Docker

`docker compose up --build` starts the whole backend:

| Container | What it runs |
|---|---|
| `db` | PostgreSQL 17 + pgvector. Data persists in the `pgdata` volume. |
| `init` | One-shot: `worker init-db` (tables, vector extension, indexes), then `worker warmup` (downloads the embedding model into the `hf-cache` volume). |
| `api` | FastAPI with Agent 1 and Agent 2 on `http://127.0.0.1:8000`. Starts after `init` succeeds. |
| `worker` | `worker run`: collects scam intelligence on a schedule and updates campaigns. Starts after `init` succeeds. |

Your `.env` is passed to the containers at run time and never copied into the image. Compose sets the database settings itself. Inside Docker, `/api/v1/investigate` and `/api/v1/observations` are on by default, because the API is bound to localhost; set them to `false` in `.env` before any tunnel. Set `OBSERVATION_HASH_SALT` in `.env` so that distinct reporters are counted.

```powershell
docker compose up --build -d          # build and start in the background
docker compose ps                     # status (init shows "exited (0)" when done)
docker compose logs -f api worker     # follow logs
docker compose exec worker python -m app.intelligence.worker status
docker compose exec worker python -m app.intelligence.worker reprocess --dry-run   # what improved rules would recover
docker compose exec worker python -m app.intelligence.worker history                # collect older advisories now
docker compose exec worker python -m app.intelligence.worker explain "message"      # why reports match or not
docker compose exec db psql -U redflag -d redflag
docker compose down                   # stop (keeps the database)
docker compose down -v                # stop and DELETE the database and model cache
```
