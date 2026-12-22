# Agent 2: Investigation & Risk

Agent 2 answers one question for a message that Agent 1 has triaged: **how risky is it, and what evidence says so?**
It has two parts, the **Investigator** and the **Risk Analyzer**. They're backed by a **Scam Intelligence Platform** that keeps collecting public scam reports in the background.

```mermaid
flowchart LR
    subgraph Background["Scam Intelligence Platform (runs on its own)"]
        S[RBI · CERT-In · I4C · PIB via I4C · news RSS] --> C[collectors]
        C --> P[pipeline: dedupe, relevance, Gemini extraction, embeddings]
        P --> DB[(PostgreSQL + pgvector)]
        U[consented user reports] --> O[observations] --> DB
        DB --> K[campaign tracker + trend detector] --> DB
    end
    M[message + Agent 1 TriageResult] --> I[Investigator]
    DB --> I
    I --> R[Risk Analyzer]
    R --> X[InvestigationResult → Agent 3 later]
```

## What Gemini does and what Python does

| Gemini (via the shared `GeminiService`) | Python |
|---|---|
| Reads collected reports and fills `IntelExtraction` (category, tactics, warning signs, advice, summary) | Fetching, deduplication, relevance filtering, storage, embeddings, search, campaigns |
| Reads the user's message and fills `MessageAnalysis` (category, tactics, impersonated entity, "looks routine?") | Extracts every URL, phone number, UPI ID and app, and checks domains (lookalikes, shorteners, punycode) |
| Nothing else | Checks that every indicator Gemini lists literally appears in the source text, and discards the rest |
| | Calculates the risk score, confidence and verdict, and writes the explanation, actions and escalation |

Gemini can never add evidence, sources or a verdict. Tactics found only by the model count at half weight, capped at 15 points.

## Request flow

