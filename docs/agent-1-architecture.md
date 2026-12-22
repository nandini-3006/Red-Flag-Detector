# Agent 1 (Triage): how it works

Agent 1 reads a user's WhatsApp message and decides **what kind of message it is**, **how urgent it is**, and **where it should go next**. It does not decide whether something is a scam. That is planned for Agent 2 and Agent 3, which aren't built yet.

The main idea: **Python makes the safety decisions, and Gemini helps with understanding language.** If Gemini is slow, down or not configured, Agent 1 still works using Python rules alone.

---

## 1. Request flow, step by step

1. **Kipps → FastAPI.** Kipps sends `POST /api/v1/message` with `{"message": "..."}`. An optional `context` list of earlier turns is also accepted, but Kipps doesn't send it today.
2. **Feature flag.** `routes/message.py` checks `TRIAGE_ENABLED`.
   - `false` (the default): the old Day 1 reply from `message_service.py` is returned (`"hello"` or `"I received your message."`). Agent 1 doesn't run.
   - `true`: the route builds a `TriageInput` and calls `TriageAgent.run()`.
3. **Agent 1** (`agents/triage_agent.py`) runs these steps in order:
   1. **Clean the text** (`normalize`): Python.
   2. **Read earlier turns, if any** (`analyze_context`): Python.
   3. **Find emergencies with rules** (`detect_emergencies`): Python.
   4. **Guess the language from the script** (`detect_language`) and **guess the intent without AI** (`deterministic_intent`): Python.
   5. **Ask Gemini** (`GeminiService.generate_structured`) for intent, language and signals as structured JSON. This step is skipped if the message is empty or Gemini isn't configured. Any Gemini error is caught and recorded as `fallback_reason`.
   6. **Make the final decision** (`decide`): Python combines the rules and Gemini's answer and picks the urgency and route.
   7. Return a validated `TriageResult`.
4. **Reply.** The route passes the `TriageResult` to `build_reply()` in `triage_reply_adapter.py`, which picks a fixed reply text. FastAPI returns `{"reply": "..."}`, and Kipps shows it as `backend_reply`.
5. **If anything crashes**, the route still returns `{"reply": SAFE_ERROR_REPLY}`, a short message that includes the 1930 helpline.

There is also `POST /api/v1/triage`, which returns the full `TriageResult` as JSON for testing. It returns 404 unless `TRIAGE_DEBUG_ENDPOINT=true`.

```mermaid
flowchart TD
    K[Kipps WhatsApp flow] -->|POST /api/v1/message| R[routes/message.py]
    R -->|TRIAGE_ENABLED=false| D1[message_service.py<br/>Day 1 reply]
    R -->|TRIAGE_ENABLED=true| A[agents/triage_agent.py<br/>TriageAgent.run]
    A --> N[utils/input_normalizer.py<br/>clean text, language]
    A --> C[agents/context_manager.py<br/>earlier turns]
    A --> E[utils/emergency_detection.py<br/>Python rules]
    A --> G[services/gemini_service.py<br/>+ prompts/triage_prompt.py]
    G -.->|JSON or error| A
    N --> X
    C --> X
    E --> X
    G --> X[agents/triage_rules.py<br/>decide: urgency + route]
    X --> T[TriageResult<br/>schemas/triage.py]
    T --> B[services/triage_reply_adapter.py<br/>build_reply]
    B -->|reply| K
    D1 -->|reply| K
```

---

## 2. Gemini's work and Python's work

| Gemini (AI) | Python (rules) |
|---|---|
| Suggests the **intent** (verify, recover, learn, grounded, chitchat, unclear) | Finds **emergencies** with regex rules in English, Hinglish and Hindi, plus small Marathi, Bengali and Tamil sets |
| Suggests the **language** | Detects the language from the writing system (Devanagari, Tamil, …) and checks Gemini's answer |
| Spots **indirect** reports ("my balance became zero") | Ignores negations ("I did **not** share my OTP"), hypotheticals ("what if…") and pasted scam text ("**your** account…") |
| Says if a message is hypothetical or ambiguous, and gives a confidence score | Decides the **final urgency**, **route** and the three `requires_*` flags |
| Writes a short `reason` | Masks numbers in the reason, and replaces it with its own wording when Python overrides Gemini |

