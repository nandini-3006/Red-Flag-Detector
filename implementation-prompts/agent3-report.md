# Agent 3: full report (Response Agent, Panic Mode, conversation memory, human handoff)

Written for: anyone on the team who needs to understand, explain or test Agent 3.
> **Update (LangGraph milestone):** every message now runs through one LangGraph graph (Agent 3's controller decides
> whether Agent 1 / Agent 2 run). The per-message flow below is still correct for what each agent does; the wiring,
> Redis cache, checkpoints and workers are described in [langgraph-integration-report.md](langgraph-integration-report.md).

Diagrams are Mermaid: they render on GitHub, and in VS Code with a Mermaid preview extension.

---

## 1. What Agent 3 does

Agent 3 is the part of Red Flag Detector that **talks back to the user**.
- Agent 1 (triage) has already worked out what the user wants and how urgent it is.
- Agent 2 (investigation) has already checked the message against official scam reports.

For every message, Agent 3 picks one of three actions:

| Action | When | What the user gets |
|---|---|---|
| `NORMAL_RESPONSE` | Chat, questions, "is this message a scam?" | An explanation in the user's language: verdict line, reasons, matching official reports, what to do. Gemini writes the wording; Python checks it. |
| `PANIC_MODE` | The user is a victim **right now**: money lost, OTP/PIN shared, remote-access app installed, account taken over | Fixed emergency steps (call 1930, block card...). Then up to 9 incident questions, **one at a time**. Then a complaint draft for the user to CONFIRM, CHANGE or CANCEL. |
| `HUMAN_HANDOFF` | The user asks for a human ("talk to a human", "insaan se baat") | A handoff message with the support case number (e.g. `RFD-000012`). The case appears in the support dashboard. |

What Agent 3 also does on every message:
- **Remembers the conversation** in the database, so the next message continues where the last one stopped. This works even after a server restart.
- **Protects privacy.** The user id is stored only as a salted hash. OTPs, PINs, passwords and card numbers are removed before anything is saved or sent to Gemini.
- **Opens a support case.** In Panic Mode or on a handoff it opens **one** support case for that conversation, sets its priority and routes it to a team.
- **Always answers**, even if Gemini, Agent 2 or the database is down.

---

## 2. Where Agent 3 sits in the whole system

```mermaid
flowchart LR
    U["WhatsApp user"] --> K["Kipps.AI bot"]
    K -->|"POST /api/v1/message"| R["routes/message.py"]
    R --> S["Agent3Service.handle<br/>(services/agent3_service.py)"]
    S --> A1["Agent 1: Triage<br/>agents/triage_agent.py"]
    S --> AS["Action Selector<br/>agents/action_selector.py"]
    S --> A2["Agent 2: Investigation<br/>services/investigation_service.py"]
    A2 --> DB2[("Scam Intelligence<br/>intel_records")]
    S --> RA["Response Agent<br/>agents/response_agent.py"]
    S --> IC["Incident Collector<br/>agents/incident_collector.py"]
    S --> CS[("conversations +<br/>conversation_messages")]
    S --> SC["support_case_service.py<br/>+ case_routing_service.py"]
    SC --> DB3[("support_cases<br/>teams, notes, events")]
    DB3 --> API["routes/support.py<br/>/api/v1/support/*"]
    API --> D["Human Support Dashboard<br/>dashboard/"]
    S -->|"{reply}"| K --> U
```

---

## 3. All Agent 3 files

**Core Agent 3 files**

