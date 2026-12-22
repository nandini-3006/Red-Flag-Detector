# Checkpoint 02: Human support cases, routing, support API, observations and trends

Status: **Milestone 2 backend complete and verified on scratch SQLite copies** of the intelligence database (FastAPI TestClient, with simulated-failing and with live Gemini). **Not verified:** a live PostgreSQL run (see §7). The dashboard was not started, as instructed.

## 1. What was built

- **Persistent support cases.** Agent 3 opens a case when a conversation enters **Panic Mode** or the user asks for a **human**.
  - Cases live in the existing database (`support_cases`).
  - A conversation has at most **one open case**, enforced by the unique key `open_key = conversation_id`. Later messages update that case; they never create a second one.
  - After a case is RESOLVED, a new escalation opens a new case that links back through `previous_case_id`.
- **What a case stores:**
  - conversation id, plus contact info: channel, hashed user ref and language; never a raw phone number
  - the original suspicious messages (redacted, max 10) and evidence references
  - the Agent 1 triage and Agent 2 summary (verdict, risk score, matched reports)
  - fraud category, industry, state and city
  - priority and escalation reason, team and assigned agent, routing decision
  - status (NEW / IN_PROGRESS / RESOLVED) and timestamps
  - Panic Mode data (signals, collected fields, workflow status) and the complaint draft
  - resolution note, internal notes and a full audit trail (`case_events`)
- **Automatic priority** (`compute_priority`). It only ever **raises** priority automatically, never lowers it.

  | Priority | When |
  |---|---|
  | critical | Panic Mode with money lost, or a remote-access app or account takeover |
  | high | Other Panic Mode; human handoff during a workflow; KNOWN_SCAM; high urgency; credential signals |
  | medium | Human handoff about a SUSPICIOUS message |
  | low | Plain request for a human |

  A manual change by an agent locks the priority, so automatic raises stop.
- **Deterministic routing** (`case_routing_service.route_case`):
  - Teams have industry, region (`ALL` or a state) and optional specialised categories.
  - Candidate teams must match the industry. The region must be `ALL` or the case's state, and the category must be in the team's list if it has one.
  - Score = 2 for a region-specific team + 1 for a category-specialised team. Ties go to the lowest team code.
  - No match goes to `GENERAL_SUPPORT` (rule `fallback`).
  - The decision (rule, reason, all candidates and scores) is stored on the case. Priority only orders the queue and never affects routing.
- **Demo teams.** 17 teams and 17 agents are seeded idempotently: only missing rows are inserted, and existing rows are never edited.
  - Every team name starts with `[DEMO]` and is described as "SIMULATED hackathon demo team. Not connected to any real bank, telecom operator or government agency."
  - Industries covered: banking/finance (incl. UPI and state teams for MH/KA/DL), telecom (incl. DL), utilities (incl. MH), jobs, government (incl. digital arrest and DL), e-commerce, investment/crypto, social media, and general.
- **Support API** at `/api/v1/support/*` (see §4). All ownership and transition rules live in `CaseActions` on the server.
- **Observations completed:**
  - The submit validates the consent version and the channel.
  - It stores industry, state/city (only when supplied) and impersonated organisations.
  - The receipt states `verification_status="user_reported"` and `verified=false`.
  - Support agents can list observations, which are always labelled unverified.
- **Trend report:**
  - Covers recurring categories and tactics, impersonated organisations, and repeated indicators (the same phone/link/UPI ID in at least 2 different reports).
  - Each is split by source reliability (official / news / user_reported).
  - Gives weekly counts and recent-vs-baseline frequency, with a label per pattern: `isolated`, `insufficient_data`, `emerging`, `rising`, `stable` or `declining`.
  - Data-sufficiency notes are included.
  - The report is persisted in `trend_snapshots` by the worker (`trends` command and every collection cycle), or by `GET /support/trends?refresh=true`.