Rules Python always applies (from `triage_rules.decide`):
- Gemini can **add** emergency signals only when it is confident and the message is not hypothetical. It can never **remove** one the rules found.
- If Gemini reports something the rules saw as negated or hypothetical, the result becomes `high` urgency with `requires_clarification`, instead of `critical` or nothing.
- A low Gemini confidence never weakens a rule-detected emergency.
- A message containing a link, phone number, scam wording or a prompt-injection attempt is never treated as `chitchat` or `unclear`; it becomes `verify`.
- `high` or `critical` urgency always means intent `recover` and route `agent_3_urgent`.
- Routing comes from a fixed table, not from Gemini.

---

## 3. File-by-file

### `app/main.py`
- **Purpose:** starts the FastAPI app.
- **What it does:** sets up logging, returns a clear 422 error for bad request bodies, provides `GET /health`, and includes the router from `routes/message.py`.

### `app/routes/message.py`
- **Purpose:** the HTTP endpoints Kipps calls.
- **What it does:**
  - `MessageRequest` (`message` of 1–5000 characters, optional `context`) and `MessageResponse` (`reply` only).
  - `handle_message` checks the flag, runs Agent 1, and returns `{"reply": ...}`.
  - `triage_debug` is the test-only `/api/v1/triage` endpoint.
  - `_request_id` reads a valid `X-Request-ID` header or generates an ID.
  - The agent is created once (`_build_agent`, cached) and injected with `Depends`.
- **Connects to:** `config.py`, `triage_agent.py`, `message_service.py`, `triage_reply_adapter.py` and `schemas/triage.py`.

### `app/config.py`
- **Purpose:** all settings, read from `.env` or environment variables.
- **What it does:**
  - Feature flags: `triage_enabled`, `triage_debug_endpoint`.
  - Gemini settings: the key is stored as a `SecretStr`, and the model has **no default**.
  - Timeout of at least 10 seconds (the Gemini API rejects shorter deadlines), retries and a total time budget.
  - Triage limits: confidence threshold, maximum text length and number of context turns.
  - `gemini_configured` is true only when both the key and the model are set.
- **Connects to:** used by the route, the agent and the Gemini service.

### `app/schemas/triage.py`
- **Purpose:** the shared data shapes (Pydantic models and enums).
- **What it does:**
  - Enums: `Intent`, `Urgency`, `Route`, `Language` and `Signal`.
  - Signal groups: `CRITICAL_SIGNALS` and `HIGH_SIGNALS`.
  - Models:
    - `ConversationTurn`: one earlier message.
    - `TriageInput`: Agent 1's input.
    - `GeminiTriageOutput`: the JSON shape Gemini must return.
    - `TriageResult`: Agent 1's validated output, with confidence between 0 and 1.
- **Connects to:** nearly every other file.

### `app/agents/triage_agent.py`
- **Purpose:** Agent 1 itself, the `TriageAgent` class.
- **What it does:**
  - `run(TriageInput) -> TriageResult` runs the steps in section 1.
  - Adds extra signals: continuing emergency, negated, hypothetical, correction, language switch, prompt-injection suspected, suspicious content.
  - Prefers the script-based language when Gemini says "English" for non-Latin text.
  - Logs only metadata (intent, urgency, route, timing), never the message.
  - It doesn't depend on FastAPI, so it could later become a LangGraph node.
- **Connects to:** `input_normalizer`, `context_manager`, `emergency_detection`, `gemini_service`, `triage_prompt` and `triage_rules`.

### `app/agents/triage_rules.py`
- **Purpose:** the final decision-making, in pure Python functions.
- **What it does:**
  - `deterministic_intent` guesses the intent without Gemini; it only returns `chitchat` for a bare greeting.
  - `decide` combines the rules and Gemini's answer (rules in section 2) and returns urgency, route, the `requires_investigation` / `requires_urgent_action` / `requires_clarification` flags, and confidence.
  - Helpers: `urgency_for`, `max_urgency`, `has_artifact`.
- **Connects to:** called by `triage_agent.py`; uses `schemas/triage.py` and `NormalizedInput`.

