# Red Flag Detector: final delivery report (Milestones 1–3)

Details per milestone: [checkpoint-01.md](checkpoint-01.md) (Agent 3, Panic Mode) and [checkpoint-02.md](checkpoint-02.md) (support cases, routing, observations, trends). This report consolidates them and adds Milestone 3 (dashboard, demo data, final integration).

**How to read the status labels below:**
- **Verified** means it was exercised and the result observed. This was done on scratch SQLite copies of the intelligence database, with FastAPI TestClient or a real uvicorn server, and for the dashboard with headless Microsoft Edge.
- **Not verified** means implemented but not run. Each such case says why.

## 1. Existing functionality reused

- **Agent 1 (`TriageAgent`)** and **Agent 2 (`InvestigationService`):** Investigator, Risk Analyzer, hybrid retrieval, and the KNOWN_SCAM corroboration rule. Unchanged.
- **Scam Intelligence Platform:**
  - collectors, worker, campaigns, observations service, taxonomy, indicators (`extract_indicators`, `is_official_domain`)
  - embeddings (`multilingual-e5-small`), pgvector on PostgreSQL
- **Database layer:**
  - `Database.session()`
  - `init_schema()` (create_all + additive `migrate()` + indexes)
  - `worker init-db`
- **Access-control pattern:** feature flags that return 404 when off. The support API follows it.
- **Docker:** the image, the `db` / `init` / `api` / `worker` services, and the `pgdata` / `hf-cache` volumes. All preserved.
- **Milestone 3 reuse:**
  - The dashboard uses only the Milestone 2 support API, plus one new read endpoint (`/meta`).
  - The demo seed runs the real Agent 3 pipeline and the same `CaseActions` class the API uses.

## 2. Files created and modified

### Milestone 1 (Agent 3)
- **Created:**
  - `app/schemas/agent3.py`, `app/agents/action_selector.py`, `app/agents/incident_collector.py`, `app/agents/response_agent.py`
  - `app/prompts/response_prompt.py`
  - `app/services/agent3_service.py`, `app/services/conversation_store.py`, `app/services/complaint_generator.py`, `app/services/agent3_messages.py`
  - `app/utils/secret_redaction.py`
- **Modified:** `app/db/models.py`, `app/config.py`, `app/routes/message.py`, `.env.example`, `docker-compose.yml`, `README.md`.

### Milestone 2 (support cases)
- **Created:** `app/schemas/support.py`, `app/services/industry_classifier.py`, `app/services/case_routing_service.py`, `app/services/support_case_service.py`, `app/routes/support.py`.
- **Modified:**
  - `app/db/models.py`, `app/config.py`, `app/main.py`
  - `app/services/agent3_service.py`, `agent3_messages.py`, `conversation_store.py`
  - `app/schemas/agent3.py`, `app/schemas/intelligence.py`
  - `app/routes/message.py`, `app/routes/investigation.py`
  - `app/intelligence/observations.py`, `trend_detector.py`, `worker.py`
  - `.env.example`, `docker-compose.yml`, `README.md`, `docs/file-guide.md`

### Milestone 3 (dashboard, demo data)

**Created:**

| File | Responsibility |
|---|---|
| `dashboard/server.py` | Starlette server: serves the dashboard. `/api/<path>` proxies to `BACKEND_URL/api/v1/support/<path>` and adds `SUPPORT_API_KEY` server-side. Also: path allow-list, 64 KB body limit, CSP and security headers, `/healthz` |
| `dashboard/Dockerfile`, `dashboard/requirements.txt`, `dashboard/.dockerignore` | Dashboard image (python:3.14-slim, starlette + uvicorn, non-root user, healthcheck) |
| `dashboard/static/index.html` | Page shell: sidebar, main area, toasts |
| `dashboard/static/css/app.css` | Visual system (section 10) |
| `dashboard/static/js/app.js` | Hash router, the "acting as" agent picker, open-case counter |
| `dashboard/static/js/api.js` | API client (`X-Support-Agent`, error mapping, caches for meta/teams/agents) |
| `dashboard/static/js/ui.js` | Safe DOM builder (textContent only), badges, labels, toasts, loading/empty/error states |
| `dashboard/static/js/views/overview.js` | KPIs and breakdowns |
| `dashboard/static/js/views/cases.js` | Filters, table, pagination |
| `dashboard/static/js/views/case.js` | Case detail and every agent action |
| `app/demo/__init__.py`, `app/demo/seed_support.py` | Explicit development-only demo seed command |
| `implementation-prompts/final-delivery-report.md` | This report |