- **Handoff reply.** It now gives the case reference, says honestly that the team may not reply in the chat, and still points to 1930 and cybercrime.gov.in. Panic Mode's first reply ends with the case reference.

## 2. Files

### Created
| File | Responsibility | Caller |
|---|---|---|
| `app/schemas/support.py` | Status/priority/industry enums, `ALLOWED_TRANSITIONS`, API request/response models | support service, routes |
| `app/services/industry_classifier.py` | Industry rules, Indian state/city normalisation, impersonated-organisation patterns | cases, routing, observations, trends |
| `app/services/case_routing_service.py` | Demo teams/agents seed, `route_case` | support service, Agent 3, routes |
| `app/services/support_case_service.py` | `sync_from_conversation`, priority, listing/overview, `CaseActions` (claim, assign, priority, status, notes, incident) | Agent 3 service, support routes |
| `app/routes/support.py` | Support HTTP API with demo-level access control | `app/main.py` |
| `implementation-prompts/checkpoint-02.md` | This file | |

### Modified
| File | Change |
|---|---|
| `app/db/models.py` | New `SupportTeam`, `SupportAgent`, `SupportCase`, `CaseNote`, `CaseEvent`, `TrendSnapshot`; `UserObservation` + `industry`, `region_state`, `region_city`, `impersonated_entities` (nullable) |
| `app/config.py` | `SUPPORT_CASES_ENABLED`, `SUPPORT_API_ENABLED`, `SUPPORT_API_KEY`, `SUPPORT_SEED_DEMO_TEAMS`, `DB_AUTO_MIGRATE`, `TREND_RECENT_DAYS`, `TREND_BASELINE_DAYS`, `TREND_MIN_ITEMS` |
| `app/main.py` | Includes the support router; the startup runs `Database.init_schema()` when `DB_AUTO_MIGRATE=true` |
| `app/services/agent3_service.py` | `_sync_support_case()` inside the conversation's locked transaction (SAVEPOINT; failures logged, reply unaffected); case ref in the reply |
| `app/services/agent3_messages.py` | `handoff_case`, `case_note` texts (en / hinglish / hi) |
| `app/services/conversation_store.py` | `ensure_tables()` also creates the support tables (checkfirst) |
| `app/schemas/agent3.py` | `Agent3Input.region_state/region_city`, `Agent3Result.support_case` |
| `app/routes/message.py` | Optional `state`, `city` in `MessageRequest` |
| `app/routes/investigation.py` | `ObservationRequest` + `channel`, `industry`, `state`, `city` |
| `app/schemas/intelligence.py` | `ObservationReceipt` + `verification_status`, `verified`, `industry`, `region_state`, `impersonated_entities`, `indicators_count` |
| `app/intelligence/observations.py` | Consent-version and channel validation; industry/region/entities stored; duplicates backfill industry/region on old rows |
| `app/intelligence/trend_detector.py` | `classify_pattern`, `build_report`, `save_snapshot`, `latest_snapshot` |
| `app/intelligence/worker.py` | `store_trend_report()` after `update_campaigns()` |
| `.env.example`, `docker-compose.yml`, `README.md`, `docs/file-guide.md` | New settings and endpoints documented. Compose keeps `SUPPORT_API_ENABLED=false` by default |

Every created or substantially modified source file begins with a technical header saying what it does, its main responsibility and its caller.

## 3. Models and migrations

- **New tables:** `support_teams`, `support_agents`, `support_cases`, `case_notes`, `case_events`, `trend_snapshots`.
  - `support_cases.conversation_id` is a foreign key with ON DELETE SET NULL.
  - `uq_support_case_open_conversation` is a unique constraint on `open_key`.
  - `ix_support_cases_queue` indexes status, priority_rank and created_at.
