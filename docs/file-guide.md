# File guide

Every file in the project, what it does in simple words, and a small flowchart of its steps.
The same simple description is at the top of each file (the `IN SIMPLE WORDS` block).

## How the pieces fit together

```mermaid
flowchart TD
    W["WhatsApp user"] --> R1["routes/message.py"] --> A1["Agent 1: triage_agent.py"] --> RP["reply"]
    T["Tester"] --> R2["routes/investigation.py"] --> A1
    R2 --> SV["investigation_service.py"] --> INV["investigator_agent.py"] --> RISK["risk_analyzer_agent.py"] --> RES["verdict + evidence"]
    INV --> SE["search.py"] --> DB[("PostgreSQL + pgvector")]
    WK["worker.py (every few hours)"] --> COL["collectors: RBI, CERT-In, I4C, PIB, news"] --> PL["pipeline.py"]
    PL --> EX["extraction.py + Gemini"] --> EM["embeddings.py"] --> DB
    R2 -->|"user agreed to share"| OB["observations.py"] --> CT["campaign_tracker.py"] --> DB
```

## Endpoints (all URLs the server answers)

| Method + URL | Body | Returns | Notes |
|---|---|---|---|
| `GET /health` | none | `{"status": "ok"}` | Server is alive |
| `POST /api/v1/message` | `{message, context?}` | `{reply}` | Public chat endpoint: Agent 1 + reply text |
| `POST /api/v1/triage` | `{message, context?}` | `TriageResult` | Debug; needs `TRIAGE_DEBUG_ENDPOINT=true` |
| `POST /api/v1/investigate` | `{message, context?}` | `{triage, investigation}` | Agent 1 + Agent 2; needs `INVESTIGATION_DEBUG_ENDPOINT=true` |
| `GET /api/v1/intel/status` | none | stats dict | Same flag as /investigate |
| `POST /api/v1/intel/explain` | `{message}` | diagnostics dict | Read-only match explanation; same flag |
| `POST /api/v1/observations` | `{message, consent, consent_version, submitter_id?}` | `ObservationReceipt` | Needs `OBSERVATIONS_ENDPOINT_ENABLED=true` |

### Added in Milestones 1 and 2 (Agent 3 and human support)

| Method + URL | Body | Returns | Notes |
|---|---|---|---|
| `POST /api/v1/message` | `{message, context?, user_id?, conversation_id?, message_id?, channel?, state?, city?}` | `{reply}` | With `AGENT3_ENABLED`: Agent 1 -> Agent 2 -> Agent 3; Panic Mode / handoff opens a support case |
| `POST /api/v1/agent3` | same as /message | `Agent3Result` (incl. `support_case`) | Needs `AGENT3_DEBUG_ENDPOINT=true` |
| `/api/v1/support/*` | see `app/routes/support.py` | cases, teams, agents, observations, trends | Needs `SUPPORT_API_ENABLED=true` + `X-Support-Key` + `X-Support-Agent` |

| File | What it does |
|---|---|
| `app/agents/action_selector.py` | Agent 3 decides: normal reply, Panic Mode, or human handoff (fixed rules). |
| `app/agents/incident_collector.py` | Panic Mode: asks one question at a time and builds the incident details. |
| `app/agents/response_agent.py` | Writes the normal reply (Gemini, checked by Python; fixed fallback text). |
| `app/services/agent3_service.py` | Entry for every chat message: duplicate check, row lock, runs the LangGraph graph, commits, then updates the Redis cache and queues notifications. |
| `app/services/conversation_store.py` | Stores conversations with hashed user ids, one locked transaction per message. |
| `app/services/complaint_generator.py` | Turns collected incident details into a complaint draft. |
| `app/services/agent3_messages.py` | All fixed user-facing texts in English, Hinglish and Hindi. |
| `app/schemas/agent3.py` | Agent 3 data shapes. |
| `app/schemas/support.py` | Support case statuses, priorities, industries, API request/response shapes. |
| `app/services/industry_classifier.py` | Fixed rules: industry of a scam, Indian state/city names, impersonated organisations. |
| `app/services/case_routing_service.py` | Simulated "[DEMO]" support teams and the deterministic routing rules. |
| `app/services/support_case_service.py` | Creates/updates one support case per conversation; every human action with its permission and status rules. |
| `app/routes/support.py` | The support-team API (demo-level shared-key access). |
| `app/intelligence/trend_detector.py` | Campaign status plus the trend report (categories, tactics, organisations, repeated indicators). |
| `scripts/test_agent3.py` | One-command Agent 3 + LangGraph test (123 PASS/FAIL checks, fake Redis) on a throw-away SQLite database. |
| `scripts/test_notifications.py` | Case notifications + follow-ups test (70 checks): events, duplicates, n8n delivery loop, 24 h follow-up / one reminder, category questions, user replies, resolution, opt-out, simulated events. |
| `app/services/case_notifications.py` | Notification outbox + follow-ups: the 6 message templates, category-specific follow-up questions, duplicate-safe queueing, `run_due`, reply classification (ok / help / stop), delivery claim / delivered. |
| `app/routes/automation.py` | `/api/v1/automation/*` for n8n (X-Automation-Key) and `/api/v1/test/*` for the test chat (debug flag only). |
| `n8n/workflows/*.json`, `n8n/README.md` | Importable n8n workflows: deliver notifications (simulated) every minute, run due follow-ups every 15 min. |
| `app/demo/seed_support.py` | Development-only command that creates 8 labelled demo support cases through the real Agent 3 pipeline. |
| `dashboard/server.py` | Human Support Dashboard server: static files + proxy to /api/v1/support (adds the API key server-side). |
| `dashboard/static/index.html`, `css/app.css` | Dashboard page shell and visual system. |
| `dashboard/static/js/app.js`, `api.js`, `ui.js` | Router + agent picker, API client, safe DOM helpers / states / toasts. |
| `dashboard/static/js/views/overview.js`, `cases.js`, `case.js` | Overview KPIs, filtered cases table, case detail with actions. |

### Added in the LangGraph milestone

| Method + URL | Body | Returns | Notes |
|---|---|---|---|
| `GET /health/details` | none | database / redis / langgraph_checkpoint / celery_broker status | No secrets in the output |