**Modified:**

| File | Change |
|---|---|
| `app/db/models.py` | `SupportCase.is_demo` (nullable boolean, added by the additive migration) |
| `app/config.py` | `APP_ENV` (default `development`) |
| `app/schemas/support.py` | `CaseSummary.is_demo`; `CaseDetail.indicators`, `CaseDetail.conversation_info`; `MetaOut` |
| `app/services/support_case_service.py` | `_case_indicators()`: links/numbers/UPI IDs from the case messages, unverified. `_conversation_info()`: channel, language, counts, workflow; no identity |
| `app/routes/support.py` | `GET /api/v1/support/meta` |
| `docker-compose.yml` | `dashboard` service; `APP_ENV`; `SUPPORT_API_ENABLED` now defaults to true for the local-only API |
| `.env.example`, `README.md`, `docs/file-guide.md` | Dashboard, seed command, new settings |

Every created or substantially modified source file starts with a technical header. Python uses docstrings; JS, CSS, HTML and Dockerfile use comments.

## 3. Models and migrations

| Table | Milestone | Purpose |
|---|---|---|
| `conversations`, `conversation_messages` | 1 | Hashed-identity chat state, redacted messages, workflow state, complaint draft |
| `support_teams`, `support_agents` | 2 | `[DEMO]` routing teams and agent identities |
| `support_cases` | 2 (+ `is_demo` in 3) | One open case per conversation (`open_key` unique), all case data, routing decision |
| `case_notes`, `case_events` | 2 | Internal notes; audit trail |
| `trend_snapshots` | 2 | Persisted trend reports |
| `user_observations` + 4 nullable columns | 2 | `industry`, `region_state`, `region_city`, `impersonated_entities` |

**How migrations run:** they are additive only.
- `Database.init_schema()` runs at API startup when `DB_AUTO_MIGRATE=true`, in `worker init-db` (the compose `init` service), and in the seed command.
- Tables are also created lazily (checkfirst) by `ConversationStore.ensure_tables()` and on the first support-API request.
- Nothing is dropped or rewritten.
- **Verified** on an old-schema copy: the tables were created and the columns added (log: `schema_migrated added_columns=[user_observations.industry, …]`).
- **Not run on PostgreSQL.** The PostgreSQL DDL for the new tables only compiles.

## 4. New and modified API endpoints

| Endpoint | Milestone | Notes |
|---|---|---|
| `POST /api/v1/message` | 1, 2 | Optional `user_id`, `conversation_id`, `message_id`, `channel`, `state`, `city`. The response is still `{reply}` |
| `POST /api/v1/agent3` | 1, 2 | Debug, `AGENT3_DEBUG_ENDPOINT`. Returns the full `Agent3Result`, including `support_case` |
| `POST /api/v1/observations` | 2 | Optional `channel`, `industry`, `state`, `city`. The receipt has `verification_status`, `verified=false`. An unknown consent version returns 400 |
| `GET /api/v1/support/overview`, `/cases`, `/cases/{id}`, `/cases/{id}/conversation`, `/teams`, `/agents`, `/me`, `/observations`, `/trends` | 2 | Read endpoints |
| `POST /api/v1/support/cases/{id}/claim`, `/assign`, `/priority`, `/status`, `/notes`, `PATCH …/incident` | 2 | Actions; rules enforced server-side |
| `GET /api/v1/support/meta` | 3 | Filter options: statuses, priorities, industries, categories, states, incident fields, allowed transitions |
| `GET /api/v1/support/cases/{id}` | 3 | Adds `is_demo`, `indicators`, `conversation_info` |
| Dashboard `GET /healthz`, `GET|POST|PATCH /api/<path>` | 3 | Dashboard server: health check, and the proxy to the support API only |