- **New nullable columns on `user_observations`:** `industry` (indexed), `region_state`, `region_city`, `impersonated_entities`.
- **How migrations run:** through the existing mechanism, `Database.init_schema()` = `create_all` + `migrate()` (adds missing nullable columns) + indexes. It never drops or rewrites data.
  - It runs at API startup (`DB_AUTO_MIGRATE=true`, the default) and via `python -m app.intelligence.worker init-db`.
  - Without the migration, the new `UserObservation` columns would break retrieval queries. That is why startup migration is on by default.
- **Fallback.** If startup migration is off, the support tables are still created lazily (checkfirst) by `ConversationStore.ensure_tables()` and on the first support-API request. The `user_observations` columns need `init_schema()`.
- **Important for the real database.** Restarting the API against the production PostgreSQL will create the six tables, add the four columns and insert the `[DEMO]` teams/agents. These are configuration rows, not intelligence data. Set `SUPPORT_SEED_DEMO_TEAMS=false` and/or `DB_AUTO_MIGRATE=false` to avoid this.

## 4. New / changed APIs

**Public:**
- `POST /api/v1/message` gains optional `state` and `city` (used only for routing). The response shape is still `{"reply": ...}`.
- `POST /api/v1/agent3` (debug) also returns `support_case: {id, case_ref, status, priority, team_code}`.
- `POST /api/v1/observations` takes optional `channel`, `industry`, `state` and `city`. The receipt includes the verification fields. An unknown `consent_version` returns 400.

**Support API** (`/api/v1/support`):
- **Access control:**
  - 404 unless `SUPPORT_API_ENABLED=true`
  - 503 if `SUPPORT_API_KEY` is unset
  - 401 for a wrong `X-Support-Key` (constant-time compare)
  - 403 for an unknown or inactive `X-Support-Agent` handle
- **Error codes:** 404 for an unknown case, 403 for a permission failure, 409 for an invalid transition or conflict, 422 for invalid input.

| Method + path | Rule enforced on the server |
|---|---|
| `GET /me`, `/overview`, `/teams`, `/agents` | any authenticated agent |
| `GET /cases?status&priority&industry&category&region&team&assigned(handle\|me\|unassigned)&page&page_size≤100` | queue order: priority, then age, then id |
| `GET /cases/{id}`, `/cases/{id}/conversation?page&page_size≤200` | redacted history only |
| `POST /cases/{id}/claim` | team member, or anyone for GENERAL_SUPPORT; not if assigned (409) or resolved (409); NEW→IN_PROGRESS |
| `POST /cases/{id}/assign {agent_handle?, team_code?, reason}` | supervisor only; an agent may release only their own case; the target agent must be in the case's team (409) |
| `POST /cases/{id}/priority {priority, reason}` | assigned agent or supervisor; locks the priority |
| `POST /cases/{id}/status {status, note}` | assigned agent or supervisor; NEW→IN_PROGRESS (needs an assignee), IN_PROGRESS→RESOLVED (note ≥5 chars) or →NEW (unassigns), RESOLVED→IN_PROGRESS (reopen; blocked if the conversation already has another open case) |
| `POST /cases/{id}/notes {body}` | team member, assignee or supervisor; secrets redacted; internal only |
| `PATCH /cases/{id}/incident {9 incident fields, scam_category, industry, region_state, region_city, reroute}` | assigned agent or supervisor; case not resolved; unknown state → 409; regenerates the complaint draft (`edited_by_support`); optional deterministic reroute |
| `GET /observations?category&industry&region` | always `verified=false` |
| `GET /trends[?refresh=true]` | latest stored snapshot, or recompute and store |

## 5. Case creation and routing flow

```
/api/v1/message -> Agent3Service.handle -> ConversationStore.open (row lock)
  -> Agent 1 -> Action Selector -> (Agent 2) -> reply / Panic Mode / handoff
  -> _sync_support_case (SAVEPOINT in the same transaction)
       ensure_demo_seed (once per process)
       sync_from_conversation:
         open case for conversation? (SELECT ... FOR UPDATE on open_key)
           yes -> update: new suspicious messages, triage/investigation, panic data, complaint, region,
                  priority raise (unless locked); reroute only if NEW + unassigned and inputs changed
           no  -> create only on PANIC_MODE / HUMAN_HANDOFF:
                  category (Agent 2, else taxonomy) -> industry (classifier) -> region (normalised)
                  -> priority -> route_case -> events "created", "routed"
  -> handle.save (commit)
```