| # | File | What it does | Called by |
|---|---|---|---|
| 1 | `app/routes/message.py` | The URLs: `POST /api/v1/message` (public, returns `{reply}`) and `POST /api/v1/agent3` (debug, full result). | Kipps, curl, tests |
| 2 | `app/services/agent3_service.py` | **The conductor.** Runs the whole pipeline for one message: load memory, then Agent 1, Action Selector, Agent 2, reply, support case, save. | routes/message.py, demo seed |
| 3 | `app/agents/action_selector.py` | **The decision.** Picks NORMAL / PANIC / HANDOFF with fixed rules (no AI). | agent3_service |
| 4 | `app/agents/response_agent.py` | Writes normal replies with Gemini, checks them, and falls back to fixed text. | agent3_service |
| 5 | `app/prompts/response_prompt.py` | The Gemini instructions and the packed facts for normal replies. | response_agent |
| 6 | `app/agents/incident_collector.py` | Panic Mode: emergency steps, one question at a time, parses each answer, CHANGE / CONFIRM / CANCEL. | agent3_service |
| 7 | `app/services/complaint_generator.py` | Builds and formats the complaint draft from the collected answers (never guesses). | incident_collector, agent3_service |
| 8 | `app/services/agent3_messages.py` | Every fixed text in English, Hinglish and Hindi (emergency steps, questions, handoff, review...). | collector, responder, service |
| 9 | `app/services/conversation_store.py` | Saves and loads conversations: hashed id, no duplicates, a row lock per message, retry detection. | agent3_service |
| 10 | `app/schemas/agent3.py` | Data shapes: Action, WorkflowStatus, IncidentField, ConversationState, ComplaintDraft, Agent3Input / Agent3Result. | all of the above |
| 11 | `app/utils/secret_redaction.py` | Removes OTP / PIN / CVV / password / card / Aadhaar numbers before anything is stored or sent to Gemini. | store, collector, responder |

**Shared helpers Agent 3 uses**

| File | Role for Agent 3 |
|---|---|
| `app/utils/emergency_detection.py` | Rules that tell "I shared my OTP" (a real emergency) apart from "never share your OTP" or "what if I share it?". |
| `app/services/triage_reply_adapter.py` | `SAFE_ERROR_REPLY` (the crash reply) and per-route fallback texts. Used for all replies when `AGENT3_ENABLED=false`. |
| `app/services/gemini_service.py` | The single place that calls Gemini (timeouts, retries, JSON shape). |
| `app/db/models.py` | Tables: `conversations`, `conversation_messages`, `support_cases`, `support_teams`, `support_agents`, notes and events. |
| `app/config.py` | All `AGENT3_*` / `SUPPORT_*` settings (section 9). |

**Human support (Milestones 2–3, fed by Agent 3)**

| File | What it does |
|---|---|
| `app/services/support_case_service.py` | Opens or updates one case per conversation, sets the priority, and handles every human action with permission checks. |
| `app/services/case_routing_service.py` | Picks the team (industry, then state, then scam category) and creates the `[DEMO]` teams and agents. |
| `app/services/industry_classifier.py` | Works out the industry (banking, telecom...) and the Indian state from the case. |
| `app/routes/support.py` | The support API used by the dashboard. |
| `app/schemas/support.py` | Case statuses, priorities and API shapes. |
| `app/demo/seed_support.py` | Development-only command: 8 demo cases created through the real Agent 3 pipeline. |
| `dashboard/` | The web dashboard where humans work the cases. |
| `scripts/test_agent3.py` | **New.** One-command pass/fail test of Agent 3 (section 11). |

---

## 4. How the files call each other

```mermaid
flowchart TD
    MSG["routes/message.py"] --> SVC["services/agent3_service.py"]
    SVC --> STORE["services/conversation_store.py"]
    SVC --> TRI["agents/triage_agent.py (Agent 1)"]
    SVC --> SEL["agents/action_selector.py"]
    SVC --> INV["services/investigation_service.py (Agent 2)"]
    SVC --> RESP["agents/response_agent.py"]
    SVC --> COL["agents/incident_collector.py"]
    SVC --> COMP["services/complaint_generator.py"]
    SVC --> MSGS["services/agent3_messages.py"]
    SVC --> SUP["services/support_case_service.py"]

    SEL --> EMR["utils/emergency_detection.py"]
    SEL --> COL
    RESP --> PROMPT["prompts/response_prompt.py"]
    RESP --> GEM["services/gemini_service.py"]
    RESP --> RED["utils/secret_redaction.py"]
    RESP --> ADP["services/triage_reply_adapter.py"]
    RESP --> MSGS
    COL --> COMP
    COL --> MSGS
    COL --> RED
    STORE --> RED
    STORE --> MODELS["db/models.py"]
    SUP --> ROUTE["services/case_routing_service.py"]
    SUP --> IND["services/industry_classifier.py"]
    SUP --> MODELS

    SCH["schemas/agent3.py"] -.->|"data shapes used by"| SVC
    SCH -.-> SEL
    SCH -.-> COL
    SCH -.-> RESP
```