1. `InvestigationService.investigate(InvestigationInput)` receives the message, the full `TriageResult`, the context, and optionally a language and signals (these default to Agent 1's values).
2. **The Investigator:**
   - picks what to investigate. A short follow-up such as "is this a scam?" refers back to the previous user message.
   - extracts indicators and rule-based tactics and categories.
   - optionally calls Gemini.
   - runs a hybrid search over official, news and user-reported intelligence.
   - finds related campaigns.
   - records each evidence item's reliability and freshness.
   - records limitations.
3. **The Risk Analyzer** turns that evidence into named risk factors, a score, a separate confidence, a verdict, warning signs, actions and an escalation.
4. The service returns a validated `InvestigationResult`.

## Risk scoring

| Group | Examples | Cap |
|---|---|---|
| content | OTP/PIN request 35, remote-access app 35, APK 25, legal threat 20, disconnection threat 15, urgency 10 | 70 |
| indicator | lookalike domain 25, punycode 20, raw IP 15, shortener 10, risky TLD 10 | 35 |
| intelligence | indicator found in an official report 35; strong match to an official advisory 20, moderate match 12 (both reduced as they age); at most one user observation counts | 40 |
| campaign | officially corroborated 15; active with 3 or more reporters 10; unverified 3 | 15 |
| user situation | Agent 1 critical signals (money lost, OTP shared) 10 | — |
| mitigating | reads as routine (model) −15; contains "do not share your OTP" −15; only official links −10 | — |

An unambiguous red flag sets a floor of 50. These are an OTP or PIN request, a remote-access app, an APK, a QR code to "receive" money, or a deceptive link.

Risk levels: low below 25, medium below 50, high below 75, otherwise critical.

### Advisory matching thresholds

A user message is short and an official advisory is long, so their similarities run lower than message-to-message similarities. Advisories therefore use their own thresholds:

- `RETRIEVAL_RECORD_MIN_SIMILARITY` (0.82) and `RETRIEVAL_RECORD_STRONG_SIMILARITY` (0.88);
- a hit below the strong value must also beat the median of the top 16 records by `RETRIEVAL_RECORD_MIN_MARGIN` (0.02), and it must be confirmed by a keyword or category/tactic match (see Retrieval signals). This filters out the uniform background similarity the model gives unrelated text (about 0.80–0.86).

Message-to-message matches use `RETRIEVAL_MIN_SIMILARITY` (0.85) and `RETRIEVAL_STRONG_SIMILARITY` (0.90). With a small database, the margin rule is noisy.

Messages that impersonate a boss or company executive are categorised `executive_impersonation`. A SAFE verdict always reports the category `unknown`.

**Verdicts**
- **KNOWN_SCAM:** a URL, number or ID matches an official report and the score is at least 50; or there's official, news or campaign corroboration, plus at least 20 points from the message's own warning signs, a score of at least 60 and confidence of at least 0.6.
- **SAFE:** a score below 15, no red flags, no risky links, the message isn't trivially short, the user has reported no harm, and any non-official links, numbers or IDs were actually checked against the database.
- **SUSPICIOUS:** everything else.

So a failed or empty database never leads to SAFE, and similarity alone never leads to KNOWN_SCAM.

**Confidence** starts at 0.40 and changes as follows:
- +0.20 for a clear red flag; +0.20 for official corroboration (or +0.10 for news or user corroboration).
- −0.10 if no database was searched; −0.05 if semantic search or Gemini wasn't used.
- −0.10 for each contradiction; −0.15 for a very short message.

Every adjustment is listed in `confidence_notes`.

## Continuous collection

`python -m app.intelligence.worker run` runs one cycle every `INTEL_COLLECTION_INTERVAL_MINUTES`. Alternatively, `INTEL_SCHEDULER_ENABLED=true` runs the same loop in a thread inside the API process.

Each cycle:
1. **Incremental:** runs each due source, honouring robots.txt and ETag/Last-Modified, with retries and timeouts. A failing source backs off up to 8 intervals. At most `INTEL_MAX_ITEMS_PER_SOURCE` newest items per source.
2. **History:** for sources that list older reports, up to `INTEL_HISTORY_PAGES_PER_CYCLE` pages, resuming from a cursor saved in `intel_sources.history_cursor`. When a source has no older pages, `history_complete` is set and it stops.
3. **Reprocess:** up to `INTEL_REPROCESS_PER_CYCLE` records rejected by an older relevance filter are evaluated again.
4. **Backfill:** records extracted by rules only (Gemini unavailable or over budget) and records extracted before extraction v2 are re-extracted with Gemini; missing embeddings are added.
5. **Campaigns:** merges ones that converged and recomputes statuses.

Each item is processed in its own transaction: fingerprint, dedupe, relevance check, extraction, normalization, embedding and storage. Official items are also linked to matching campaigns. Every source run (incremental, history, reprocess) writes one row to `collection_runs`.

**Cost control:** Gemini extraction calls are capped at `INTEL_GEMINI_MAX_CALLS_PER_CYCLE` (default 40). Items over the cap are stored with rule-based extraction, so they are searchable at once, and are upgraded by backfill in later cycles. Items rejected by the keyword stage never reach Gemini.

| Source | Endpoint (checked December 2026) | Notes | History |
|---|---|---|---|
| RBI | `rbi.org.in/pressreleases_rss.xml` | RSS with ETag and Last-Modified (304 confirmed) | none: RSS has the latest items only; rbi.org.in answers our bot's robots.txt request with HTTP 418 and its archive needs ASP.NET form posts, so it isn't crawled |
| CERT-In | `cert-in.org.in/s2cMainServlet?pageid=PUBADVLIST02&year=YYYY[&next=15]` | HTML list, 15 per page; detail page fetched for fraud-related advisories (max 5 per run) | year by year, page by page, back to `INTEL_HISTORY_EARLIEST_YEAR`; cursor `YEAR:OFFSET` |
| I4C | `i4c.mha.gov.in/advisories.aspx` | HTML list; advisory bodies are PDFs (title and summary stored, PDF linked) | whole list is on one page (44 advisories from 2022); one uncapped pass |
| PIB (cyber crime) | `i4c.mha.gov.in/press-release.aspx` | PIB releases as listed by I4C (pib.gov.in returns 403 to bots) | whole list is on one page (51 releases from 2015); one uncapped pass |
| News | The Hacker News, BleepingComputer, Krebs on Security RSS | Kept only when India- or consumer-relevant | none (feeds hold the latest items only) |
| NPCI | not collected | robots.txt disallows all crawlers except search engines | — |
| PIB Fact Check | not collected | no public list or feed | — |
| cybercrime.gov.in | not collected | JavaScript app with no server-rendered content; complaint data isn't public | — |

## Relevance filter and rejected reports

A collected item is relevant if it passes two stages:

1. **Keyword stage** (`taxonomy.relevance_check`, no cost). Fraud and scam terms in English (including "defraud", "cybercrimes", "banking trojans", malicious apps and APKs, remote-access apps, account hacking, credential theft) and in Hindi, Marathi, Bengali, Tamil and Telugu script. Indic terms are matched without word boundaries, because Python's `\b` splits Devanagari words at vowel signs. International news additionally needs an India or consumer angle. Official cyber-crime sources (I4C, PIB cyber-crime list) are lenient: cyber-safety terms also pass, and Gemini decides.
2. **Model stage.** Gemini's `is_fraud_related`, with a `relevance_reason`. The prompt lists what counts (phishing, fake APKs, malware stealing money, remote-access, UPI/QR, KYC, impersonation, digital arrest, account takeover, mule accounts, awareness campaigns) and what doesn't (pure vulnerability bulletins, unrelated policy news, corporate ransomware without a consumer-fraud angle).

A rejected item is stored as `irrelevant` with its text, `rejection_stage` (`keyword` or `model`), `rejection_reason` and `filter_version`. When the rules change, `FILTER_VERSION` in `taxonomy.py` is increased, and older rejections are evaluated again: by `worker reprocess` (or automatically each cycle), and whenever the source lists the item again. Each evaluated record is stamped with the current version, so reprocessing is idempotent. Rejections stored before version 2 have no text; they are re-evaluated from their title and summary.

## What is extracted from a relevant report

Gemini (`IntelExtraction`, prompt `intel-extraction-v2`) returns: scam category, short scam type, `modus_operandi` (how the scammers operate), `impersonated_entities`, channels, tactics, target population, warning signs, URLs, phone numbers and other indicators (each verified against the source text), victim advice, a summary and its relevance reason. Source URL, publication date, fingerprint and source reliability are kept in the record and its `provenance`. The search text includes the title, scam type, impersonated organisations, method, summaries, warning signs and the first 3,000 characters of the original text.

## Retrieval signals

| Signal | How it's used |
|---|---|
| Exact indicator (URL, domain, phone, UPI ID, app) | strongest; relevance at least 0.9 |
| Keyword (full text) | coverage of the message's informative words, discounted for long documents |
| Semantic (pgvector) | report floor 0.82, strong 0.88, stand-out margin 0.02 above the median of the nearest 16; below 0.88 it needs a second signal |
| Near miss | above the report floor but not standing out; accepted **only** when keyword or category/tactic matching also finds the record |
| Single weak signal | a report found only by meaning below the strong value (0.88), or only by keywords below 0.30 coverage, is dropped (listed in `explain` as `dropped_single_weak_signal`) |
| Category and tactics | same scam category plus shared tactics (not "urgency"). Alone it means "an advisory describes this type of scam": match type `category`, relevance 0.25–0.40, at most 3 such hits, at most one counts for 5 points (official) or 3 (news), and it never counts as corroboration |
| Reliability and freshness | order the results (`rank_score`); they don't change the match strength |

Every evidence item carries `match_reasons`. `worker explain "message"` and `POST /api/v1/intel/explain` show each retriever's candidates, why near misses and non-matches failed, and the final hits; they make no Gemini call and store nothing.

## Monitoring

`worker status` and `GET /api/v1/intel/status` report:
- **Lifetime totals** from stored rows: records by status, by source and by category; usable records with embeddings, search text, warning signs, tactics, impersonated organisations, method and model summary; published date range per source; rejections by stage and reason, and how many await reprocessing.
- **Run statistics** from `collection_runs`: lifetime sums per source and mode (fetched, new, updated, duplicates, irrelevant, failed items, failed runs) and the 30 most recent runs.
- **Source health:** last check, last success, last error, consecutive failures and history progress.

## Campaigns

- A consented observation joins a campaign in any of these cases:
  - it uses the same template (only numbers or links differ);
  - its cosine similarity to the campaign is at least `CAMPAIGN_JOIN_SIMILARITY`;
  - its similarity is at least `CAMPAIGN_RELATED_SIMILARITY` and the scam category is the same;
  - it shares a non-official URL, phone number or UPI ID.

  Otherwise it starts a new **unverified** campaign.
- Exact and near-identical forwards update the existing observation and don't create new ones. A repeat from the same submitter changes no distinct counts.
- Statuses:
  - `unverified`: fewer than 2 events and no official link.
  - `emerging`: first seen within the last 14 days.
  - `active`: activity in the last 7 days that isn't falling.
  - `declining`: otherwise.
- `officially_corroborated` is set only when an official advisory is linked.

## Privacy and safety

- Investigations never store the user's message. Only `POST /api/v1/observations` with `consent: true` stores anything.
- Stored observations are redacted first: OTP and PIN codes, card, account, Aadhaar and PAN numbers, e-mail addresses, and salutation names are removed.
- Submitter IDs are stored only as HMAC hashes.
- Logs contain metadata only: verdict, score, counts and durations.

## Code walkthrough, file by file

Read the files in this order: data shapes, then storage, then text tools, then collection, then the agents.

### 1. Data shapes: `app/schemas/`

| File | What it holds | Why |
|---|---|---|
| `investigation.py` | `InvestigationInput`: the message, Agent 1's `TriageResult`, context and optional language and signals. It rejects unknown fields. `InvestigationResult`: verdict, category, risk score and level, confidence, warning signs, evidence, matched reports and campaigns, sources, explanation, actions, escalation and limitations. Also the smaller parts (`Evidence`, `RiskFactor`, `MatchedCampaign` and so on). | The contract with Agent 1 and Agent 3. Pydantic validates both ends. |
| `intelligence.py` | Enums: `ScamCategory`, `Tactic` (21 tricks such as an OTP request or a legal threat), `Channel`, `SourceType`, `VerificationStatus`. Gemini output shapes: `IntelExtraction` for collected reports and `MessageAnalysis` for the user's message. | Gemini must fill a fixed schema. Validators trim overly long lists and strings. |

### 2. Storage: `app/db/`

| File | What it does |
|---|---|
| `session.py` | `Database` wraps the SQLAlchemy engine, with `session()` (commit or rollback) and `ping()`. `init_schema()` creates the tables. On PostgreSQL it also creates the `vector` extension, full-text indexes and HNSW vector indexes. SQLite gets safe pragmas. `get_database()` returns `None` when `DATABASE_URL` is empty, so callers can carry on without a database. `migrate()` (run by `init-db`) adds any model column missing from an existing table; it only adds nullable columns, never drops or alters, and is idempotent. |
| `models.py` | Seven tables: `IntelligenceSource` (per-source progress: ETag, Last-Modified, last success, error count), `ScamIntelRecord` (one collected advisory or article), `UserObservation` (one redacted user report), `ObservationReport` (hashed submitter, so each person counts once), `SuspiciousIndicator` (URL, phone or UPI linked to a record or observation), `ScamCampaign`, and `CampaignObservation` (the link between them), plus `CollectionRun` (statistics of every collector run). `EmbeddingType` stores vectors as pgvector on PostgreSQL and as JSON elsewhere, so the same code runs on both. |
| `repositories.py` | One small class per table group (`SourceRepository`, `IntelRecordRepository`, `IndicatorRepository`, `ObservationRepository`, `CampaignRepository`). Other code never writes SQL directly. Key methods: `record_check` saves source progress; `find_matches` looks up indicators exactly; `register_submitter` counts distinct people; `counts` and `activity_times` feed the trend detector; `move_links` is used when two campaigns merge. |

### 3. Text tools: `app/intelligence/`

| File | What it does |
|---|---|
| `taxonomy.py` | The scam vocabulary. `TACTIC_PATTERNS` holds multilingual regexes (English, Hindi, Hinglish, Tamil, Bengali, Marathi) for each tactic. `detect_tactics` ignores protective sentences such as "never share your OTP"; the negation must sit in the same sentence. `infer_categories` maps keywords to a scam category. `relevance_check` decides whether a collected item is about fraud at all and says why (English and Indic-script terms, lenient mode for official cyber-crime sources); `FILTER_VERSION` marks the rule version for reprocessing. |
| `indicators.py` | Pulls URLs, bare domains, UPI IDs, e-mails, Indian, toll-free and international numbers, remote-access app names and APKs out of text. It also undoes defanging (`hxxp`, `[.]`). `domain_risk_notes` flags shorteners, punycode, raw IPs, risky TLDs and bank lookalikes. `is_official_domain` knows government and bank domains. `indicator_in_text` checks that an indicator Gemini returned really appears in the text. |
| `normalization.py` | `clean_text` and `canonical` normalise Unicode and spacing. `fingerprint` is the hash of the exact text, used for deduplication. `template_hash` hashes the text with numbers and links blanked, so the same scam with a new phone number shares a template. `language_of` detects the script, plus Hinglish by marker density. `redact_personal` masks OTPs, card, account, Aadhaar and PAN numbers, e-mails and salutation names, and keeps phone numbers because those are the scammers'. |
| `similarity.py` | Small maths: `cosine`, `jaccard` on word shingles, `near_duplicate`, `reciprocal_rank_fusion` (merges ranked lists) and `freshness` (decay with age). |
| `embeddings.py` | `EmbeddingService` lazily loads `intfloat/multilingual-e5-small` (384 dimensions). If loading fails, it waits 10 minutes before trying again, and meanwhile callers get `None` and use keyword search. |
| `search.py` | `HybridSearcher.search` combines exact indicator match, keyword search, semantic search, near misses corroborated by another signal, and category + tactic matching (see Retrieval signals). `_score` gives each hit a match strength and its reasons; reliability and freshness set `rank_score` for ordering. `explain=True` returns every retriever's candidates and why they failed. |

### 4. Collection: `app/intelligence/collectors/` and the pipeline

| File | What it does |
|---|---|
| `collectors/http.py` | `HttpFetcher`: standard-library HTTP. Checks robots.txt (cached) and honours Crawl-delay. Sends `If-None-Match` and `If-Modified-Since`, so unchanged pages come back as 304. Retries with backoff and caps response size. Uses an honest User-Agent. |
| `collectors/parsing.py` | `parse_feed` reads RSS and Atom and refuses XML entity tricks. `html_to_text` strips scripts, styles and tags. `parse_date` handles RSS and Indian date formats; a date with no time is pinned to noon IST so it doesn't slip a day. |
| `collectors/base.py` | `SourceDefinition` (key, name, type, URL, reliability), `CollectedItem` (one report) and the abstract `Collector`, whose subclasses implement `collect()`. |
| `collectors/feeds.py` | `RssCollector` and its subclasses: RBI (uses `prid` as the ID) and The Hacker News, BleepingComputer and Krebs. News items are kept only if they are India- or consumer-relevant. |
| `collectors/certin.py` | Reads the CERT-In yearly advisory list (15 per page) and fetches the detail page for up to 5 fraud-related advisories. `collect_history` walks older pages and years from a `YEAR:OFFSET` cursor. |
| `collectors/i4c.py` | I4C advisories (title plus PDF link) and PIB "Cyber Crimes" releases as listed on I4C's press page. Incremental runs keep the newest entries; `collect_history` takes the whole page once. |
| `collectors/registry.py` | `build_collectors` builds the enabled sources from `INTEL_SOURCES`. `UNAVAILABLE_SOURCES` records why NPCI, PIB Fact Check and cybercrime.gov.in aren't collected. |
| `extraction.py` | `IntelExtractor.extract` asks Gemini to fill `IntelExtraction` (throttled, up to 2048 tokens, at most `INTEL_GEMINI_MAX_CALLS_PER_CYCLE` calls per cycle). It keeps only indicators found in the text. On any failure it falls back to `rules()` (taxonomy plus indicators). It stops calling Gemini for the run after a key, model or daily-quota error. Every outcome carries a relevance reason and, if rejected, the rejection stage. |
| `pipeline.py` | `IngestionPipeline.run_collector` (incremental) and `run_history` (older pages, saved cursor), per source: fetch → skip known IDs and fingerprints (unless rejected by an older filter) → `_evaluate`: relevance → extract → embed → store the record and its indicators → link official records to campaigns → save progress and a `collection_runs` row. Rejected items keep their text and reason. `reprocess` re-evaluates old rejections; `backfill` re-extracts rules-only and pre-v2 records with Gemini and adds missing embeddings. Each item is its own transaction. |

### 5. User reports and campaigns

| File | What it does |
|---|---|
| `observations.py` | `ObservationService.submit`. With no consent it raises `ConsentRequiredError`, which the route turns into a 400. Then it redacts and fingerprints. An exact or near-identical forward (Jaccard ≥ 0.7, no new indicators) updates the existing row instead of adding one. The submitter is stored as an HMAC, so the same person never counts twice. Finally it hands off to the campaign tracker. |
| `clustering.py` | Pure decision logic. `choose_cluster` picks the best campaign for a new observation, by template, then semantic similarity, then similarity plus the same category, then a shared indicator. `update_centroid` keeps a running mean vector. `connected_groups` is union-find, used for merges. |
| `campaign_tracker.py` | Applies those decisions to the database. `assign_observation` joins an existing campaign or creates an unverified one. `link_official_records` and `corroborate_record` link official advisories (never news or user reports) to campaigns and set `officially_corroborated`. `merge_similar` merges campaigns whose centroids converged. |
| `trend_detector.py` | `classify` sets the status from activity times: unverified (fewer than 2 events and no official link), emerging (14 days or newer), active (recent and not falling) or declining. `update_all` refreshes every campaign; `category_trends` gives counts per category. |

### 6. Running it: runtime and worker

| File | What it does |
|---|---|
| `runtime.py` | `IntelligenceRuntime` creates the database, embeddings, searcher, extractor, tracker and other services once and shares them. Missing parts are `None`, never a crash. |
| `worker.py` | `IntelligenceScheduler.run_cycle` runs due sources (a failing source backs off), a history step, reprocessing, backfill and the campaign update. `run_forever` loops every `INTEL_COLLECTION_INTERVAL_MINUTES`; `start_background_scheduler` runs the same loop in a thread inside the API. Command-line commands: `init-db`, `collect [--source]`, `history [--source] [--pages] [--restart]`, `reprocess [--source] [--limit] [--dry-run]`, `explain "text"`, `run`, `trends`, `warmup`, `status`. |
| `monitoring.py` | `record_statistics` (lifetime totals, quality, rejections), `run_statistics` (from `collection_runs`) and `explain_match` (read-only retrieval diagnosis). |

### 7. The two agents and the service

| File | What it does |
|---|---|
| `prompts/intel_extraction_prompt.py`, `prompts/investigation_prompt.py` | System instructions for Gemini. Input is escaped and fenced, so text inside a message can't act as instructions to Gemini. |
| `agents/investigator_agent.py` | `InvestigatorAgent.investigate(inp)`: (1) `_subject` picks the text; a short "is this real?" uses the previous user turn. (2) Extracts indicators, tactics and categories with rules. (3) `_model_analysis` asks Gemini for a `MessageAnalysis`, optionally. (4) `_retrieve` runs the hybrid search. (5) `_build_evidence` attaches reliability (official > news > user) and freshness, and removes duplicate titles. (6) `_match_campaigns` finds related campaigns. (7) It notes every limitation, such as "no database" or "Gemini unavailable". It returns evidence only, never a verdict. |
| `agents/risk_analyzer_agent.py` | `RiskAnalyzerAgent.assess(evidence)` turns evidence into named `RiskFactor`s using the point tables (`TACTIC_POINTS`, link notes, intelligence and campaign points), caps each group, applies the red-flag floor of 50, then decides the verdict (see Verdicts). `_confidence` is computed separately, with a note for each adjustment. `_category`, `_actions`, `_escalation` and `_explain` produce the user-facing parts; a SAFE verdict shows "Reassuring signs" and the category `unknown`. |
| `services/investigation_service.py` | `InvestigationService.investigate(InvestigationInput) -> InvestigationResult`, the single reusable method. It runs the Investigator, then the Risk Analyzer, and assembles the result. If the Investigator crashes, it falls back to a rules-only investigation, so the result is never SAFE because of a failure. It logs only metadata: verdict, score and duration. |
| `routes/investigation.py` | `POST /api/v1/investigate` runs Agent 1, then Agent 2. `GET /api/v1/intel/status` reports source, collection and campaign health; `POST /api/v1/intel/explain` shows why stored reports match a message or not. `POST /api/v1/observations` takes consented reports: 400 without consent, 503 without a database. Each route returns 404 unless its setting is on. |

### 8. Existing files changed

| File | Change |
|---|---|
| `app/config.py` | Agent 2 settings (database, embeddings, thresholds, collection, feature flags) and the `database_configured` and `enabled_intel_sources` helpers. |
| `app/services/gemini_service.py` | Optional `max_output_tokens` parameter, defaulting to 512. Existing callers are unaffected. |
| `app/main.py` | Registers the investigation router; a lifespan hook starts the scheduler when `INTEL_SCHEDULER_ENABLED=true`. |
| `requirements.txt` | `sqlalchemy`, `psycopg[binary]`, `pgvector`, `sentence-transformers`. |
| `.env.example`, `README.md`, `.gitignore` | Documents the new settings and setup; ignores `data/`. |

Agent 1's files (`triage_agent.py`, `triage_rules.py`, `context_manager.py`) and `/api/v1/message` were not changed.

### How one request flows through the code

```
POST /api/v1/investigate
 └ routes/investigation.py ─ Agent 1 (TriageResult)
    └ InvestigationService.investigate
       ├ InvestigatorAgent  → indicators.py, taxonomy.py, GeminiService, search.py (→ db), campaign_tracker.py
       └ RiskAnalyzerAgent  → points + caps → verdict, confidence, actions, escalation
    └ InvestigationResult (JSON)
```

## Known limitations

- Names inside a message body can't be redacted reliably.
- I4C advisory PDFs aren't parsed (no PDF dependency); their titles and published summaries are used.
- RBI and news sources have no history; only their current feeds are collected.
- Gemini's free tier rate-limits extraction; items it can't process are kept with rule-based extraction until backfill succeeds.
- Category/tactic matching depends on the scam category being extracted correctly from both the message and the report.
- Collector parsers depend on page layouts, and a change shows up as a source warning or error.
- Similarity thresholds are starting values that need tuning on real traffic.
- Romanized Hinglish embeds weakly (0.81–0.86 against the same scam in other languages), so Hinglish variants may form a separate campaign until `worker trends` merges them.
- The PostgreSQL and pgvector path has not been run; only SQLite was tested.
- Geographic data isn't collected, because no source provides it reliably.