**Support API access:**
- `SUPPORT_API_ENABLED` must be true (else 404); `SUPPORT_API_KEY` must be set (else 503).
- The `X-Support-Key` header must match (else 401), and `X-Support-Agent` must name an active agent (else 403).
- Error codes: 404 / 403 / 409 / 422 for not found / permission / transition / validation.

## 5. Agent 3 execution flow

```
/api/v1/message ─► Agent3Service.handle
   hashed identity ─► ConversationStore.open (row lock per conversation; duplicate message_id → stored reply)
   Agent 1 triage ─► Action Selector ─► Agent 2 (only if Agent 1 asks and no workflow is running)
   ─► Action Selector again ─► NORMAL_RESPONSE (Gemini reply, Python-checked; fixed fallback)
                            | PANIC_MODE (fixed emergency steps + incident questions)
                            | HUMAN_HANDOFF (case reference, 1930 still given)
   ─► support case open/update + routing (SAVEPOINT) ─► save messages + state ─► reply
```

Gemini never chooses the action and never writes emergency advice.

## 6. Conversation state and Panic Mode

- **State:** one `conversations` row per hashed user. It holds the workflow (`incident_collection`), its status, the collected fields with status and source, the pending question, the last triage and investigation, the complaint draft, and archived incidents.
- **Panic Mode** starts when Agent 1 reports the user's own loss or exposure: money lost, OTP/PIN/card shared, remote app installed, account taken over.
  - It gives fixed immediate steps: 1930, cybercrime.gov.in, call the bank, block cards/UPI.
  - It then asks one question at a time for 9 fields, pre-filling what the first message already said.
  - Users can skip, cancel, change answers, ask for the draft, or ask for a human mid-workflow.
- **Secrets** are never asked for and are redacted before storage.

## 7. Complaint generation

- `build_complaint()` builds a draft from the collected fields. It separates confirmed from missing fields, and its evidence comes only from stored Agent 2 results and user answers.
- `render_complaint()` renders it in English, Hinglish or Hindi.
- The user reviews it, can change any field, and confirms it.
- Support agents can correct fields (`PATCH …/incident`); the draft is then regenerated and marked `edited_by_support`.
- It is never submitted anywhere automatically.

## 8. Human case creation and routing

- **When a case is created:** on Panic Mode or human handoff, if the conversation has an identity. One open case per conversation; later messages update it; after RESOLVED, a new escalation opens a new case linked by `previous_case_id`.
- **Priority:**
  - critical: money lost or account takeover
  - high: other Panic Mode cases, KNOWN_SCAM, high urgency
  - medium: SUSPICIOUS verdict
  - low: plain request

  It is raised automatically, never lowered. A manual change locks it.
- **Routing** is deterministic: industry, then region (+2), then category specialisation (+1). Ties go to the lowest team code; no match goes to `GENERAL_SUPPORT`. The full decision is stored.
- **Teams:** 17 simulated `[DEMO]` teams and 17 demo agents.

## 9. Observation and trend improvements

- **Observations** now validate the consent version and channel, and store industry, state/city (only when supplied) and impersonated organisations.
  - They are always `user_reported` / unverified.
  - A single observation never yields KNOWN_SCAM.
- **Trend report:**
  - Covers categories, tactics, impersonated organisations and repeated indicators, split by official / news / user.
  - Gives weekly counts and a recent window (30 days) against a baseline (90 days).
  - Labels each pattern `isolated`, `insufficient_data`, `emerging`, `rising`, `stable` or `declining`, with data-sufficiency notes.
  - Publisher links are excluded.
  - It is stored in `trend_snapshots` by the worker and served at `/support/trends`.

## 10. Dashboard design and architecture

**Architecture:**
```
Browser ──► dashboard (Starlette, port 8080) ──/api/* + X-Support-Key──► api (FastAPI) ──► PostgreSQL
            static HTML/CSS/ES modules                                   /api/v1/support/* only
```
- **Separate app.** It has its own entry point (`dashboard/server.py`), image, and compose service.
- **No database access.** It has no database driver and only forwards `/api/v1/support/*`.
- **The key stays on the server.** The API key is never sent to the browser.
- **The backend decides.** The browser only picks the acting demo agent; every rule is enforced by the backend.
- **No build step.** The frontend is vanilla ES modules, so the image is just Python and the app runs anywhere Python runs.
- **Safe rendering.** All user and scam text is rendered with `textContent`, never `innerHTML`. Scam links are shown as non-clickable code; only `https://` advisory URLs from intelligence records are links.
- **Security headers:** a strict CSP (`script-src 'self'`, no inline scripts), `X-Frame-Options: DENY`, nosniff, no-referrer. Static files are revalidated (`no-cache`) and API responses are `no-store`.