Cases are only created for conversations with a `user_id` or `conversation_id`. A stateless request has no conversation to attach a case to.

## 6. Verification and results

All runs used scratch copies of `intel_v2.db` in the session scratchpad. Synthetic observations and trend data went only into those copies; nothing was written to the production database.

| Check | Result |
|---|---|
| `verify_m2.py`, Gemini simulated down | **98 / 98 PASS**, 0 tracebacks |
| `verify_m2.py`, live Gemini (2 Gemini timeout/unavailable calls fell back) | **98 / 98 PASS**, 0 tracebacks |
| Startup migration on an old-schema copy (no support tables, no new columns) | tables created and columns added |
| Case creation (panic → critical, DEMO_BANKING_MH with state=Maharashtra; handoff → low, GENERAL_SUPPORT; digital arrest + handoff → high, DEMO_GOV_DIGITAL_ARREST) | as expected |
| Dedup: 4 messages in one panic conversation | 1 case, 3 `updated_from_conversation` events |
| Concurrency: 6 parallel panic messages, same user | 6 × 200, **1 case** |
| Routing: same input twice gives identical team and candidates; MH banking → DEMO_BANKING_MH; Goa UPI → DEMO_BANKING_UPI_ALL; Kerala digital arrest → DEMO_GOV_DIGITAL_ARREST; Delhi gov → DEMO_GOV_DL; unknown/general → GENERAL_SUPPORT; tie → lowest code; every team is `[DEMO]` | PASS |
| Access control: no/wrong key 401, unknown agent 403, flag off 404, key unset 503 | PASS |
| Listing: pagination, priority order, every filter, alias `region=MH`, invalid enum 422, missing case 404 | PASS |
| Permissions: outsider claim 403; double claim 409; agent reassign 403; assign outside team 409; non-owner priority/status/note 403 | PASS |
| Status: resolve without note 409; NEW→RESOLVED 409; IN_PROGRESS without assignee 409; reopen blocked while another case is open 409; reopen OK; →NEW unassigns; agent release | PASS |
| Priority lock: manual "high", then a new money-loss message | stays high |
| Notes: OTP in note body | redacted |
| Incident edit: complaint regenerated; unknown state 409; region change + reroute → DEMO_BANKING_KA, unassigned, NEW | PASS |
| New escalation after resolve | new case with `previous_case_id` |
| No raw phone number or OTP in cases or the conversation API | PASS |
| Observations: stored unverified with industry/region/entities; duplicate counted, not duplicated; no consent 400; bad consent version 400; bad channel → `other`; no guessed region | PASS |
| Retrieval: the observation shows up as `user_report` evidence; verdict SUSPICIOUS (79), **not** KNOWN_SCAM from one observation | PASS |
| Trends with little data: 5 dated items; every pattern `isolated` / `insufficient_data`; `data_sufficient=false` with notes; 21 undated records excluded and reported | PASS |
| Trends with enough data (back-dated synthetic rows, scratch only) | `rising`, `emerging`, `declining` labelled correctly; user-only patterns flagged; repeated phone across 2 observations found; publisher links (cert-in.org.in) excluded |
| Milestone 1 regression (`verify_agent3.py --no-gemini`) | all 29 requests 200, 0 tracebacks; DB stats identical to checkpoint 01 (5 conversations, 54 messages, duplicate stored once, OTP stored 0 times, no raw phone) |
| `compileall`, PostgreSQL DDL compile of all new tables/indexes, `FOR UPDATE` compile | OK |

