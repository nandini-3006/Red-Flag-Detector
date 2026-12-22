# Checkpoint 01: Agent 3 core, conversation management and Panic Mode

Status: **Milestone 1 complete and verified.** Verification used FastAPI TestClient against scratch SQLite copies of the intelligence database, with both live and simulated-failing Gemini. Not verified: a live PostgreSQL run and a real Kipps webhook (see Known limitations). Milestone 2 was not started.

## 1. What was built

Agent 3 sits behind the existing `POST /api/v1/message` endpoint:

```
Kipps → POST /api/v1/message {message, user_id?, conversation_id?, message_id?, context?}
  → Agent3Service.handle
      1. conversation_identity()   salted HMAC of user_id (or conversation_id)
      2. ConversationStore.open()  INSERT … ON CONFLICT DO NOTHING, then SELECT … FOR UPDATE (lock held for the turn)
         ├─ duplicate message_id → return stored reply (no reprocessing)
         └─ load ConversationState + last N stored turns
      3. Agent 1  TriageAgent.run (stored history used as context)
      4. Action Selector (pure Python) → NORMAL_RESPONSE | PANIC_MODE | HUMAN_HANDOFF
      5. Agent 2  InvestigationService.investigate, only for NORMAL_RESPONSE + triage.requires_investigation
         → Action Selector again, with the Agent 2 summary
      6. Act:
         PANIC_MODE      IncidentCollector (fixed emergency steps, one question per turn, complaint draft, review)
         HUMAN_HANDOFF   fixed text + handoff_requested_at saved; workflow kept and resumable
         NORMAL_RESPONSE ResponseAgent (Gemini reply checked by Python, else deterministic fallback)
      7. Save the user message (secrets redacted) + reply + state; commit
  → {"reply": "..."}   (response shape unchanged)
```

## 2. Files

### Created
| File | Responsibility |
|---|---|
| `app/schemas/agent3.py` | Contracts: `Action`, `WorkflowStatus`, `IncidentField`, `FieldValue`, `ActionDecision`, `ConversationState`, `ComplaintDraft`, `ResponseDraft`, `Agent3Input`, `Agent3Result` |
| `app/agents/action_selector.py` | `select_action()`: deterministic action choice; `wants_human()`; `PANIC_SIGNALS` |
| `app/agents/incident_collector.py` | Panic Mode workflow: `prefill()`, `parse_answer()`, `missing_fields()`, control words (skip/cancel/confirm/continue/change), `IncidentCollector.start/advance/resume_prompt` |
| `app/agents/response_agent.py` | `ResponseAgent.respond()`: Gemini reply + `check_reply()` guards + `fallback_body()` + deterministic `verdict_header()` |
| `app/prompts/response_prompt.py` | Gemini system instruction and `build_response_contents()` for normal replies |
| `app/services/agent3_service.py` | Orchestrator `Agent3Service.handle()`, `summarize_investigation()`, `get_agent3_service()` |
| `app/services/conversation_store.py` | Persistence: `conversation_identity()`, `ConversationStore.open()`, `ConversationHandle.state/history/duplicate_reply/save` |
| `app/services/complaint_generator.py` | `build_complaint()` (confirmed vs missing fields, evidence only from stored Agent 2 results) and `render_complaint()` |
| `app/services/agent3_messages.py` | All fixed texts that must work without Gemini (emergency steps, questions, handoff, review, verdict headers), in English, Hinglish and Hindi |
| `app/utils/secret_redaction.py` | `redact_secrets()`: removes OTP/PIN/CVV/passwords, full card numbers (keeps last 4) and Aadhaar, but keeps UTRs and amounts |
| `implementation-prompts/checkpoint-01.md` | This file |

### Modified
| File | Change |
|---|---|
| `app/db/models.py` | New `Conversation` and `ConversationMessage` models; header updated |
| `app/config.py` | Settings `agent3_enabled` (default true), `agent3_debug_endpoint`, `agent3_use_gemini`, `agent3_run_investigation`, `agent3_history_turns`, `agent3_response_max_tokens`, `conversation_hash_salt` |
| `app/routes/message.py` | `/message` runs Agent 3 when `AGENT3_ENABLED`; optional request fields `user_id`, `conversation_id`, `message_id`, `channel`; new debug endpoint `POST /api/v1/agent3` |
| `.env.example` | Agent 3 settings |
| `docker-compose.yml` | `AGENT3_DEBUG_ENDPOINT` default `true` for the local-only API container; header comment |
| `README.md` | Kipps request fields, Agent 3 behaviour and endpoints |