---

## 5. What happens to one message

```mermaid
flowchart TD
    IN["Message arrives<br/>POST /api/v1/message"] --> ID{"user_id or<br/>conversation_id given?"}
    ID -->|no| SL["Stateless: no memory, no case"]
    ID -->|yes| H["Salted HMAC hash of the id"]
    H --> OPEN["Get or create the conversation row<br/>+ lock it (one message at a time)"]
    OPEN --> DUP{"Same message_id<br/>seen before?<br/>(Kipps retry)"}
    DUP -->|yes| OLD["Return the stored reply<br/>(nothing re-run)"]
    DUP -->|no| LOAD["Load saved state + last 8 turns"]
    LOAD --> T1
    SL --> T1["Agent 1: triage<br/>intent, urgency, signals, language"]
    T1 --> S1["Action Selector (1st pass)"]
    S1 --> NEED{"NORMAL and Agent 1 says<br/>'needs investigation'?"}
    NEED -->|yes| A2["Agent 2: verdict, risk,<br/>matching official reports"]
    A2 --> S2["Action Selector (2nd pass)"]
    NEED -->|no| ACT
    S2 --> ACT{"Action?"}
    ACT -->|HUMAN_HANDOFF| HO["Fixed handoff text"]
    ACT -->|PANIC_MODE| PM["Incident Collector:<br/>start / next question / review"]
    ACT -->|cancel command| CN["Cancel workflow text"]
    ACT -->|NORMAL_RESPONSE| RA["Response Agent:<br/>Gemini + checks, or fallback"]
    HO --> CASE
    PM --> CASE
    CN --> CASE
    RA --> CASE["Support case sync (SAVEPOINT):<br/>open / update case, priority, team"]
    CASE --> SAVE["Save user message + reply + state<br/>(secrets redacted) and commit"]
    SAVE --> OUT["Return reply"]
    OUT -.->|"any crash"| ERR["SAFE_ERROR_REPLY<br/>(always contains 1930)"]
```

Rules that keep this safe:
- If **Agent 2 fails**, the reply uses fixed fallback text (with a note in the result).
- If the **support case** step fails, it is rolled back on its own; the reply and the chat state are still saved.
- If the **database** fails, the user still gets the reply (`persisted=false`).

---

## 6. How the Action Selector decides (`agents/action_selector.py`)

```mermaid
flowchart TD
    START["Agent 1 result + saved state<br/>(+ Agent 2 result on 2nd pass)"] --> Q1{"User asks for a human?"}
    Q1 -->|yes| HO["HUMAN_HANDOFF"]
    Q1 -->|no| Q2{"Panic workflow already running?<br/>(collecting / awaiting review)"}
    Q2 -->|"yes, user says cancel"| CAN["NORMAL_RESPONSE<br/>+ command 'cancel'"]
    Q2 -->|yes| CONT["PANIC_MODE<br/>+ command 'continue'"]
    Q2 -->|no| Q3{"Agent 1 reports a FRESH harm signal<br/>in THIS message?<br/>money lost, OTP/PIN shared, card,<br/>remote app, account taken over"}
    Q3 -->|"yes (not hypothetical,<br/>not a forwarded scam)"| PANIC["PANIC_MODE<br/>+ command 'start'"]
    Q3 -->|no| Q4{"Urgent (link clicked) or<br/>Agent 2 found a scam the<br/>user already interacted with?"}
    Q4 -->|yes| CAU["NORMAL_RESPONSE<br/>safety_level = caution"]
    Q4 -->|no| NOR["NORMAL_RESPONSE"]
```