**Bugs found and fixed during verification:**
1. Demo-agent seeding crashed once agents already existed (`.scalars()` returns strings).
2. An unknown state was accepted when the case already had a known city.
3. "Jio SIM KYC" was classified as banking. Generic categories now let telecom/utility wording win.
4. Advisory publisher links were reported as "repeated scam indicators".
5. Without the startup migration, every Agent 3 turn logged a missing-table traceback. The reply stayed correct, but tables are now created lazily.

## 7. Known limitations

- **Access control is demo-level.**
  - There is one shared key, and the `X-Support-Agent` header is trusted.
  - Anyone holding the key can act as any agent, including `demo.supervisor`.
  - Never expose `/api/v1/support` through a tunnel or a browser bundle. Real per-agent login (OIDC/SSO) is needed before production.
- **PostgreSQL not run live.**
  - The local Postgres password is unknown (it was not guessed), and the Docker Desktop engine would not start.
  - Row locks (`FOR UPDATE`) are only real on PostgreSQL. SQLite serialises writes, and the unique `open_key` constraint guards duplicates on both.
- **No outbound messages.** Support agents cannot reply to the user in WhatsApp. The user is told this and given 1930.
- **Demo teams are simulated.** Routing to them does not notify anyone.
- **Region is unknown unless supplied.** Kipps must send `state`/`city` on `/message`; otherwise cases route by industry/category only. Nothing is guessed.
- **Industry rules are keyword-based.** Mixed messages can be misfiled. Agents can correct industry/category/region and reroute.
- **Category is often `unknown`** for Panic Mode cases when Agent 2 does not run (the user reports a loss rather than forwarding a scam). Those cases route by industry.
- **A cancelled Panic Mode workflow leaves its case open.** A human resolves it.
- **Trends depend on publication dates.** Undated records are excluded. With the current data volume, most patterns will honestly show `isolated` / `insufficient_data`.
  - `trend_snapshots` has no retention policy yet.
  - `overview` loads all cases into memory, which is fine at hackathon scale but should become SQL aggregation.
- **WhatsApp conversations are never turned into observations automatically.** Consent rule unchanged.

## 8. Instructions for Milestone 3

1. **Close the Milestone 2 gaps first.**
   - Run `verify_m2.py` scenarios against a **non-production** PostgreSQL + pgvector instance, e.g. `docker compose -p rfd-test up db` with its own volume. Confirm that concurrent messages create one case under real row locks.
   - Decide whether the production database may receive the migration and the `[DEMO]` seed (see §3).
2. **Dashboard (if that is Milestone 3).**
   - Consume only the `/api/v1/support` endpoints in §4; do not read the database directly.
   - Keep every permission and status decision on the backend. The UI may hide buttons, but must handle 403/409 from the API.
   - Do **not** ship `SUPPORT_API_KEY` to the browser. Call the API from a server-side proxy (backend-for-frontend) that holds the key, or replace the shared key with real per-agent authentication first.
   - Show `[DEMO]` team labels, `verified=false` on observations, and `data_sufficient` / `notes` on trends. Never display "isolated" or "insufficient_data" patterns as trends.
   - Suggested views: queue (filters + pagination), case detail (evidence, triage, Agent 2, panic data, complaint draft, conversation, notes, audit trail), team/agent workload (`/teams`), trends.
3. **If agents must reach users,** add an explicit outbound-message API that:
   - is audited as a case event
   - is redacted
   - is rate-limited
   - goes through the Kipps channel

   Do not let agents reply by editing conversation rows.
4. **Keep the Milestone 1 and 2 rules:**
   - deterministic safety advice
   - no fabricated evidence
   - one report is never a confirmed scam
   - no raw phone numbers or secrets stored
   - no test data in production intelligence
   - every new file starts with a technical header
5. Re-run `verify_agent3.py` and `verify_m2.py` after every backend change. Both live in the session scratchpad; copy them into a `tests/` folder if they should be kept.