Unchanged: Agent 1, Agent 2, the Scam Intelligence pipeline and worker, `/investigate`, `/intel/*` and `/observations`.

## 3. Database models and migrations

New tables only; no existing table or column is altered.

**`conversations`** (one row per hashed user, or per conversation id when no user id is sent)
- `conversation_key`: unique; HMAC-SHA256 of the channel plus user id or conversation id.
- `user_ref`: HMAC of the user id.
- `channel`, `language`, `current_action`.
- `workflow` (`incident_collection` or null) and `workflow_status` (`idle`, `collecting`, `awaiting_review`, `confirmed`, `cancelled`).
- `collected`: JSON `{field: {value, status, source}}`; `missing`; `pending_question`; `question_attempts`.
- `last_triage`, `last_investigation`, `complaint_draft`: JSON.
- `closed_workflows`: JSON, the last 5 archived incidents.
- `handoff_requested_at`, `message_count`, `created_at`, `updated_at`.

**`conversation_messages`**
- `conversation_id`: foreign key, `ON DELETE CASCADE`.
- `role`; `text` (secrets redacted); `action`.
- `triage` and `investigation`: JSON, on user messages.
- `external_message_id`, unique per conversation; `in_reply_to`; `request_id`; `created_at`.
- Index on `(conversation_id, id)`.

**Migration:** `Base.metadata.create_all` (checkfirst) creates both tables in two ways:
- through the existing `python -m app.intelligence.worker init-db`, run by the Docker `init` service;
- lazily on the first Agent 3 message, via `ConversationStore.ensure_tables()`, which creates only these two tables.

Nothing is dropped or rewritten. The existing additive `Database.migrate()` will handle any future nullable columns.

**Privacy:**
- No phone numbers or raw user ids are stored.
- OTPs, PINs, passwords, full card numbers and Aadhaar numbers are redacted before storage and before text is sent to Gemini.
- Panic Mode never asks for secrets. If a user sends one anyway, the reply warns them and the code is not stored.

## 4. API changes

| Endpoint | Change |
|---|---|
| `POST /api/v1/message` | Same response `{reply}`. New optional body fields: `user_id`, `conversation_id`, `message_id`, `channel` (default `whatsapp`). With `TRIAGE_ENABLED=true` and `AGENT3_ENABLED=true` it runs the full pipeline. `TRIAGE_ENABLED=false` keeps the Day-1 behaviour; `AGENT3_ENABLED=false` keeps the Agent 1-only adapter. On any crash it returns `SAFE_ERROR_REPLY`. |
| `POST /api/v1/agent3` (new, debug) | Same body; returns `Agent3Result`: reply, action, decision reasons, triage, Agent 2 summary, workflow status, pending question, collected fields, complaint draft, `response_source`, `persisted`. Returns 404 unless `AGENT3_DEBUG_ENDPOINT=true`. It processes and saves state exactly like `/message`. |
| `/api/v1/triage`, `/investigate`, `/intel/status`, `/intel/explain`, `/observations`, `/health` | Unchanged; re-verified (200). |

**Action Selector rules**, in priority order:
1. An explicit human request (English, Hinglish or Hindi) → `HUMAN_HANDOFF`. A running workflow is kept, and the user can reply `continue`.
2. An active workflow (`collecting` or `awaiting_review`) → continue it. `cancel` stops it.
3. Agent 1 reports the user's own money loss or credential exposure → `PANIC_MODE`. The signals are `financial_loss`, `unauthorized_transaction`, `otp_disclosed`, `upi_pin_disclosed`, `card_compromised`, `banking_credentials_disclosed`, `credentials_disclosed`, `remote_access_installed` and `account_compromised`. Exceptions:
   - hypothetical messages do not trigger it;
   - signals carried over from an incident that was already confirmed or cancelled do not restart it, unless this message reports a new one.
4. Otherwise → `NORMAL_RESPONSE`. A fixed caution note is added when Agent 1's urgency is high or critical, or when caution signals are present (link clicked, details shared, coerced payment).

Agent 2's verdict never starts Panic Mode. Gemini never chooses the action.

## 5. Verification performed and actual results