Key points:
- **Gemini never makes this decision.**
- A forwarded scam SMS on its own never starts Panic Mode, however dangerous it is: forwarding it does not make the user a victim.
- A harm signal carried over from an old, finished incident does not restart Panic Mode.

---

## 7. Panic Mode, step by step (`agents/incident_collector.py`)

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> collecting: harm reported\n(emergency steps + pre-fill + 1st question)
    collecting --> collecting: answer saved -> next question\n("skip" / "pata nahi" allowed; unclear answer asked once more)
    collecting --> awaiting_review: all questions done\n(complaint draft shown)
    awaiting_review --> collecting: "CHANGE amount" (asks that item again)
    awaiting_review --> confirmed: "CONFIRM"
    collecting --> cancelled: "cancel"
    awaiting_review --> cancelled: "cancel"
    collecting --> collecting: "talk to a human" -> handoff, then "continue" resumes
    confirmed --> [*]
    cancelled --> [*]
```

The 9 incident questions, in this order:
1. amount lost
2. payment method
3. bank / provider
4. transaction reference (UTR)
5. date and time
6. description
7. scammer's numbers / links / UPI IDs
8. what credentials were shared
9. recovery steps already taken

How the questions work:
- Details already in the first message are **pre-filled** and not asked again. For example, "Rs 20,000 kat gaye mere SBI account se" fills the amount and the bank.
- If the user says no money was lost, the payment questions are skipped.
- **Never** asks for an OTP, PIN or password. If the user types one anyway, it is redacted.
- The draft is **not submitted anywhere**. The user files it at cybercrime.gov.in or by calling 1930.
- Typing "show my complaint" after CONFIRM shows the draft again.

---

## 8. Support case life cycle (Agent 3 → humans)

```mermaid
stateDiagram-v2
    [*] --> NEW: Agent 3 PANIC_MODE or HUMAN_HANDOFF\n(priority computed, team routed)
    NEW --> IN_PROGRESS: agent claims / is assigned
    IN_PROGRESS --> NEW: released
    IN_PROGRESS --> RESOLVED: resolved (note required)
    RESOLVED --> IN_PROGRESS: reopened
```

How a case is created and kept up to date:
- **One open case per conversation.** Later messages update the same case. A new escalation after RESOLVED opens a new case linked to the old one.
- **Automatic priority:**
  - critical = money lost or remote access in Panic Mode
  - high = credentials exposed, or a KNOWN_SCAM / urgent handoff
  - medium = SUSPICIOUS
  - low = a plain request

  Automation only raises the priority and never overrides a priority a human set.
- **Routing:** same industry, then the user's state (a state team beats an all-India team), then scam category. Ties go to the lowest team code, so routing is deterministic. If nothing fits, the case goes to `GENERAL_SUPPORT`.
- **Human messages to the user:** support agents do **not** message the user inside WhatsApp yet. The handoff text gives the case reference and the 1930 helpline.

---

## 9. Settings (in `.env`)

| Setting | Default | Meaning |
|---|---|---|
| `TRIAGE_ENABLED` | false | Must be **true**, otherwise `/message` uses the Day-1 reply and Agent 3 never runs. |
| `AGENT3_ENABLED` | true | Run Agent 3 inside `/message`. |
| `AGENT3_DEBUG_ENDPOINT` | false | Turns on `POST /api/v1/agent3` (full JSON result). **Keep false when tunnelled.** |
| `AGENT3_USE_GEMINI` | true | Gemini writes the normal replies. Emergency texts never need Gemini. |
| `AGENT3_RUN_INVESTIGATION` | true | Run Agent 2 inside `/message` when Agent 1 asks for it. |
| `AGENT3_HISTORY_TURNS` | 8 | How many past turns Agent 1 and Gemini see. |
| `AGENT3_RESPONSE_MAX_TOKENS` | 700 | Length limit for Gemini replies. |
| `CONVERSATION_HASH_SALT` | (empty) | Secret salt for hashing user ids. **Set it**: without it a fixed fallback salt is used and a warning is logged. |
| `DATABASE_URL` | none | Needed for memory and support cases. Without it Agent 3 answers statelessly. |
| `SUPPORT_CASES_ENABLED` | true | Open support cases on Panic Mode or handoff. |
| `SUPPORT_SEED_DEMO_TEAMS` | true | Create the `[DEMO]` teams and agents on first use. |

---

## 10. One small flowchart per file

### `app/routes/message.py`
```mermaid
flowchart LR
    A["POST /api/v1/message"] --> B{"TRIAGE_ENABLED?"}
    B -->|no| C["Day-1 reply"]
    B -->|yes| D{"AGENT3_ENABLED?"}
    D -->|yes| E["Agent3Service.handle -> {reply}"]
    D -->|no| F["Agent 1 + triage_reply_adapter -> {reply}"]
    E -.->|crash| G["SAFE_ERROR_REPLY"]
    H["POST /api/v1/agent3 (debug)"] --> I["Agent3Service.handle -> full Agent3Result JSON"]