**Visual design.** I inspected VoxBento's public HTML and stylesheets (`tokens.css`, `home.css`, inline Tailwind classes) and reused its visual language only:

| Element | VoxBento | Dashboard |
|---|---|---|
| Type | Inter stack, 800/900 weights, uppercase tracked labels | Same font stack, 900 headings, uppercase labels |
| Colours | blue `#3b82f6` / `#2563eb`, yellow `#fbbf24`, ink `#0d0f10`, light `#eef2f6` / `#f5f3f0` | Same tokens |
| Borders | 3px solid `#0d0f10`, radius 8px | Same on cards and buttons |
| Depth | hard offset shadows (`8px 8px 0`, buttons `4px 4px 0`) | Same, with hover/press motion |

- **Not reused:** VoxBento's logo, name, content or landing layout.
- **Layout:** sidebar workspace navigation, KPI cards, a data table, and a two-column case detail with a sticky action panel. This is an operations layout, not a landing page.
- **Font:** Inter is not bundled. Browsers without Inter fall back to Segoe UI / system sans.

**Pages:**
- **Overview:** total, new/unassigned, critical, in progress, resolved; critical queue; open cases by team, industry and priority.
- **Cases:** filters (status, priority, industry, category, region, team, assignee), sorted by priority then age, pagination, loading/empty/error states. Sidebar shortcuts: unassigned queue, my cases, critical.
- **Case detail:**
  - header with status, priority, Panic Mode, DEMO and escalation reason
  - summary: category, industry, region, team, agent, hashed user, channel, language, message count, workflow
  - suspicious messages with extracted links/numbers and their risk notes
  - Agent 2: verdict, risk meter, warning signs, supporting intelligence records with source/verification/similarity
  - Agent 1 triage; Panic Mode fields; complaint draft; editable incident information
  - full redacted conversation; internal notes; audit timeline
- **Actions:** claim, release, assign/reassign (agent and team), priority, status (only allowed transitions shown), notes, incident edits. Each action calls the backend, re-reads the case on success, and shows the backend's error in a toast on failure.

## 11. Dashboard URL and startup

**With Docker:**
```powershell
# .env (your file): SUPPORT_API_KEY=<python -c "import secrets; print(secrets.token_hex(32))">
docker compose up --build            # db, init, api, worker, dashboard
# Dashboard: http://127.0.0.1:8080   (change with DASHBOARD_PORT=9090 in .env)
# API:       http://127.0.0.1:8000
```

**Without Docker** (what was used for verification):
```powershell
# API with the support API on (plus your normal settings)
$env:SUPPORT_API_ENABLED="true"; $env:SUPPORT_API_KEY="<key>"; uvicorn app.main:app --host 127.0.0.1 --port 8000
# Dashboard
$env:BACKEND_URL="http://127.0.0.1:8000"; $env:SUPPORT_API_KEY="<key>"; python dashboard/server.py
```

Choose an agent under **Acting as**: `demo.supervisor` can assign; team agents can claim their team's cases.

## 12. Demo-data seeding command

```powershell
python -m app.demo.seed_support              # seed 8 scenarios (idempotent)
python -m app.demo.seed_support --list       # show status, change nothing
python -m app.demo.seed_support --use-gemini # let the agents call Gemini (default: rules only, no quota)
docker compose exec api python -m app.demo.seed_support
```

**Scenarios:**
- UPI loss (Pune)
- fake SBI KYC link (Bengaluru)
- electricity APK (Mumbai)
- Telegram task job (Delhi, resolved)
- digital arrest (Lucknow)
- Airtel eSIM / SIM swap (Delhi)
- OLX QR payment (Chennai)
- vague human escalation (no region, GENERAL_SUPPORT)