The scripts live in the session scratchpad, not in the repo (no test framework was added):
- `verify_agent3.py`: 27 Agent 3 turns plus existing endpoints and database checks.
- `concurrency.py`
- `lang_check.py`

Runs:
- **Run 1, live Gemini, scratch DB `agent3_verify.db`:** all requests returned 200. Gemini itself returned 503 (high demand) and later 429 (quota) during the run, which exercised the real failure fallback.
- **Run 2, simulated Gemini outage, `agent3_nogemini.db`:** every `generate_structured` call raises `GeminiUnavailableError`. All 200, no tracebacks.
- **Final regression run, same outage simulation, `agent3_final.db`:** all 200, no tracebacks. Actions: 17 PANIC_MODE, 9 NORMAL_RESPONSE, 1 HUMAN_HANDOFF.

| Scenario | Result |
|---|---|
| Normal conversation ("Hi", "How do UPI frauds work?") | NORMAL_RESPONSE. Gemini reply with live Gemini; route fallback text during the outage |
| Scam verification (electricity-bill SMS) | Agent 2 SUSPICIOUS (risk 40 live / 31 rules-only), evidence: I4C "Fake SMSs related to unpaid Electricity Bill". Deterministic verdict line plus explanation. After the language fix, the live-Gemini reply is in English and passed the checks |
| Forwarded digital-arrest scam (KNOWN_SCAM, risk 100) | **No panic**: NORMAL_RESPONSE with caution note, verdict line, matched PIB/I4C reports |
| Hypothetical "What happens if someone gets my OTP?" | NORMAL_RESPONSE, no panic |
| Panic activation ("Maine OTP … de diya … Rs 20,000 kat gaye … SBI") | PANIC_MODE. Fixed Hinglish emergency steps (1930, bank block, cybercrime.gov.in). Pre-filled: amount ₹20,000, SBI, credentials "Yes (OTP)" from Agent 1, description. First question: payment method |
| Multi-message collection | One question per turn: method → UTR (skip) → date/time → identifiers → steps → draft |
| Duplicate `message_id` retry | Stored reply returned; message stored once |
| Resumption after a "restart" (service caches cleared, new client) | Continued at the pending question from the database |
| Human handoff mid-workflow | HUMAN_HANDOFF text (honest: no live human support yet) + `handoff_requested_at` set; `continue` re-asked the pending question |
| Complaint generation, review, `change amount`, `CONFIRM` | Draft with confirmed and missing fields; amount changed ₹20,000 → ₹25,000; status `confirmed`; "show my complaint draft" re-displays it; later messages do not restart panic |
| Verify-then-loss (Agent 2 earlier, loss reported next) | Panic pre-fill: ₹50,000, IMPS, HDFC, "yesterday at 4 pm"; the draft's Evidence lists the earlier KNOWN_SCAM check and 3 matched PIB reports with URLs |
| Cancel | Workflow archived, status `cancelled` |
| Stateless panic via `/message` (no user_id) | Emergency steps + checklist of details to keep ready |
| Gemini failure fallback | Covered by the real 503/429 errors in run 1 and the full simulated outage in runs 2 and 3: Agent 1 rules, Agent 2 rules, ResponseAgent fallback, panic unaffected |
| Existing endpoints | `/health`, `/api/v1/triage`, `/api/v1/investigate` (verdict SUSPICIOUS), `/api/v1/intel/status`: all 200 |
| Database checks | Conversation rows = distinct keys (5/5). Raw OTP `482913` found in 0 messages and 0 state rows. No raw phone numbers in keys |
| Concurrency (8 threads, same user, first message, SQLite) | 1 conversation row, 16 messages, 0 errors |
| PostgreSQL SQL | Compiled with the PostgreSQL dialect: `ON CONFLICT (conversation_key) DO NOTHING`, `SELECT … FOR UPDATE`, table and index DDL |
| Reply guards (`check_reply`) | Rejects wrong language, "this message is genuine" / "safe hai", unlisted phone numbers or links, and requests for an OTP |
| `compileall`, app import, `docker-compose.yml` YAML parse | Pass |

## 6. Known limitations

- **PostgreSQL not run.**
  - The Agent 3 path was not executed against a real PostgreSQL database. The live database's password was not available, and test data must not go into production.
  - The Docker engine failed to start, so no throwaway PostgreSQL was available either.
  - Only the compiled SQL was checked. Run the verification in §7 once against a non-production PostgreSQL.