```

### `app/services/agent3_service.py`
```mermaid
flowchart LR
    A["Agent3Input"] --> B["conversation_identity (hash)"] --> C["store.open (lock)"] --> D["duplicate?"]
    D -->|no| E["_process: Agent 1 -> select_action -> Agent 2 -> select_action -> reply"]
    E --> F["_sync_support_case"] --> G["handle.save"] --> H["Agent3Result"]
    D -->|yes| H
```

### `app/agents/action_selector.py`
```mermaid
flowchart LR
    A["triage + state + message (+ investigation)"] --> B["wants_human?"] --> C["workflow running?"] --> D["fresh harm signal?"] --> E["caution?"] --> F["ActionDecision(action, reasons, safety_level, workflow_command)"]
```

### `app/agents/response_agent.py`
```mermaid
flowchart LR
    A["message + triage + Agent 2 summary + redacted history"] --> B["response_prompt"] --> C["Gemini {reply}"]
    C --> D{"check_reply OK?<br/>language, length, no secrets asked,<br/>no unlisted link/phone, no 'it's safe'"}
    D -->|yes| E["verdict line + caution note + Gemini text"]
    D -->|"no / Gemini error"| F["verdict line + fallback_body"]
```

### `app/prompts/response_prompt.py`
```mermaid
flowchart LR
    A["facts from Agents 1 and 2 + chat"] --> B["escape untrusted text inside tags"] --> C["SYSTEM_INSTRUCTION + contents"] --> D["to Gemini"]
```

### `app/agents/incident_collector.py`
```mermaid
flowchart LR
    A["start"] --> B["emergency steps + prefill"] --> C["ask next missing field"] --> D["parse_answer"]
    D -->|ok| C
    D -->|"all done"| E["build_complaint -> review"] --> F{"CONFIRM / CHANGE / CANCEL"}
    F -->|CHANGE| C
```

### `app/services/complaint_generator.py`
```mermaid
flowchart LR
    A["collected answers + earlier Agent 2 evidence"] --> B["build_complaint"] --> C["ComplaintDraft (confirmed vs missing)"] --> D["render_complaint -> WhatsApp text"]
```

### `app/services/agent3_messages.py`
```mermaid
flowchart LR
    A["(situation, language)"] --> B["lang_key: en / hinglish / hi"] --> C["emergency_steps / QUESTIONS / text(key)"] --> D["fixed reply text"]
```

### `app/services/conversation_store.py`
```mermaid
flowchart LR
    A["user id"] --> B["HMAC-SHA256 + salt"] --> C["INSERT ... ON CONFLICT DO NOTHING"] --> D["SELECT ... FOR UPDATE"] --> E["state() / history()"] --> F["save(): 2 messages + state, redacted"] --> G["commit"]
```

### `app/schemas/agent3.py`
```mermaid
flowchart LR
    A["Agent3Input"] --> B["ActionDecision"] --> C["ConversationState (collected FieldValues, pending question)"] --> D["ComplaintDraft"] --> E["Agent3Result"]