| File | What it does |
|---|---|
| `app/graph/state.py` | What the graph stores per turn (redacted, JSON) and what it only passes in memory (services, raw message). |
| `app/graph/nodes.py` | The graph steps, as in the architecture diagram: load, conversation manager, Agent 1, Agent 2, save / reuse findings, decide action (+ evidence loop), respond / incident collector / support case, save state; plus the routing functions. |
| `app/graph/builder.py` | Wires the steps into one LangGraph graph; `python -m app.graph.builder` prints it as Mermaid. |
| `app/graph/checkpointer.py` | Chooses the LangGraph checkpointer (Postgres / SQLite / memory / off); `setup` and `status` commands. |
| `app/services/conversation_controller.py` | Agent 3's controller: decides per message whether Agent 1 / Agent 2 must run; keeps conversation facts and the rolling summary. |
| `app/services/conversation_cache.py` | Redis cache for history, state and summary (hashed keys, TTL, version check); never the only copy of data. |
| `app/tasks/celery_app.py` | Celery app + beat schedule (intelligence collection, checkpoint pruning). |
| `app/tasks/jobs.py` | Background jobs: collect intelligence, refresh trends, case notification (log only), prune checkpoints. |
| `app/tasks/__init__.py` | `enqueue()`: send a job without ever blocking or failing a chat reply. |
| `scripts/chat.py` | Terminal chat client that stands in for WhatsApp; `--debug` shows the graph path, `--demo` runs scripted conversations. |
| `scripts/chat_web.py` | TEST-ONLY browser chat (http://127.0.0.1:8095) standing in for WhatsApp: ready-made scenarios, "what happened" panel (route, graph path, the full Agent 1 result, the full Agent 2 result with risk factors / tactics / indicators / matched reports / evidence / raw JSON, saved findings, Panic Mode, case) and a link to the case in the dashboard. |
| `scripts/test_all_apis.py` | Calls every HTTP API of a running server (and the dashboard proxy) with built-in data; PASS/FAIL. |
| `dashboard/Dockerfile` | Dashboard container image (compose service `dashboard`). |

Details: `implementation-prompts/agent3-report.md` (Agent 3 report with flowcharts and testing guide), `checkpoint-01.md` and `checkpoint-02.md`.

## List of all files

| File | What it does |
|---|---|
| `app/main.py` | This is where the server starts. It creates the FastAPI app, adds the URL routes (Agent 1 and Agent 2), adds a /health check, and, if switched on, starts the background news collector inside the server. |
| `app/config.py` | Reads all settings (API keys, database address, on/off switches, thresholds) from the .env file and environment variables, checks they are valid, and gives every other file one shared Settings object. |
| `app/routes/message.py` | The URL the WhatsApp bot (Kipps) calls: POST /api/v1/message. It takes the user's message, runs Agent 1 (triage) when switched on, and sends back a short reply. Also has POST /api/v1/triage for testing. |
| `app/routes/investigation.py` | The Agent 2 URLs for testing: /investigate runs Agent 1 then Agent 2 on a message; /intel/status shows how much scam intelligence is stored; /intel/explain shows why reports match a message; /observations saves a scam message a user agreed to share. Each URL is off (404) unless its switch is on. |
| `app/agents/triage_agent.py` | Agent 1. It reads the user's message and decides what kind of message it is (a suspicious message to check, a question, someone who already lost money, ...), how urgent it is and what should happen next. It uses fast rules first and asks Gemini only when the rules are unsure. |
| `app/agents/triage_rules.py` | The fixed rules Agent 1 uses to pick the message type and urgency without any AI, for example: a message with a link is something to check; 'I lost money' is urgent. |
| `app/agents/context_manager.py` | Looks at the earlier messages in the chat (if any were sent) to understand short follow-ups like 'is this real?' and to know whether the user already pasted a suspicious message before. |
| `app/utils/input_normalizer.py` | Cleans the user's message before anything else reads it: fixes spacing and odd characters, hides OTPs and card numbers for logs and Gemini, detects the language and finds simple features like links. |
| `app/utils/emergency_detection.py` | Finds emergencies without AI: the user says they already shared an OTP, lost money, installed a remote app, and so on, in English, Hinglish, Hindi and some other Indian languages. It ignores warnings like 'never share your OTP' and questions like 'what if I shared my OTP?'. |
| `app/prompts/triage_prompt.py` | The instructions text sent to Gemini for Agent 1, telling it how to classify a message and what format to answer in. Never shown to users. |
| `app/schemas/triage.py` | Defines the exact shape of Agent 1's input and output (message types, urgency levels, signals), so every part of the code and Gemini agree on the same fields. |
| `app/services/triage_reply_adapter.py` | Temporary helper that turns Agent 1's decision into a short, safe WhatsApp reply in the user's language, until Agent 3 (which will write real answers) exists. |
| `app/services/message_service.py` | The original simple reply logic ('hi' -> 'hello'), still used when Agent 1 is switched off. |
| `app/services/gemini_service.py` | The one place that talks to Google Gemini. Every agent uses it. It sends the prompt, waits with a time limit, retries on temporary errors, and checks the answer has the required format. It never logs messages or the API key. |
| `app/services/investigation_service.py` | Runs Agent 2 from start to finish with one call: give it the message and Agent 1's result, it runs the Investigator, then the Risk Analyzer, and returns the final verdict. If something breaks it still returns a safe result (never 'SAFE' just because something failed). |
| `app/agents/investigator_agent.py` | Agent 2, part 1. It gathers evidence about a message: finds links, phone numbers and UPI IDs, spots scam tricks, asks Gemini what the message is about, then searches the scam database for matching official advisories, news and user reports, and finds related scam campaigns. It collects facts only; it does not give the verdict. |
| `app/agents/risk_analyzer_agent.py` | Agent 2, part 2. It turns the evidence into a risk score (0-100) using fixed, explainable points (for example 'asks for OTP' = 35 points), a separate confidence, a verdict (SAFE / SUSPICIOUS / KNOWN_SCAM), warning signs, advice and whether the user should act urgently. |
| `app/prompts/investigation_prompt.py` | The instructions sent to Gemini for Agent 2: describe the user's message (scam type, tricks used, who it pretends to be). Gemini only describes; Python decides the verdict. |
| `app/schemas/investigation.py` | Defines the exact shape of Agent 2's input and output: verdict, risk score, evidence, matched reports, campaigns, warning signs, advice and why each report matched. |
| `app/db/session.py` | Connects to the database (PostgreSQL, or SQLite for a local test), creates the tables and search indexes, and safely adds any new columns to an existing database without deleting anything. |
| `app/db/models.py` | Describes every database table: sources and their progress, collected reports, user reports, links and phone numbers, scam campaigns, and a log of every collection run. |
| `app/db/repositories.py` | Ready-made database questions and updates used by the rest of the code, for example 'is this report already stored?', 'which reports still need Gemini?', 'count distinct people who reported this'. |
| `app/intelligence/collectors/http.py` | Downloads web pages politely: says honestly who it is, obeys each site's robots.txt rules and speed limits, asks 'has this changed?' so unchanged pages are not downloaded again, and retries on errors. |
| `app/intelligence/collectors/parsing.py` | Turns downloaded pages into usable text: reads RSS/Atom feeds, removes HTML tags and scripts, and reads dates in Indian and international formats. |
| `app/intelligence/collectors/base.py` | The common template every collector follows: what a source is (name, URL, how trusted it is) and what a collected item looks like (title, link, date, text). |
| `app/intelligence/collectors/feeds.py` | Collects RSS feeds: RBI press releases and three cyber-security news sites. It downloads the feed, takes each item's title, link, date and text, and passes them to the pipeline. |
| `app/intelligence/collectors/certin.py` | Collects CERT-In advisories. It downloads CERT-In's yearly advisory list page by page, reads each advisory code, title and date, opens the full advisory page for fraud-related ones, and passes them on. In history mode it walks back through older pages and years. |
| `app/intelligence/collectors/i4c.py` | Collects from the I4C website: the advisories list (titles, dates, summaries, PDF links) and the list of PIB cyber-crime press releases. Normal runs take the newest items; history mode takes the whole list. |
| `app/intelligence/collectors/registry.py` | The list of all sources that are collected, plus the sources that are NOT collected and why (NPCI, PIB Fact Check, cybercrime.gov.in). |
| `app/intelligence/pipeline.py` | The main processing line for collected reports. For each item: skip it if already stored, check if it is about a scam (keywords, then Gemini), pull out the scam details, clean the text, turn it into an embedding (numbers that capture meaning) and save it. Rejected items are saved with the reason so they can be checked again later. Every run is logged with its counts. |
| `app/intelligence/taxonomy.py` | The scam word lists and pattern rules: which words mean 'this is about fraud' (English and Indian languages), which phrases show a scam trick (asks for OTP, threatens arrest, ...), and how to guess the scam category from them. |
| `app/intelligence/extraction.py` | Reads one collected report and pulls out structured scam details. It asks Gemini (within a per-cycle limit), keeps only links/numbers that really appear in the text, and uses simple rules if Gemini is unavailable. |
| `app/prompts/intel_extraction_prompt.py` | The instructions sent to Gemini when it reads one collected report (advisory or news article): decide if it is about a scam, and pull out the scam type, method, impersonated organisation, warning signs, links/numbers and advice, using only what the report says. |
| `app/schemas/intelligence.py` | The shared word lists for scams (categories like 'digital_arrest', tricks like 'asks for OTP', channels like 'SMS') and the exact answer format Gemini must use when it reads a report or a message. |
| `app/intelligence/indicators.py` | Finds links, website names, phone numbers, UPI IDs, e-mails and risky app names in text, and flags dangerous-looking links (short links, fake bank look-alikes, strange domains). It never opens a link. |
| `app/intelligence/normalization.py` | Text cleaning helpers: makes a standard copy of text, creates fingerprints to spot exact and near-identical copies, picks out important keywords, detects language, and hides personal details (OTPs, card numbers, Aadhaar, e-mails) before anything is stored. |
| `app/intelligence/embeddings.py` | Turns text into embeddings: a list of 384 numbers that captures meaning, so 'bijli kat jayegi' and 'electricity will be cut' end up close together. Uses a free multilingual model that runs locally. |
| `app/intelligence/search.py` | Finds stored reports that match a user's message using five signals: same link/phone/UPI, same keywords, similar meaning (embeddings), same scam type and tricks, and how trusted and recent the source is. A weak single signal is not enough. Each match carries the reasons it matched. |
| `app/intelligence/similarity.py` | Small maths helpers: how similar two embeddings are, how similar two texts are word by word, how to merge several ranked lists, and how much newer reports count more than old ones. |
| `app/intelligence/observations.py` | Saves a scam message that a user explicitly agreed to share. It hides personal details first, detects forwarded copies so they are not counted twice, stores who reported it only as a secret code, and adds it to a scam campaign. |
| `app/intelligence/clustering.py` | Decides which scam campaign a new message belongs to: same template, very similar meaning, similar meaning with the same scam type, or the same phone number / link. |
| `app/intelligence/campaign_tracker.py` | Keeps scam campaigns up to date: adds messages to campaigns, links official advisories that confirm a campaign, recounts reporters and languages, and merges campaigns that turn out to be the same scam. |
| `app/intelligence/trend_detector.py` | Gives each campaign a status: unverified (only one report), emerging (new), active (still being reported) or declining, and counts scams per category. |
| `app/intelligence/runtime.py` | Creates the shared parts once (database connection, Gemini, embedding model, search, campaign tracker) so the API and the background worker reuse them instead of creating new ones each time. |
| `app/intelligence/worker.py` | The background collector and its commands. Every few hours it collects new reports from each source, collects some older ones, re-checks rejected reports, finishes reports Gemini skipped, and updates campaigns. Commands: init-db, collect, run, history, reprocess, explain, trends, warmup, status. |
| `app/intelligence/monitoring.py` | Builds the health report: how many reports are stored, by source, category and status, how many have embeddings, why reports were rejected, what each collection run did, and (explain) why stored reports match a message or not. |
| `Dockerfile` | Builds one container image with Python and all libraries; the same image runs the API, the worker and the setup step. |
| `docker-compose.yml` | Starts the whole backend with one command: database, setup step, API and background collector, in the right order. |
| `requirements.txt` | The Python libraries the project needs; installed with pip install -r requirements.txt. |
| `.gitignore` | Files Git must never save (secrets in .env, the virtual environment, local databases). |
| `.dockerignore` | Files kept out of the Docker image (secrets, virtual environment, local data). |
| `.env.example` | A template of every setting with explanations; copy it to .env and fill in your own values. |
| `.env` | Your own settings and secrets (Gemini key). Never committed; not edited by Claude. |
| `README.md` | Setup, run and test instructions. |
| `docs/agent-1-architecture.md` | How Agent 1 works. |
| `docs/agent-2-architecture.md` | How Agent 2 and the Scam Intelligence Platform work. |
| `docs/file-guide.md` | This file. |
| `app/__init__.py` and every other `__init__.py` | Empty marker files that make each folder a Python package. |

## Flowchart of each file

### Start-up and settings

#### `app/main.py`

This is where the server starts. It creates the FastAPI app, adds the URL routes (Agent 1 and Agent 2), adds a /health check, and, if switched on, starts the background news collector inside the server.

```mermaid
flowchart LR
    S0["start server"]
    S1["load settings"]
    S2["register routes"]
    S3["(optional) start collector thread"]
    S4["wait for requests"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- app = FastAPI(...): the web server. It plugs in two routers: routes/message.py and routes/investigation.py.
- lifespan(): runs at start-up. If INTEL_SCHEDULER_ENABLED=true it starts the intel collector in a background thread.
- validation_exception_handler(): when the request body is wrong (e.g. no 'message'), returns a clean 422 error.
- ENDPOINT GET /health -> {"status": "ok"}: just says the server is alive.

#### `app/config.py`

Reads all settings (API keys, database address, on/off switches, thresholds) from the .env file and environment variables, checks they are valid, and gives every other file one shared Settings object.

```mermaid
flowchart LR
    S0[".env / environment"]
    S1["read and validate"]
    S2["Settings object"]
    S3["used by every other file"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class Settings: reads every setting from environment variables / .env (Gemini key, model, timeouts,
  database URL, which intel sources are on, Gemini budget per cycle, history pages, debug endpoints ...).
- Settings.gemini_configured() -> bool: is a Gemini API key present?
- Settings.database_configured() -> bool: is a DATABASE_URL present?
- Settings.enabled_intel_sources() -> set[str]: which collectors (rbi, certin, i4c, pib, news ...) are switched on.
- get_settings() -> Settings: builds Settings once and reuses it (cached).

### URLs (routes)

#### `app/routes/message.py`

The URL the WhatsApp bot (Kipps) calls: POST /api/v1/message. It takes the user's message, runs Agent 1 (triage) when switched on, and sends back a short reply. Also has POST /api/v1/triage for testing.

```mermaid
flowchart LR
    S0["WhatsApp message"]
    S1["check request"]
    S2["Agent 1 triage"]
    S3["turn result into a reply"]
    S4["send reply back"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- ENDPOINT POST /api/v1/message  body {message, context?} -> {reply}
  The public chat endpoint. Runs Agent 1 (TriageAgent.run) and turns its result into a short reply text
  (triage_reply_adapter.build_reply). If TRIAGE_ENABLED=false it uses the old Day-1 reply instead.
  On any crash it still answers with SAFE_ERROR_REPLY (which includes the 1930 helpline).
- ENDPOINT POST /api/v1/triage  body {message, context?} -> TriageResult (full JSON)
  Debug only (needs TRIAGE_DEBUG_ENDPOINT=true, else 404). Shows intent, language, urgency, signals, route.
- MessageRequest / MessageResponse: the request and response shapes.
- get_triage_agent() -> TriageAgent: builds Agent 1 once and shares it.

#### `app/routes/investigation.py`

The Agent 2 URLs for testing: /investigate runs Agent 1 then Agent 2 on a message; /intel/status shows how much scam intelligence is stored; /intel/explain shows why reports match a message; /observations saves a scam message a user agreed to share. Each URL is off (404) unless its switch is on.

```mermaid
flowchart LR
    S0["request"]
    S1["switch on?"]
    S2["Agent 1"]
    S3["Agent 2 (or status / explain / save report)"]
    S4["JSON answer"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- ENDPOINT POST /api/v1/investigate  body {message, context?} -> {triage, investigation}
  Runs Agent 1 (triage) and then Agent 2 (InvestigationService.investigate). Returns verdict
  (SAFE / SUSPICIOUS / KNOWN_SCAM), risk_score 0-100, evidence, matched campaigns, explanation.
  Needs INVESTIGATION_DEBUG_ENDPOINT=true, else 404.
- ENDPOINT GET /api/v1/intel/status -> dict: database counts, per-source runs, history progress (worker.status_report).
- ENDPOINT POST /api/v1/intel/explain  body {message} -> dict: shows WHY a message matches or does not match
  stored intelligence (monitoring.explain_match). Read-only, no Gemini call.
- ENDPOINT POST /api/v1/observations  body {message, consent, consent_version, submitter_id?} -> ObservationReceipt
  Stores a user-reported scam message (only with consent=true, else 400). Needs OBSERVATIONS_ENDPOINT_ENABLED.
- InvestigateResponse / ObservationRequest: the request and response shapes.

### Agent 1: Triage

#### `app/agents/triage_agent.py`

Agent 1. It reads the user's message and decides what kind of message it is (a suspicious message to check, a question, someone who already lost money, ...), how urgent it is and what should happen next. It uses fast rules first and asks Gemini only when the rules are unsure.

```mermaid
flowchart LR
    S0["message"]
    S1["clean text"]
    S2["emergency check"]
    S3["rules"]
    S4["(Gemini if unsure)"]
    S5["combine"]
    S6["TriageResult"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5 --> S6
```

**What's inside (technical):**

- class TriageAgent(settings, gemini): this is Agent 1.
- TriageAgent.run(TriageInput) -> TriageResult
  Classifies the message: intent (verify / recover / learn / chitchat / grounded / unclear), language,
  urgency (normal / high / critical), signals (e.g. otp_disclosed, financial_loss, suspicious_link_clicked),
  and route (agent_2_investigation, agent_3_urgent, info_response, chitchat_response, clarification ...).
  Steps: normalize text -> detect_emergencies -> deterministic_intent rules -> Gemini only if rules are
  unsure -> triage_rules.decide combines everything. If Gemini fails it falls back to the rules result.
- _python_reason(intent, signals) -> str: writes the short 'reason' text when Gemini was not used.

#### `app/agents/triage_rules.py`

The fixed rules Agent 1 uses to pick the message type and urgency without any AI, for example: a message with a link is something to check; 'I lost money' is urgent.

```mermaid
flowchart LR
    S0["cleaned message + detected signals"]
    S1["rules"]
    S2["message type, urgency, next step"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- deterministic_intent(normalized) -> (Intent, confidence): guesses intent with regex rules only
  (e.g. a link/phone number present -> verify; 'hi' -> chitchat).
- has_artifact(normalized) -> bool: does the message contain something to check (URL, phone, forwarded text)?
- urgency_for(signals) -> Urgency: critical signals (money lost, OTP/PIN given) -> critical; some -> high.
- max_urgency(a, b) -> Urgency: picks the more urgent of two.
- decide(...) -> Decision: final merge of rules + Gemini + emergency signals + conversation context.
  Safety rules always win over Gemini (e.g. money already lost is always urgent).
- class Decision: intent, urgency, route, requires_* flags, confidence, signals, overridden.

#### `app/agents/context_manager.py`

Looks at the earlier messages in the chat (if any were sent) to understand short follow-ups like 'is this real?' and to know whether the user already pasted a suspicious message before.

```mermaid
flowchart LR
    S0["current message + chat history"]
    S1["find previous suspicious message / follow-up"]
    S2["context summary"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- analyze_context(current_text, history) -> ContextAnalysis
  Looks at earlier chat turns: carries forward emergency signals, notices a correction ('no I meant...'),
  a follow-up safety question ('is it safe now?'), the previous language, and builds the turns sent to Gemini.
- class ContextAnalysis: used, carried_signals, previous_had_artifact, is_correction,
  is_followup_safety_question, previous_language, user_history_text, turns_for_llm.

#### `app/utils/input_normalizer.py`

Cleans the user's message before anything else reads it: fixes spacing and odd characters, hides OTPs and card numbers for logs and Gemini, detects the language and finds simple features like links.

```mermaid
flowchart LR
    S0["raw message"]
    S1["clean copy for matching + safe copy for Gemini + language + features"]
    S0 --> S1
```

**What's inside (technical):**

- normalize(text) -> NormalizedInput: removes invisible / control characters and extra spaces, truncates long
  text, and sets features: has_url, has_phone, greeting, suspicious content, question, prompt injection ...
- detect_language(text) -> Language: from the script (Devanagari, Tamil ...) and Hinglish/Marathi marker words.
- mask_sensitive(text) -> str: hides digit runs (OTP, PIN, card, account, phone) and emails / UPI IDs before logging or Gemini.
- class NormalizedInput: original, clean, match_text, llm_text, is_empty, truncated, has_url, has_phone, features.

#### `app/utils/emergency_detection.py`

Finds emergencies without AI: the user says they already shared an OTP, lost money, installed a remote app, and so on, in English, Hinglish, Hindi and some other Indian languages. It ignores warnings like 'never share your OTP' and questions like 'what if I shared my OTP?'.

```mermaid
flowchart LR
    S0["cleaned message"]
    S1["language rule packs"]
    S2["skip negations/questions/pasted scam text"]
    S3["emergency signals"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- detect_emergencies(text) -> EmergencyAssessment
  Finds emergency signals with regex rules in English, Hinglish, Hindi, Marathi, Bengali and Tamil:
  money lost, OTP / UPI PIN shared, card compromised, remote-access app installed, link clicked ...
  It ignores negated ('I did NOT share OTP') and hypothetical ('what if I share...') sentences.
- EmergencyAssessment: signals, negated, hypothetical, fraud_context; .urgency -> Urgency.
- class Rule + EN_RULES / HINDI_RULES / ...: one regex per signal per language (LANGUAGE_PACKS).

#### `app/prompts/triage_prompt.py`

The instructions text sent to Gemini for Agent 1, telling it how to classify a message and what format to answer in. Never shown to users.

```mermaid
flowchart LR
    S0["message + context"]
    S1["build prompt text"]
    S2["sent to Gemini by the triage agent"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- SYSTEM_INSTRUCTION: the rules text given to Gemini for Agent 1 (how to pick intent / language / signals).
- build_triage_contents(message, history) -> str: wraps the user message and recent turns safely
  (escaped, so text inside the message cannot act as instructions).
- PROMPT_VERSION: version tag stored in logs.

#### `app/schemas/triage.py`

Defines the exact shape of Agent 1's input and output (message types, urgency levels, signals), so every part of the code and Gemini agree on the same fields.

```mermaid
flowchart LR
    S0["data in"]
    S1["checked against these shapes"]
    S2["TriageInput / TriageResult"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- Enums: Intent (verify, recover, learn, chitchat, grounded, unclear), Urgency (normal, high, critical),
  Route (agent_2_investigation, agent_3_urgent, info_response, trusted_info_response, chitchat_response,
  clarification), Language (English, Hindi, Hinglish, Tamil, ... Unknown),
  Signal (financial_loss, otp_disclosed, upi_pin_disclosed, remote_access_installed, suspicious_link_clicked,
  hypothetical, negated_emergency, prompt_injection_suspected, ...).
- CRITICAL_SIGNALS / HIGH_SIGNALS / EMERGENCY_SIGNALS: which signals make a message urgent.
- TriageInput {message, context, request_id}: what Agent 1 receives.
- GeminiTriageOutput: the JSON shape Gemini must answer with.
- TriageResult: what Agent 1 returns (intent, language, urgency, signals, route, confidence, reason, classifier ...).

#### `app/services/triage_reply_adapter.py`

Fixed, safe WhatsApp replies built only from Agent 1's result: the backup when Agent 3 is switched off (`AGENT3_ENABLED=false`), the "something crashed" reply, and per-route fallback texts that Agent 3's Response Agent borrows.

```mermaid
flowchart LR
    S0["TriageResult"]
    S1["pick reply template for urgency / route and language"]
    S2["reply text"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- build_reply(TriageResult) -> str: critical urgency -> emergency steps (call 1930, block card ...); high urgency ->
  caution reply; otherwise a fixed reply per route (_ROUTE_REPLIES). Used only when AGENT3_ENABLED=false.
- _ROUTE_REPLIES: also used by agents/response_agent.py as a last-resort fallback.
- SAFE_ERROR_REPLY: the reply used when something crashes (always contains the 1930 helpline).

#### `app/services/message_service.py`

The original simple reply logic ('hi' -> 'hello'), still used when Agent 1 is switched off.

```mermaid
flowchart LR
    S0["message"]
    S1["contains 'hi'?"]
    S2["'hello' or default reply"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- generate_reply(message) -> str: Day-1 reply. Returns GREETING_REPLY if the text contains 'hi', else DEFAULT_REPLY.
  Used only when TRIAGE_ENABLED=false.

### Shared services

#### `app/services/gemini_service.py`

The one place that talks to Google Gemini. Every agent uses it. It sends the prompt, waits with a time limit, retries on temporary errors, and checks the answer has the required format. It never logs messages or the API key.

```mermaid
flowchart LR
    S0["prompt + expected format"]
    S1["call Gemini (timeout, retries)"]
    S2["check answer"]
    S3["structured result or error"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class GeminiService(settings): the only place that talks to Google Gemini.
- GeminiService.generate_structured(system_instruction, contents, schema, ...) -> schema instance
  Sends a prompt and forces Gemini to answer in the given Pydantic JSON shape; validates the answer.
  Retries on timeouts / 5xx / rate limits within a total time budget.
- GeminiService.available() -> bool, .model -> model name.
- Errors it raises: GeminiNotConfiguredError (no key), GeminiTimeoutError, GeminiRateLimitError (429),
  GeminiUnavailableError, GeminiInvalidOutputError (bad JSON), GeminiAuthError, GeminiModelNotFoundError.
  Callers catch these and fall back to rules. The API key is never logged.

#### `app/services/investigation_service.py`

Runs Agent 2 from start to finish with one call: give it the message and Agent 1's result, it runs the Investigator, then the Risk Analyzer, and returns the final verdict. If something breaks it still returns a safe result (never 'SAFE' just because something failed).

```mermaid
flowchart LR
    S0["message + Agent 1 result"]
    S1["Investigator (evidence)"]
    S2["Risk Analyzer (score)"]
    S3["InvestigationResult"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class InvestigationService(settings, runtime): glue for Agent 2.
- InvestigationService.investigate(InvestigationInput) -> InvestigationResult
  Calls InvestigatorAgent.investigate (if it crashes, retries with the message only), then
  RiskAnalyzerAgent.assess, then packs everything into the final InvestigationResult JSON
  (verdict, risk_score, evidence, matched_reports, matched_campaigns, sources, explanation, duration_ms).

### Agent 2: Investigation & Risk

#### `app/agents/investigator_agent.py`

Agent 2, part 1. It gathers evidence about a message: finds links, phone numbers and UPI IDs, spots scam tricks, asks Gemini what the message is about, then searches the scam database for matching official advisories, news and user reports, and finds related scam campaigns. It collects facts only; it does not give the verdict.

```mermaid
flowchart LR
    S0["message"]
    S1["links/numbers/tricks"]
    S2["Gemini reading"]
    S3["database search"]
    S4["campaigns"]
    S5["evidence list"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5
```

**What's inside (technical):**

- class InvestigatorAgent(settings, runtime): first half of Agent 2. Collects FACTS, does not decide.
- InvestigatorAgent.investigate(InvestigationInput) -> InvestigationEvidence
  1. extract_indicators: URLs, domains, phone numbers, UPI IDs, APK names from the message.
  2. detect_tactics / infer_categories: rule-based tactics (urgency, OTP request, threat ...) and scam type.
  3. Gemini (optional): category, impersonated entity, 'looks legitimate?' summary.
  4. HybridSearcher.search: finds matching official advisories / news / user reports
  (indicator, keyword, semantic, category signals). Each hit becomes an Evidence item with match_reasons.
  5. Matches known scam campaigns by vector similarity.
- Constants: MAX_EVIDENCE, MAX_CAMPAIGNS, MIN_RELEVANCE limit how much evidence is kept.

#### `app/agents/risk_analyzer_agent.py`

Agent 2, part 2. It turns the evidence into a risk score (0-100) using fixed, explainable points (for example 'asks for OTP' = 35 points), a separate confidence, a verdict (SAFE / SUSPICIOUS / KNOWN_SCAM), warning signs, advice and whether the user should act urgently.

```mermaid
flowchart LR
    S0["evidence"]
    S1["add points per warning sign and matched report"]
    S2["score, confidence"]
    S3["verdict + advice"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class RiskAnalyzerAgent(settings): second half of Agent 2. Turns evidence into a decision. No Gemini.
- RiskAnalyzerAgent.assess(InvestigationInput, InvestigationEvidence) -> RiskAssessment
  Adds points for each factor (TACTIC_POINTS for tactics, risky links, indicator matches, official advisories,
  category-only matches get few points), caps each group (CAPS), then sets:
  verdict SAFE / SUSPICIOUS / KNOWN_SCAM, risk_score 0-100, risk_level low/medium/high/critical, confidence,
  warning signs, recommended actions and escalation (none / advise_caution / recommend_reporting / urgent_assistance).
- HARD_TACTICS / REQUEST_TACTICS: tactics that count as strong scam proof.
- _level(score) -> RiskLevel, _severity(points) -> 'low'/'medium'/'high'.

#### `app/prompts/investigation_prompt.py`

The instructions sent to Gemini for Agent 2: describe the user's message (scam type, tricks used, who it pretends to be). Gemini only describes; Python decides the verdict.

```mermaid
flowchart LR
    S0["user message"]
    S1["build prompt text"]
    S2["Gemini"]
    S3["MessageAnalysis"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- SYSTEM_INSTRUCTION: rules for Gemini when Agent 2 analyses a message (category, impersonated entity,
  legitimate or not). Gemini only describes; it does not give the verdict.
- build_investigation_contents(message, history) -> str: escaped message + context for Gemini.

#### `app/schemas/investigation.py`

Defines the exact shape of Agent 2's input and output: verdict, risk score, evidence, matched reports, campaigns, warning signs, advice and why each report matched.

```mermaid
flowchart LR
    S0["data"]
    S1["checked against these shapes"]
    S2["InvestigationInput / InvestigationResult"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- Enums: Verdict (SAFE, SUSPICIOUS, KNOWN_SCAM), RiskLevel (low..critical),
  EscalationLevel (none, advise_caution, recommend_reporting, urgent_assistance),
  MatchType (indicator, keyword, semantic, hybrid, category).
- InvestigationInput {message, triage, context, ...}: what Agent 2 receives.
- Indicator, DetectedTactic, Evidence (one matched record + match_reasons), MatchedReport, MatchedCampaign.
- InvestigationEvidence: everything the investigator found (output of InvestigatorAgent).
- RiskFactor, WarningSign, EscalationRecommendation, RiskAssessment: output of RiskAnalyzerAgent.
- InvestigationResult: the final JSON returned by /investigate.

### Database

#### `app/db/session.py`

Connects to the database (PostgreSQL, or SQLite for a local test), creates the tables and search indexes, and safely adds any new columns to an existing database without deleting anything.

```mermaid
flowchart LR
    S0["DATABASE_URL"]
    S1["connect"]
    S2["create tables + indexes"]
    S3["add missing columns"]
    S4["sessions for other files"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class Database(settings): opens the database (PostgreSQL or SQLite).
  .session() -> a transaction (commit on success, rollback on error); .ping() -> bool;
  .init_schema(): creates missing tables, then .migrate() -> list[str]: adds missing columns (safe, additive only).
- get_database(settings) -> Database: one shared instance.
- DatabaseUnavailableError: raised when the database cannot be reached.

#### `app/db/models.py`

Describes every database table: sources and their progress, collected reports, user reports, links and phone numbers, scam campaigns, and a log of every collection run.

```mermaid
flowchart LR
    S0["Python classes"]
    S1["database tables (intel_sources, intel_records, user_observations, ... collection_runs)"]
    S0 --> S1
```

**What's inside (technical):**

- Database tables (SQLAlchemy):
  IntelligenceSource: one row per source (RBI, CERT-In, I4C, PIB, news), reliability, etag, history cursor.
  ScamIntelRecord: one advisory / article: text, status (extracted / rules_extracted / irrelevant / pending),
  category, tactics, modus_operandi, impersonated_entities, rejection_reason, filter_version, embedding.
  UserObservation + ObservationReport: user-reported scam messages (redacted) and who reported them (hashed).
  SuspiciousIndicator: URLs / phones / UPI IDs found in records or reports.
  ScamCampaign + CampaignObservation: groups of similar scams and their members.
  CollectionRun: one row per collector run (fetched, new, irrelevant, deferred, errors ...) for monitoring.
- EmbeddingType: stores vectors as pgvector on PostgreSQL, as JSON on SQLite.
- utcnow() / as_utc(): time helpers.

#### `app/db/repositories.py`

Ready-made database questions and updates used by the rest of the code, for example 'is this report already stored?', 'which reports still need Gemini?', 'count distinct people who reported this'.

```mermaid
flowchart LR
    S0["code asks a question"]
    S1["repository runs the SQL query"]
    S2["rows back as Python objects"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- Small helper classes that run the SQL queries, one per table:
  SourceRepository: get_by_key, list_all, ensure (create if missing), record_check.
  IntelRecordRepository: get_by_external, fingerprint_exists (duplicate check), add,
  needing_extraction (records still waiting for Gemini), missing_embeddings, count_by_status.
  IndicatorRepository: add, find_matches (exact URL/phone/UPI lookups), for_observation, count.
  ObservationRepository: by_fingerprint, by_template, add, register_submitter, count.
  CampaignRepository: get, live, add, link, counts, activity_times, move_links (merge), count_by_status.

### Collectors (downloading sources)

#### `app/intelligence/collectors/http.py`

Downloads web pages politely: says honestly who it is, obeys each site's robots.txt rules and speed limits, asks 'has this changed?' so unchanged pages are not downloaded again, and retries on errors.

```mermaid
flowchart LR
    S0["URL"]
    S1["robots.txt allowed?"]
    S2["wait if needed"]
    S3["download (If-Modified)"]
    S4["page text or 'not changed'"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class HttpFetcher(settings): .fetch(url, etag, last_modified) -> FetchResult
  Checks robots.txt (_RobotsCache), waits for the crawl delay, sends an honest User-Agent, uses
  If-None-Match / If-Modified-Since, retries 429/5xx, stops at MAX_BYTES.
- FetchResult: url, status, body, etag, last_modified, not_modified; .text() -> decoded text.
- FetchError(kind, status): raised for blocked by robots, HTTP errors, too large, timeouts.

#### `app/intelligence/collectors/parsing.py`

Turns downloaded pages into usable text: reads RSS/Atom feeds, removes HTML tags and scripts, and reads dates in Indian and international formats.

```mermaid
flowchart LR
    S0["raw feed / HTML"]
    S1["safe parse"]
    S2["clean text, titles, links, dates"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- parse_feed(data) -> list[FeedEntry]: reads RSS and Atom feeds (title, link, guid, date, summary, content).
- html_to_text(markup) -> str: readable text from HTML (skips scripts / styles / navigation).
- collapse_html / strip_tags: small HTML cleaners.
- parse_date(value, naive_tz) -> datetime | None: understands many date formats; IST when no zone given.
- ParseError: raised for broken feeds.

#### `app/intelligence/collectors/base.py`

The common template every collector follows: what a source is (name, URL, how trusted it is) and what a collected item looks like (title, link, date, text).

```mermaid
flowchart LR
    S0["each collector"]
    S1["fills this template"]
    S2["pipeline can treat all sources the same way"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- SourceDefinition: fixed facts about a source (key, name, organization, type, reliability, URLs,
  require_india_relevance, lenient_relevance, supports_history).
- CollectedItem: one fetched item (external_id, title, url, published_at, summary, content).
- CollectionResult: items + not_modified + etag + warnings + next_cursor + history_complete.
- class Collector (abstract): .collect() -> CollectionResult (newest items),
  .collect_history(cursor, max_pages) -> CollectionResult (older items; default: none).

#### `app/intelligence/collectors/feeds.py`

Collects RSS feeds: RBI press releases and three cyber-security news sites. It downloads the feed, takes each item's title, link, date and text, and passes them to the pipeline.

```mermaid
flowchart LR
    S0["RSS URL"]
    S1["download (only if changed)"]
    S2["parse items"]
    S3["title, link, date, text"]
    S4["pipeline"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class RssCollector: generic RSS collector. .collect() -> CollectionResult (uses etag / not-modified),
  .item_id(link, guid, title) -> stable id.
- class RBIPressReleaseCollector: RBI press-release feed (official).
- _news(...) -> builds news collectors: The Hacker News, BleepingComputer, Krebs on Security.

#### `app/intelligence/collectors/certin.py`

Collects CERT-In advisories. It downloads CERT-In's yearly advisory list page by page, reads each advisory code, title and date, opens the full advisory page for fraud-related ones, and passes them on. In history mode it walks back through older pages and years.

```mermaid
flowchart LR
    S0["year list page"]
    S1["advisory codes, titles, dates"]
    S2["fraud-related? fetch full page"]
    S3["items"]
    S4["pipeline"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class CertInAdvisoryCollector: CERT-In advisories (official).
  .collect() -> latest advisories of the current year (fetches up to MAX_DETAIL_FETCHES detail pages).
  .collect_history(cursor 'YEAR:OFFSET', max_pages) -> older pages (&next=15, 30 ...) back to
  INTEL_HISTORY_EARLIEST_YEAR; returns next_cursor so the next run continues.

#### `app/intelligence/collectors/i4c.py`

Collects from the I4C website: the advisories list (titles, dates, summaries, PDF links) and the list of PIB cyber-crime press releases. Normal runs take the newest items; history mode takes the whole list.

```mermaid
flowchart LR
    S0["I4C page"]
    S1["find each advisory / press release"]
    S2["title, date, summary, link"]
    S3["pipeline"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class I4CAdvisoryCollector: I4C (cybercrime.gov.in) advisories. lenient_relevance=True.
- class PIBCyberCrimeReleaseCollector: PIB cyber-crime press releases.
  For both: .collect() -> newest items (capped); .collect_history() -> one uncapped pass of the
  full list page, then history_complete=True.

#### `app/intelligence/collectors/registry.py`

The list of all sources that are collected, plus the sources that are NOT collected and why (NPCI, PIB Fact Check, cybercrime.gov.in).

```mermaid
flowchart LR
    S0["settings"]
    S1["which sources are switched on"]
    S2["list of collectors for the worker"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- COLLECTOR_CLASSES: list of all collector classes; DEFINITIONS: source key -> SourceDefinition.
- build_collectors(settings, fetcher) -> list[Collector]: only the sources enabled in settings.
- UNAVAILABLE_SOURCES: sources we cannot collect (and why).

### Processing and understanding reports

#### `app/intelligence/pipeline.py`

The main processing line for collected reports. For each item: skip it if already stored, check if it is about a scam (keywords, then Gemini), pull out the scam details, clean the text, turn it into an embedding (numbers that capture meaning) and save it. Rejected items are saved with the reason so they can be checked again later. Every run is logged with its counts.

```mermaid
flowchart LR
    S0["item"]
    S1["duplicate?"]
    S2["scam-related?"]
    S3["Gemini extraction"]
    S4["search text"]
    S5["embedding"]
    S6["save + log run"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5 --> S6
```

**What's inside (technical):**

- class IngestionPipeline(db, settings): saves collected items into the database.
  .run_collector(collector) -> SourceRunStats: fetch new items -> skip duplicates -> relevance check ->
  extraction (Gemini or rules) -> indicators -> embedding -> save. Writes a CollectionRun row.
  .run_history(collector) -> SourceRunStats: same, for older pages, resuming from the saved cursor.
  .reprocess(limit, source_key, dry_run) -> dict: re-checks items rejected by an older filter version.
  .backfill() -> dict: gives pending / rules-only items a Gemini extraction and missing embeddings.
  .ensure_source(definition) -> int: creates the source row if needed.
- SourceRunStats: fetched, new, updated, duplicates, irrelevant, deferred, failed, gemini/rules counts.
- search_text_for(record, outcome) -> str: the text used for keyword search.

#### `app/intelligence/taxonomy.py`

The scam word lists and pattern rules: which words mean 'this is about fraud' (English and Indian languages), which phrases show a scam trick (asks for OTP, threatens arrest, ...), and how to guess the scam category from them.

```mermaid
flowchart LR
    S0["text"]
    S1["match scam words and trick patterns"]
    S2["relevant? + tricks + likely category"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- detect_tactics(text) -> list[TacticHit]: finds scam tactics (urgency, OTP request, threat, fake authority ...),
  skipping protective advice like 'never share your OTP'.
- detect_channels(text) -> list[Channel]: sms, whatsapp, call, email ...
- infer_categories(text, tactics) -> list[ScamCategory]: likely scam types from keywords.
- relevance_check(text, require_india, lenient) -> RelevanceDecision(relevant, reason, matched):
  first filter that decides if an article is about fraud (English + Indian-language terms).
- is_fraud_relevant(text) -> bool: old wrapper around relevance_check.
- normalize_category(value) -> ScamCategory: maps synonyms to one category.
- FILTER_VERSION = 2: bumping it makes old rejected records get re-checked.

#### `app/intelligence/extraction.py`

Reads one collected report and pulls out structured scam details. It asks Gemini (within a per-cycle limit), keeps only links/numbers that really appear in the text, and uses simple rules if Gemini is unavailable.

```mermaid
flowchart LR
    S0["report text"]
    S1["keyword check"]
    S2["Gemini (if allowed)"]
    S3["verify links/numbers"]
    S4["scam details (or rules)"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class IntelExtractor(settings, gemini): reads one article and pulls out structured scam facts.
  .extract(...) -> ExtractionOutcome: asks Gemini (IntelExtraction schema); if Gemini is off, over budget
  (INTEL_GEMINI_MAX_CALLS_PER_CYCLE) or fails, falls back to .rules().
  .rules(text, lenient) -> ExtractionOutcome: regex-only extraction (tactics, channels, categories, indicators).
  .reset_budget(), .budget_left -> bool: Gemini call counter per cycle.
- ExtractionOutcome: method, is_fraud_related, category, tactics, warning_signs, indicators, modus_operandi,
  impersonated_entities, relevance_reason, rejection_stage, needs_model (wait for Gemini), error.

#### `app/prompts/intel_extraction_prompt.py`

The instructions sent to Gemini when it reads one collected report (advisory or news article): decide if it is about a scam, and pull out the scam type, method, impersonated organisation, warning signs, links/numbers and advice, using only what the report says.

```mermaid
flowchart LR
    S0["report title + text"]
    S1["build prompt"]
    S2["Gemini"]
    S3["IntelExtraction"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- SYSTEM_INSTRUCTION: rules for Gemini when reading an advisory / news article: is it about fraud
  (include / exclude lists), why (relevance_reason), category, modus_operandi, impersonated_entities, indicators.
- build_extraction_contents(...) -> str: escaped title + text of the article.
- PROMPT_VERSION = v2.

#### `app/schemas/intelligence.py`

The shared word lists for scams (categories like 'digital_arrest', tricks like 'asks for OTP', channels like 'SMS') and the exact answer format Gemini must use when it reads a report or a message.

```mermaid
flowchart LR
    S0["used by collectors, extraction, search and Agent 2"]
    S1["everyone uses the same names"]
    S0 --> S1
```

**What's inside (technical):**

- Enums: ScamCategory (digital arrest, KYC, job, investment, ...), Channel (sms, whatsapp, call ...),
  Tactic (urgency, otp_request, threat ...), IndicatorKind (url, domain, phone, upi ...),
  SourceType (official, news ...), VerificationStatus.
- IntelExtraction: the JSON shape Gemini must fill for each advisory (is_fraud_related, relevance_reason,
  scam_category, modus_operandi, impersonated_entities, tactics, warning_signs, URLs, phones, recommendations).
- MessageAnalysis: the JSON shape Gemini fills when Agent 2 analyses a user message.
- ObservationReceipt: answer of POST /observations (stored?, duplicate?, ids, category, message).

#### `app/intelligence/indicators.py`

Finds links, website names, phone numbers, UPI IDs, e-mails and risky app names in text, and flags dangerous-looking links (short links, fake bank look-alikes, strange domains). It never opens a link.

```mermaid
flowchart LR
    S0["text"]
    S1["find links/numbers/UPI/apps"]
    S2["normalise"]
    S3["risk notes for suspicious links"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- extract_indicators(text) -> list[ExtractedIndicator]: finds URLs, bare domains, emails / UPI IDs,
  Indian mobile, toll-free and international numbers, APK file names and remote-access apps (AnyDesk ...).
- normalize_url(raw) -> (url, host) | None, registrable_domain(host) -> 'example.co.in', refang('hxxp') -> 'http'.
- is_official_domain(host) -> bool: gov.in / known bank domains.
- domain_risk_notes(host, url) -> list[str]: shortener, risky TLD, look-alike brand words, raw IP ...
- indicator_key(kind, value) -> str, indicator_in_text(candidate, text): used for exact matching.

#### `app/intelligence/normalization.py`

Text cleaning helpers: makes a standard copy of text, creates fingerprints to spot exact and near-identical copies, picks out important keywords, detects language, and hides personal details (OTPs, card numbers, Aadhaar, e-mails) before anything is stored.

```mermaid
flowchart LR
    S0["text"]
    S1["clean copy"]
    S2["fingerprint / template / keywords / language / redacted copy"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- clean_text, canonical(text) -> str: normalized text for comparison.
- fingerprint(text) / content_fingerprint(...) -> str: hash used to detect duplicates.
- template_text / template_hash: same hash for messages that differ only in numbers / names.
- keywords(text) -> list[str]: important words (stop-words removed) for keyword search.
- build_search_text(...) -> str, language_of(text) -> Language.
- redact_personal(text) -> str: removes Aadhaar, PAN, card / long numbers, OTP codes, names, emails
  before a user report is stored.

#### `app/intelligence/embeddings.py`

Turns text into embeddings: a list of 384 numbers that captures meaning, so 'bijli kat jayegi' and 'electricity will be cut' end up close together. Uses a free multilingual model that runs locally.

```mermaid
flowchart LR
    S0["text"]
    S1["load model (first time)"]
    S2["384 numbers (embedding)"]
    S3["stored / compared"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class EmbeddingService(settings): turns text into a 384-number vector (multilingual-e5-small) for
  meaning-based search.
  .embed(texts) -> list[vector] | None, .embed_one(text) -> vector | None (None if the model is unavailable).
  .enabled / .available / .model_name.
- get_embedding_service(settings) -> EmbeddingService: shared, loads the model lazily.

### Searching

#### `app/intelligence/search.py`

Finds stored reports that match a user's message using five signals: same link/phone/UPI, same keywords, similar meaning (embeddings), same scam type and tricks, and how trusted and recent the source is. A weak single signal is not enough. Each match carries the reasons it matched.

```mermaid
flowchart LR
    S0["message"]
    S1["indicator lookup + keyword search + meaning search + category match"]
    S2["combine"]
    S3["ranked matches"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- class HybridSearcher(db, settings): finds stored intelligence that matches a message.
  .search(session, query_text, query_vec, indicator_pairs, limit, categories, tactics, explain) -> SearchOutcome
  Signals: exact indicator match, keyword coverage, semantic similarity, same category + shared tactics.
  Drops weak single-signal matches (meaning-only < 0.88, keyword-only < 0.30). Ranks by relevance,
  then reliability and freshness. explain=True also returns diagnostics.
  .nearest_records / .nearest_observations: vector search (pgvector on Postgres, Python on SQLite).
  .keyword_observations, .semantic_score.
- SearchHit: kind, id, scores, matched_indicators, relevance, rank_score, reasons; match_type -> indicator /
  keyword / semantic / hybrid / category.
- SearchOutcome: hits + which methods were used + errors + diagnostics.

#### `app/intelligence/similarity.py`

Small maths helpers: how similar two embeddings are, how similar two texts are word by word, how to merge several ranked lists, and how much newer reports count more than old ones.

```mermaid
flowchart LR
    S0["two items"]
    S1["similarity score; several rankings"]
    S2["one merged ranking; age"]
    S3["freshness"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- cosine(a, b) / cosine_many(query, matrix): how similar two vectors are (0..1).
- shingles(text, n), jaccard(a, b), near_duplicate(a, b, threshold) -> bool: text overlap checks.
- reciprocal_rank_fusion(rankings, k) -> dict: merges several ranked lists into one.
- freshness(age_days, half_life_days) -> 0..1: newer reports score higher.

### User reports and campaigns

#### `app/intelligence/observations.py`

Saves a scam message that a user explicitly agreed to share. It hides personal details first, detects forwarded copies so they are not counted twice, stores who reported it only as a secret code, and adds it to a scam campaign.

```mermaid
flowchart LR
    S0["message + consent"]
    S1["redact"]
    S2["duplicate?"]
    S3["save"]
    S4["count reporter (hashed)"]
    S5["assign campaign"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5
```

**What's inside (technical):**

- class ObservationService(db, settings, embedder, tracker)
  .submit(message, consent, consent_version, submitter_id, channel) -> ObservationReceipt
  Stores a user-reported scam message: requires consent (else ConsentRequiredError), checks length
  (MIN_CHARS..MAX_CHARS), redacts personal data, detects duplicates / near-duplicates, extracts indicators,
  embeds, assigns a campaign. Submitter IDs are stored only as salted hashes.

#### `app/intelligence/clustering.py`

Decides which scam campaign a new message belongs to: same template, very similar meaning, similar meaning with the same scam type, or the same phone number / link.

```mermaid
flowchart LR
    S0["new message"]
    S1["compare with campaigns"]
    S2["best campaign or 'start a new one'"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- choose_cluster(vector, category, indicator_keys, candidates) -> Assignment | None:
  picks the scam campaign a new report belongs to (shared indicator, or similar vector + same category).
- update_centroid(centroid, count, vector) -> new average vector of a campaign.
- connected_groups(candidates) -> list[list[int]]: campaigns similar enough to be merged.
- ClusterCandidate / Assignment(campaign_id, similarity, method).

#### `app/intelligence/campaign_tracker.py`

Keeps scam campaigns up to date: adds messages to campaigns, links official advisories that confirm a campaign, recounts reporters and languages, and merges campaigns that turn out to be the same scam.

```mermaid
flowchart LR
    S0["message or advisory"]
    S1["pick campaign"]
    S2["link"]
    S3["update counts"]
    S4["merge similar campaigns"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class CampaignTracker(db, settings, trends): manages ScamCampaign rows.
  .assign_observation(session, obs, indicator_keys) -> ScamCampaign: put a user report in a campaign (or new one).
  .refresh(session, campaign): recompute counts, languages, variations, indicators, status.
  .link_official_records / .corroborate_record -> int: link official advisories to campaigns.
  .merge_similar(session) -> int: merge near-identical campaigns.

#### `app/intelligence/trend_detector.py`

Gives each campaign a status: unverified (only one report), emerging (new), active (still being reported) or declining, and counts scams per category.

```mermaid
flowchart LR
    S0["campaign activity dates"]
    S1["rules"]
    S2["status; all campaigns"]
    S3["trends per category"]
    S0 --> S1 --> S2 --> S3
```

**What's inside (technical):**

- classify(times) -> 'unverified' | 'emerging' | 'active' | 'declining': campaign status from report times
  (RECENT_DAYS vs BASELINE_DAYS windows).
- class TrendDetector: .update_campaign(session, c) -> status, .update_all(session) -> counts per status,
  .category_trends(session) -> list[dict] (which scam types are rising).

### Running the collector and monitoring

#### `app/intelligence/runtime.py`

Creates the shared parts once (database connection, Gemini, embedding model, search, campaign tracker) so the API and the background worker reuse them instead of creating new ones each time.

```mermaid
flowchart LR
    S0["settings"]
    S1["build database + Gemini + embeddings + search + tracker"]
    S2["shared runtime"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- class IntelligenceRuntime: one bundle of shared objects: settings, gemini, embedder, db, searcher, tracker.
- build_runtime(settings, gemini) -> IntelligenceRuntime: creates them (works even if the DB is down: db_error set).
- get_runtime() -> IntelligenceRuntime: cached shared instance used by the API and worker.

#### `app/intelligence/worker.py`

The background collector and its commands. Every few hours it collects new reports from each source, collects some older ones, re-checks rejected reports, finishes reports Gemini skipped, and updates campaigns. Commands: init-db, collect, run, history, reprocess, explain, trends, warmup, status.

```mermaid
flowchart LR
    S0["every N hours: new items"]
    S1["older pages"]
    S2["re-check rejected"]
    S3["Gemini backfill"]
    S4["update campaigns"]
    S0 --> S1 --> S2 --> S3 --> S4
```

**What's inside (technical):**

- class IntelligenceScheduler(runtime): the background collector.
  .run_cycle() -> dict: reset Gemini budget -> new items from every source -> older history pages ->
  re-check old rejections -> backfill Gemini extraction / embeddings -> update campaigns and trends.
  .run_history() -> list[dict]: collects older pages for sources that support history.
  .update_campaigns() -> dict: merges similar campaigns, updates trend status.
  .run_forever(stop): run_cycle every INTEL_COLLECTION_INTERVAL_MINUTES.
- status_report(runtime) -> dict: counts + monitoring stats (used by GET /intel/status and 'status').
- main(argv): command line: python -m app.intelligence.worker
  init-db | collect [--source] | run | history [--source --pages --restart] | reprocess [--limit --dry-run]
  | trends | warmup | status | explain "text".

#### `app/intelligence/monitoring.py`

Builds the health report: how many reports are stored, by source, category and status, how many have embeddings, why reports were rejected, what each collection run did, and (explain) why stored reports match a message or not.

```mermaid
flowchart LR
    S0["database rows + run log"]
    S1["counts and reasons"]
    S2["status report / explanation"]
    S0 --> S1 --> S2
```

**What's inside (technical):**

- record_statistics(session) -> dict: records by status and source, date ranges, usable records per category,
  rejection reasons, how many await reprocessing.
- run_statistics(session) -> dict: totals per source and mode plus the 30 latest CollectionRun rows.
- explain_match(runtime, message) -> dict: read-only; shows indicators, tactics, categories and each search
  candidate with the reason it was kept or dropped. Used by POST /intel/explain and 'worker explain'.