**How it works:**
- Each scenario is real messages through `Agent3Service.handle`, followed by real `CaseActions` (claim, priority, notes, incident edit, resolve).
- **Labelling:** channel `demo`, `is_demo=true`, a `demo_seed` audit event, `[DEMO]` text in notes. The dashboard shows a DEMO badge.
- **Safety:**
  - refuses with `APP_ENV=production`; never runs at startup
  - skips scenarios that already exist
  - checks that `intel_records`, `user_observations`, `scam_campaigns` and `intel_indicators` counts did not change

## 13. Example API requests

```bash
# Chat (Kipps)
curl -X POST http://127.0.0.1:8000/api/v1/message -H "Content-Type: application/json" \
  -d '{"message":"Mere account se Rs 30,000 kat gaye, OTP bata diya tha","user_id":"<kipps user>","message_id":"m1","state":"Gujarat"}'
# Support API (direct; the dashboard does this for you)
H='-H X-Support-Key:<key> -H X-Support-Agent:demo.supervisor'
curl $H "http://127.0.0.1:8000/api/v1/support/cases?status=NEW&priority=critical&page=1&page_size=20"
curl $H http://127.0.0.1:8000/api/v1/support/cases/5
curl $H -X POST http://127.0.0.1:8000/api/v1/support/cases/5/assign -H "Content-Type: application/json" -d '{"agent_handle":"demo.arrest1","reason":"specialist"}'
curl -H X-Support-Key:<key> -H X-Support-Agent:demo.arrest1 -X POST http://127.0.0.1:8000/api/v1/support/cases/5/status \
  -H "Content-Type: application/json" -d '{"status":"RESOLVED","note":"Complaint filed on 1930"}'
# Through the dashboard proxy (no key in the browser)
curl -H X-Support-Agent:demo.supervisor http://127.0.0.1:8080/api/overview
```

## 14. Docker Compose changes

- **Preserved:** `db` (pgvector/pg17, `pgdata` volume), `init` (`init-db` + model warm-up), `api`, `worker`, `hf-cache` volume.
- **Added:**
  - `dashboard` service: build `./dashboard`; `BACKEND_URL=http://api:8000` over the default compose network; `SUPPORT_API_KEY` from `.env`.
  - Port `127.0.0.1:${DASHBOARD_PORT:-8080}:8080`, `depends_on: api (service_healthy)`, its own healthcheck.
  - `APP_ENV` for the backend containers.
- **Changed:** `SUPPORT_API_ENABLED` now defaults to true for the local-only API, so the dashboard works. Requests are still refused until `SUPPORT_API_KEY` is set.
- **Not added:** Redis, Celery or another database.

## 15. Verification results

### Verified

| What | How | Result |
|---|---|---|
| Milestone 1 regression (`verify_agent3.py --no-gemini`) after Milestone 3 changes | TestClient, scratch DB | 29/29 requests 200, 0 tracebacks; 5 conversations / 54 messages; duplicate stored once; OTP stored 0 times |
| Milestone 2 suite (`verify_m2.py`) after Milestone 3 changes | TestClient, scratch DB | **98/98 PASS** (also 98/98 earlier with live Gemini) |
| Demo seed | real command, fresh scratch DB | 8 cases with varied priorities (4 critical, 2 high, medium, low), statuses (NEW, IN_PROGRESS, RESOLVED), 8 teams, 7 industries, 5 states + 1 unknown region; second run skipped all 8; `--list` OK; `APP_ENV=production` refused (exit 2); intelligence tables unchanged (264 / 0 / 0 / 41) |
| A. Scam verification | real uvicorn API over HTTP | `/message` reply; Agent 1 → Agent 2 (SUSPICIOUS 75) → Agent 3 normal reply; no case created |
| B. Financial loss | over HTTP | Panic Mode with 1930 advice → 8+ answers → `awaiting_review` with draft → CONFIRM → `confirmed`; one case, region-routed; draft and conversation visible to agents; raw phone not in case |
| C. Handoff → case → dashboard | over HTTP + dashboard proxy | Case RFD-000010 (high, telecom, Rajasthan → DEMO_TELECOM_ALL) listed through the dashboard proxy |
| D. Agent operations in the real UI | headless Edge driven over DevTools: real clicks on real buttons | 18/19. Wrong-team claim → 403 toast, status unchanged; team claim → In progress; priority → critical; note added (OTP redacted); resolve without note → 409 toast; incident edit saved and re-read; resolve with note; supervisor assign; filters (industry, status, priority, team, category, region); empty state. The 1 "fail" was my test's expectation: the existing redactor also masked the word after "password" in the note |
| E. Dashboard demo | screenshots + DOM | Overview KPIs, cases table and case detail render real data, incl. 8 official I4C/PIB supporting records for the digital-arrest case |
| Error states | dashboard pointed at a dead backend / without key | "Error 502 … backend API is unreachable", "Error 503 … SUPPORT_API_KEY is not configured" |
| Dashboard server | curl | Proxy adds key; unknown agent 403; missing agent 403; path traversal 404; CSP, nosniff, DENY, `no-cache` (static), `no-store` (API) |
| F. Existing intelligence | running API + worker on scratch copy | `/investigate` 200 (KNOWN_SCAM 90 for digital arrest), `/intel/status` 200 (264 records, embeddings available), `/intel/explain` 200; `worker init-db` migrated an old copy; `worker collect --source i4c_advisories`: fetched 25, 25 duplicates, status ok, trend snapshot stored |
| Compose file | `docker compose config` | Valid; 5 services; dashboard env/port/depends_on resolved; `DASHBOARD_PORT=9090` override applied |
| Static checks | `compileall` (app + dashboard), `node --check` on all JS | OK |
| Concurrency (Milestone 2) | 6 parallel panic messages | 1 case |