```

### `app/utils/secret_redaction.py`
```mermaid
flowchart LR
    A["text"] --> B["codes next to OTP/PIN/CVV/password -> [otp-or-pin]"] --> C["card numbers -> [card ending 1234]"] --> D["Aadhaar -> [aadhaar]"] --> E["safe text (UTR and amounts kept)"]
```

### `app/services/support_case_service.py`
```mermaid
flowchart LR
    A["Agent 3 turn"] --> B{"PANIC or HANDOFF,<br/>or open case exists?"}
    B -->|yes| C["create / update case"] --> D["compute_priority"] --> E["route_case"] --> F["audit event"]
    G["Support API action"] --> H["CaseActions: permission + transition checks"] --> F
```

### `app/services/case_routing_service.py`
```mermaid
flowchart LR
    A["industry, state, category"] --> B["teams of that industry"] --> C["state match or ALL"] --> D["category match"] --> E["best score, lowest code"]
    E -.->|none| F["GENERAL_SUPPORT"]
```

---

## 11. How to test Agent 3

### A. One command, automatic (recommended)

From the `red-flag-detector` folder:

```powershell
.\.venv\Scripts\python scripts\test_agent3.py
```

How the script runs:
- It creates a **throw-away SQLite database** in a temporary folder and deletes it at the end.
- It **never** touches your real database or your `.env` values. It reads `.env` only for `GEMINI_API_KEY`, and only with `--use-gemini`.
- It sends real messages through the real API in-process and prints `PASS` / `FAIL` per check.
- It exits with code 0 when everything passes.

Options:
- `--verbose`: also print every reply and the app logs.
- `--use-gemini`: Agents 1–3 really call Gemini. Replies vary, and it uses your API quota.
- `--intel-db path\to\copy.db`: copies an SQLite intelligence DB first, so Agent 2 can match official reports. The original is not changed.

What it checks (42 checks; **42/42 passed** when I ran it on 16 Dec 2026, Gemini off, both with an empty DB and with `--intel-db`):

| Group | Checks |
|---|---|
| Normal chat | "Hi" → NORMAL_RESPONSE, saved, no support case |
| No false Panic | "What if someone gets my OTP?" → no Panic Mode. A forwarded digital-arrest scam → NORMAL_RESPONSE, Agent 2 ran, verdict not SAFE, fallback text used while Gemini is down. |
| Panic Mode | OTP + Rs 20,000 loss → PANIC_MODE, collecting, one question, amount pre-filled, 1930 in reply, OTP not echoed. Case opened as **critical**, routed, case number in reply. |
| Retries | Same `message_id` sent twice → stored reply returned, message stored once |
| Restart | Services rebuilt mid-conversation → the user continues where they stopped |
| Handoff | "I want to talk to a human" → HUMAN_HANDOFF on the **same** case. "continue" resumes the questions. |
| Review | All questions → draft. "change amount" + "25000" → updated. "CONFIRM" → confirmed. "thank you" afterwards does not restart Panic. |
| Cancel | A second victim → PANIC, then "cancel" → cancelled |
| Public URL | `/message` without a user id returns only `{reply}` with 1930. A bad body → 422. |
| Privacy (DB) | Raw OTP stored nowhere, raw phone numbers not stored, one conversation per user, exactly 2 cases |

### B. By hand, with the running server

1. In `.env`, set:
   ```
   TRIAGE_ENABLED=true
   AGENT3_ENABLED=true
   AGENT3_DEBUG_ENDPOINT=true
   DATABASE_URL=...
   CONVERSATION_HASH_SALT=...
   ```
   Use a **development** database: these chats are saved.
2. Start the server: `uvicorn app.main:app --host 127.0.0.1 --port 8000`
3. Open **http://127.0.0.1:8000/docs**, choose `POST /api/v1/agent3`, then "Try it out".
4. Send these one after another with the **same** `user_id`, and watch `action`, `workflow_status`, `pending_question`, `collected`, `complaint` and `support_case` in the answer:

   ```json
   {"user_id": "test-1", "message": "Maine OTP de diya aur Rs 20,000 kat gaye SBI account se", "state": "Maharashtra"}
   {"user_id": "test-1", "message": "UPI se gaye"}
   {"user_id": "test-1", "message": "skip"}
   {"user_id": "test-1", "message": "I want to talk to a human"}
   {"user_id": "test-1", "message": "continue"}
   {"user_id": "test-1", "message": "CONFIRM"}
   ```
   Keep answering the questions before sending CONFIRM.

   Or in PowerShell:
   ```powershell
   $b = @{ user_id = "test-1"; message = "Maine OTP de diya aur Rs 20,000 kat gaye" } | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/agent3 -ContentType "application/json" -Body $b
   ```
5. Things to try:
   - A scam SMS on its own (expect NORMAL_RESPONSE with a verdict).
   - "what if I share my OTP?" (expect no Panic Mode).
   - Hindi: "मेरे खाते से पैसे कट गए" (expect Panic Mode in Hindi).
   - "cancel" in the middle of the questions.
6. To see the cases, set `SUPPORT_API_ENABLED=true` and `SUPPORT_API_KEY=...`, then start the dashboard (README → "Human Support Dashboard"). The case shows the conversation, Agent 1/2 results, Panic Mode fields and the draft.

### C. Through WhatsApp (Kipps)

`POST /api/v1/message` is the URL Kipps calls, and it returns only `{reply}`. Have Kipps send `user_id` (the WhatsApp number) and `message_id`: with them Agent 3 has memory, and Kipps retries are safe. Without them every message is answered on its own.

Keep `AGENT3_DEBUG_ENDPOINT=false` while a public tunnel is open. The Kipps webhook itself has not been tested end to end.

---

## 12. Safety and privacy summary

- **Decisions:** safety decisions (Panic, handoff, verdict line) are plain Python rules. Gemini only writes the wording of normal replies, and its text is rejected if it:
  - invents a link, phone number or UPI ID
  - asks for a secret
  - calls the message safe
  - is in the wrong language or too long
- **Secrets:** OTPs, PINs, passwords, CVVs, full card numbers and Aadhaar numbers are redacted before storage, before Gemini and in support notes.
- **User ids:** stored only as salted HMAC hashes, never as the raw number.
- **Concurrency and retries:** one locked transaction per message, so two messages from the same user never mix. Kipps retries with the same `message_id` are not processed twice.
- **Always a reply:** every failure path still answers, and emergency texts always contain the 1930 helpline.

## 13. Known limitations

- The `/api/v1/agent3` debug endpoint and the support API use demo-level access (no login system).
- Support agents cannot reply to the user inside WhatsApp yet.
- The redactor is cautious and sometimes over-redacts: "password reset" becomes "password [password]".
- Emergency detection covers English, Hinglish and Hindi well. Marathi, Bengali and Tamil have only small rule packs, and other languages get English fixed texts.
- Row locking is real on PostgreSQL. SQLite, which the tests use, locks the whole database instead.
- Not verified: live PostgreSQL / pgvector runs, the Kipps webhook end to end, and Docker containers (the Docker engine failed on this machine).

## 14. File headers: what was checked and changed

Every Agent 3 file was checked for the standard header comment ("IN SIMPLE WORDS / FLOW / WHAT'S INSIDE").
- **Already had it:** all core files (1–11 in section 3) and the shared helpers.
- **Updated in this pass:**

| File | Change |
|---|---|
| `app/services/triage_reply_adapter.py` | Header was out of date (said "Agents 2 and 3 do not exist yet"). It now explains its current role: crash reply, fallback texts, and use when `AGENT3_ENABLED=false`. |
| `app/routes/support.py` | Converted to the standard format: a plain explanation, a request flow, then the endpoint list. |
| `app/demo/seed_support.py` | Converted to the standard format. |
| `app/demo/__init__.py` | Converted to the standard format. |
| `scripts/test_agent3.py` | New file, with the standard header. |

Only comments changed in the existing files; the code is untouched. Everything still compiles, and the Agent 3 test passes.