### `app/agents/context_manager.py`
- **Purpose:** understands earlier conversation turns, **but only the ones the caller sends**. It never invents history.
- **What it does:**
  - `analyze_context` detects corrections ("actually", "galti se"), follow-up questions ("is it safe?"), whether an earlier message had a link or phone number, and the earlier language.
  - It carries earlier emergencies forward, unless a later message negates them.
- **Connects to:** uses `input_normalizer` and `emergency_detection`; called by `triage_agent.py`.

### `app/utils/input_normalizer.py`
- **Purpose:** cleans the text and extracts simple features.
- **What it does:**
  - `normalize` applies Unicode normalisation, removes hidden characters and extra spaces, and keeps the original text.
  - It prepares a lowercase copy for the rules and a shortened copy for Gemini (head and tail kept).
  - It flags greetings, URLs, phone numbers, scam wording, "is this real?" questions, learn questions, official-info requests and prompt-injection phrases.
  - `detect_language` decides the language from Unicode script counts, plus word lists for Marathi and Hinglish.
  - `mask_sensitive` hides digit runs of 4 or more and email/UPI IDs.
- **Connects to:** used by the agent, the rules, the context manager and the Gemini service.

### `app/utils/emergency_detection.py`
- **Purpose:** Python emergency detection that works without Gemini.
- **What it does:**
  - Each `Rule` has a regex, a `Signal`, and options for needing fraud context, built-in negation, and downgrading to a suspicion.
  - Rules are grouped by language in `LANGUAGE_PACKS`.
  - `detect_emergencies` splits the text into clauses, then for each match:
    - skips "your …" scam text
    - checks for negation and hypothetical words nearby
    - treats "already" as real
  - It returns signals, negated signals and hypothetical signals in an `EmergencyAssessment`, whose `urgency` is `critical`, `high` or `normal`.
- **Connects to:** used by `triage_agent.py` and `context_manager.py`.

### `app/prompts/triage_prompt.py`
- **Purpose:** the instructions sent to Gemini.
- **What it does:**
  - `SYSTEM_INSTRUCTION` tells Gemini to only classify, to treat the user's text as untrusted data, and gives the definitions and examples.
  - `build_triage_contents` wraps the message and history in `<user_message>` / `<conversation_history>` tags, and escapes closing tags so users can't break out of them.
- **Connects to:** used by `triage_agent.py` when calling Gemini.

### `app/services/gemini_service.py`
- **Purpose:** a reusable wrapper around the official `google-genai` SDK, which other agents can share later.
- **What it does:**
  - `generate_structured` sends the prompt with `response_mime_type="application/json"`, `response_schema=<Pydantic model>` and `temperature=0.0`, then validates the reply with Pydantic.
  - Errors become clear types: timeout, rate limit (including a daily quota), unavailable, invalid output, bad request, auth error and model not found.
  - Temporary errors are retried with growing waits; on a 429 it waits as long as Google asks.
  - It stops retrying when the total time budget would be exceeded.
  - Logs show the error type and Google's masked message, never the prompt or the key.
- **Connects to:** created by `triage_agent.py`; reads `config.py`.

### `app/services/triage_reply_adapter.py`
- **Purpose:** a **temporary** bridge until Agents 2 and 3 exist.
- **What it does:** `build_reply` turns a `TriageResult` into fixed text:
  - **critical:** 1930, your bank and cybercrime.gov.in steps, in English, Hindi or Hinglish
  - **high:** a short safety warning, in the same three languages
  - **other routes:** one English line each

  `SAFE_ERROR_REPLY` is used when something crashes.
- **Connects to:** called by `routes/message.py`.

### `app/services/message_service.py`
- **Purpose:** the original Day 1 logic, used when `TRIAGE_ENABLED=false`.
- **What it does:** `generate_reply` returns `"hello"` if the message contains "hi", otherwise `"I received your message."`.

### `__init__.py` files
These are empty. They only mark the folders as Python packages.

---

## 4. Not built yet

- **Agent 2** (investigation) and **Agent 3** (response and action) don't exist. The routes `agent_2_investigation` and `agent_3_urgent` are labels for where messages will go later.
- The replies users see come from the temporary adapter, not from a real investigation.
- Kipps doesn't send conversation history, so the context features only help when a caller supplies `context`.