### Not verified

| What | Why |
|---|---|
| `docker compose up --build`: image builds, container startup, container networking, `pgdata` persistence | The Docker Desktop engine returns `500 Internal Server Error` on its Linux-engine pipe (CLI 28.5.1 present). Only `docker compose config` ran |
| PostgreSQL + pgvector retrieval and row locks | The local Postgres (WSL) password is unknown and was not guessed; the Docker DB could not start. SQLite was used; the PostgreSQL DDL only compiles |
| Real Kipps / WhatsApp webhook | No access from this environment |
| Browsers other than Edge (headless); mobile layout; screen readers | Only headless Edge at 1440 px was used. Responsive CSS exists but was not viewed |
| Live Gemini for the dashboard scenarios | The seed and e2e runs used rules-only (deterministic, no quota). Live Gemini was verified in Milestones 1–2 with fallbacks |

## 16. Known limitations and incomplete features

1. **Access control is demo-level.**
   - The dashboard has no login. The "Acting as" picker lets anyone who reaches it act as any demo agent, including the supervisor.
   - The API trusts `X-Support-Agent` for anyone holding the shared key.
   - Both ports are bound to 127.0.0.1. Production needs per-agent authentication (SSO/OIDC) in the dashboard server and API.
2. **Agents cannot message users.** No outbound replies or notifications. Users are told to call 1930 meanwhile.
3. **Teams are simulated.** Routing notifies no one.
4. **Region is only known if Kipps sends `state`/`city`.** Industry and category come from keyword rules and can misfile mixed messages; agents can correct them and reroute.
5. **Redaction is over-cautious.** "password reset" in a note becomes "password [password]". It is a safe-side false positive in the Milestone 1 redactor, left unchanged.
6. **Complaint drafts exist only after the user reaches the review step.** Earlier, the dashboard shows the missing fields instead.
7. **Overview aggregates in Python** (fine for demo scale). Trend snapshots have no retention policy. Undated intelligence records are excluded from trends.
8. **The Inter font is not bundled** (system sans fallback). There is no dark mode.
9. **Verification scripts live in the session scratchpad**, not in the repository: `verify_agent3.py`, `verify_m2.py`, `e2e_m3.py`, `ui_actions.mjs`, `case_concurrency.py`.
10. **Re-verify on Docker and PostgreSQL before a live demo:**
    - `docker compose up --build`
    - seed with `docker compose exec api python -m app.demo.seed_support`
    - open http://127.0.0.1:8080
    - confirm that concurrent messages create one case under PostgreSQL row locks
    - Restarting the API against the real database runs the additive migration and inserts the `[DEMO]` teams. Set `SUPPORT_SEED_DEMO_TEAMS=false` / `DB_AUTO_MIGRATE=false` to avoid that.