- **Kipps fields.** Kipps currently sends only `{message}`. Until the webhook body maps `user_id` (the WhatsApp number) and ideally `message_id`, Agent 3 is stateless: emergency steps are still given, but there is no incident collection or memory. The actual Kipps variable names were not checked.
- **Latency.** One `/message` turn can make up to 3 Gemini calls: Agent 1, Agent 2 and the response. With retries this can reach about 10–20 s, and the Kipps webhook timeout is unknown.
  - Panic Mode turns skip Agent 2 and the response Gemini call.
  - `AGENT3_USE_GEMINI=false` and `AGENT3_RUN_INVESTIGATION=false` reduce latency.
- **Gemini quota.** The test key hit 503 and 429 during verification. The fallbacks worked, but replies are then less conversational.
- **Fixed-text languages.** The fixed texts (emergency steps, questions, draft) cover English, Hinglish and Hindi only; other languages get English fixed texts. Gemini replies follow the detected language. Language mismatch is checked only for English, Hindi and Hinglish.
- **Answer parsing is rule-based.**
  - A second unreadable answer is stored verbatim rather than re-asked forever.
  - Date and time are stored as the user's own words, plus the time the report was received; nothing is converted to an absolute date.
  - While a workflow is active, every message is treated as an answer. A new scam message pasted mid-workflow is recorded as the answer, not investigated.
- **Description pre-fill.** The first message (when 60+ characters) is used as the incident description, in the user's own words, with secrets redacted.
- **Human handoff only records the request.** There is no dashboard or agent notification; that is Milestone 2+.
- **Complaints are drafts only.** Nothing is submitted to 1930 or cybercrime.gov.in.
- **Prompt tweak not re-tested.** The final prompt change ("do not repeat the verdict") was made after the last live-Gemini run, because the Gemini quota was exhausted; it was not re-tested live.
- **Default behaviour changed.** `AGENT3_ENABLED` defaults to true, so any deployment with `TRIAGE_ENABLED=true` gets Agent 3 on `/message` after a restart.
- **Production salt.** Set `CONVERSATION_HASH_SALT` in production. Without it, a built-in salt is used and a warning is logged.
- **`docs/` not updated.** `docs/file-guide.md` and the architecture docs do not yet describe Agent 3; every new file has its own technical header.

## 7. Instructions for continuing with Milestone 2

1. **Read first:** this file; then `app/services/agent3_service.py` (pipeline), `app/agents/action_selector.py` (rules) and `app/services/conversation_store.py` (state).
2. **Do not redo Milestone 1.** Extend rather than duplicate:
   - Agent 3's entry point is `Agent3Service.handle(Agent3Input) -> Agent3Result`.
   - New actions go in `Action` (`app/schemas/agent3.py`) and `select_action()`.
   - New fixed texts go in `app/services/agent3_messages.py`.
3. **Human-support hooks already in place:**
   - `conversations.handoff_requested_at`
   - `conversations.current_action = 'HUMAN_HANDOFF'`
   - `last_triage`, `last_investigation`, `collected`, `complaint_draft`
   - the full redacted history in `conversation_messages`

   A dashboard should read from these. It must not expose `conversation_key` or `user_ref` as personal data: they are hashes, and the raw number is not stored. If agents must contact users, decide with the owner how Kipps routes replies; do not store phone numbers without that decision.
4. **Before changing behaviour, re-run the verification.** Copy the intelligence DB to a scratch location, set `DATABASE_URL=sqlite:///<copy>`, `TRIAGE_ENABLED=true` and `AGENT3_DEBUG_ENDPOINT=true`, then post the scenarios from §5 to `POST /api/v1/agent3`, with and without Gemini (patch `GeminiService.generate_structured` to raise `GeminiUnavailableError`). Never use the production database for test conversations.
5. **Outstanding Milestone 1 items to close early in Milestone 2:**
   - (a) Run §4's scenarios once on a non-production PostgreSQL + pgvector instance (for example `docker compose -p rfd-test up db` with a separate volume).
   - (b) Map Kipps variables to `user_id` and `message_id`, and confirm the Kipps webhook timeout.
   - (c) Set `CONVERSATION_HASH_SALT`.
   - (d) Add Agent 3 to `docs/file-guide.md`.
6. **Scope.** The Milestone 2 specification was not part of this task. Implement only what its prompt asks, and keep the rules above: deterministic safety, no Gemini-dependent emergency advice, no fabricated evidence.
