"""IN SIMPLE WORDS:
Reads all settings (API keys, database address, on/off switches, thresholds) from the .env file and
environment variables, checks they are valid, and gives every other file one shared Settings object.
FLOW: .env / environment -> read and validate -> Settings object -> used by every other file
WHAT'S INSIDE (technical, in easy words):
- class Settings: reads every setting from environment variables / .env (Gemini key, model, timeouts,
  database URL, which intel sources are on, Gemini budget per cycle, history pages, debug endpoints ...).
  Agent 3 settings: AGENT3_ENABLED, AGENT3_DEBUG_ENDPOINT, AGENT3_USE_GEMINI, AGENT3_RUN_INVESTIGATION,
  AGENT3_HISTORY_TURNS, AGENT3_RESPONSE_MAX_TOKENS, CONVERSATION_HASH_SALT.
  Milestone 2: SUPPORT_CASES_ENABLED, SUPPORT_API_ENABLED, SUPPORT_API_KEY, SUPPORT_SEED_DEMO_TEAMS, DB_AUTO_MIGRATE,
  TREND_RECENT_DAYS, TREND_BASELINE_DAYS, TREND_MIN_ITEMS.
  LangGraph milestone: LANGGRAPH_CHECKPOINT (auto|postgres|sqlite|memory|off), LANGGRAPH_CHECKPOINT_URL,
  LANGGRAPH_CHECKPOINT_RETENTION_DAYS, REDIS_URL, REDIS_HISTORY_TURNS, REDIS_TTL_SECONDS,
  REDIS_SOCKET_TIMEOUT_SECONDS, CELERY_BROKER_URL, CONVERSATION_SUMMARY_MAX_CHARS.
- Settings.is_production -> bool: APP_ENV is production/prod (then a missing CONVERSATION_HASH_SALT stops start-up).
- Settings.gemini_configured() -> bool: is a Gemini API key present?
- Settings.database_configured() -> bool: is a DATABASE_URL present?
- Settings.enabled_intel_sources() -> set[str]: which collectors (rbi, certin, i4c, pib, news ...) are switched on.
- get_settings() -> Settings: builds Settings once and reuses it (cached).

Environment-based configuration. No secrets are hardcoded here."""

from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Feature flag: when false, POST /api/v1/message keeps the Day 1 behaviour exactly.
    triage_enabled: bool = False
    # Exposes POST /api/v1/triage (structured classification) for testing. Keep off in public tunnels.
    triage_debug_endpoint: bool = False

    # Gemini. Both must be set for Gemini to be used; otherwise the agent runs deterministic-only.
    gemini_api_key: SecretStr | None = None
    gemini_model: str | None = None  # read from env; deliberately no hardcoded default
    # The SDK forwards this as the server deadline (X-Server-Timeout); the Gemini API rejects
    # deadlines under 10 seconds with 400 INVALID_ARGUMENT, so 10 is the minimum.
    gemini_timeout_seconds: float = Field(default=10.0, ge=10, le=60)
    gemini_max_retries: int = Field(default=2, ge=0, le=5)
    gemini_total_budget_seconds: float = Field(default=15.0, gt=0, le=120)

    # Triage limits
    triage_confidence_threshold: float = Field(default=0.55, ge=0, le=1)
    triage_max_llm_chars: int = Field(default=4000, ge=200, le=20000)
    triage_max_detection_chars: int = Field(default=20000, ge=1000, le=100000)
    triage_max_context_turns: int = Field(default=8, ge=0, le=50)

    # ---- Agent 2: Investigation & Risk -------------------------------------------------------
    # Exposes POST /api/v1/investigate and GET /api/v1/intel/status for manual verification.
    investigation_debug_endpoint: bool = False
    # Exposes POST /api/v1/observations (consent-based user submissions). Off by default.
    observations_endpoint_enabled: bool = False
    # Salt for hashing submitter ids (e.g. WhatsApp numbers) so distinct reporters can be counted
    # without storing who they are. Without it, submitters are not counted individually.
    observation_hash_salt: SecretStr | None = None
    investigation_use_gemini: bool = True

    # Database. postgresql+psycopg://user:pass@host:5432/db (recommended, with pgvector),
    # or sqlite:///./data/intel.db for a local trial. Unset = Agent 2 runs without intelligence.
    database_url: SecretStr | None = None
    pgvector_enabled: bool = True  # PostgreSQL only; requires the `vector` extension

    # Embeddings (Sentence Transformers). Multilingual model covering Hindi, Tamil, Bengali, Marathi, English.
    embedding_enabled: bool = True
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_dim: int = Field(default=384, ge=32, le=4096)

    # Retrieval and campaign thresholds (cosine similarity of normalized embeddings). Calibrated for
    # multilingual-e5-small, whose scores are compressed: unrelated messages ~0.80-0.86, the same scam
    # translated into Hindi/Bengali/Tamil ~0.89-0.97. Re-calibrate if EMBEDDING_MODEL changes.
    retrieval_strong_similarity: float = Field(default=0.90, ge=0, le=1)
    retrieval_min_similarity: float = Field(default=0.85, ge=0, le=1)
    campaign_join_similarity: float = Field(default=0.90, ge=0, le=1)
    campaign_related_similarity: float = Field(default=0.85, ge=0, le=1)
    # Message -> published report (advisory/article) similarity is asymmetric and lower (~0.75-0.85). A report
    # counts as a semantic match only above this floor AND when it stands out from the other candidates by
    # at least the margin (or exceeds the strong value).
    retrieval_record_min_similarity: float = Field(default=0.82, ge=0, le=1)
    retrieval_record_strong_similarity: float = Field(default=0.88, ge=0, le=1)
    retrieval_record_min_margin: float = Field(default=0.02, ge=0, le=0.5)
    intel_freshness_days: int = Field(default=365, ge=7, le=3650)

    # Continuous collection.
    intel_scheduler_enabled: bool = False  # run the collector inside the API process
    intel_collection_interval_minutes: int = Field(default=360, ge=15, le=10080)
    intel_sources: str = ""  # comma-separated source keys; empty = all enabled sources
    intel_http_timeout_seconds: float = Field(default=20.0, ge=3, le=120)
    intel_http_max_retries: int = Field(default=2, ge=0, le=5)
    intel_max_items_per_source: int = Field(default=25, ge=1, le=200)
    intel_user_agent: str = "RedFlagDetector-IntelBot/0.1 (public advisory collector)"
    intel_gemini_extraction: bool = True
    intel_gemini_min_interval_seconds: float = Field(default=4.0, ge=0, le=120)
    # Cost control: Gemini extraction calls per collection cycle (incl. backfill); 0 = unlimited. Items over the
    # budget are stored with rule-based extraction and upgraded by later cycles.
    intel_gemini_max_calls_per_cycle: int = Field(default=40, ge=0, le=2000)
    # Historical collection (older advisories), resumable and spread over cycles.
    intel_history_enabled: bool = True
    intel_history_pages_per_cycle: int = Field(default=4, ge=1, le=100)
    intel_history_earliest_year: int = Field(default=2010, ge=2000, le=2100)
    # Rejected records re-evaluated per cycle after the relevance rules change (see FILTER_VERSION).
    intel_reprocess_per_cycle: int = Field(default=50, ge=0, le=5000)

    # ---- Agent 3: Response, Panic Mode, conversation state ----------------------------------
    # When true (and TRIAGE_ENABLED=true), POST /api/v1/message runs Agent 1 -> Agent 2 -> Agent 3.
    # When false, /message keeps the Agent 1-only reply adapter.
    agent3_enabled: bool = True
    # Exposes POST /api/v1/agent3 (full Agent 3 result as JSON) for testing. Keep off in public tunnels.
    agent3_debug_endpoint: bool = False
    agent3_use_gemini: bool = True  # Gemini writes NORMAL replies; emergency texts never need it
    agent3_run_investigation: bool = True  # run Agent 2 inside /message when Agent 1 asks for it
    agent3_history_turns: int = Field(default=8, ge=0, le=50)  # stored turns given to Agent 1 / Gemini
    agent3_response_max_tokens: int = Field(default=700, ge=128, le=4096)
    # Salt for hashing user ids / conversation ids before they are stored. Set it in production.
    conversation_hash_salt: SecretStr | None = None

    # ---- Milestone 2: human support, case routing, trends --------------------------------------
    # Agent 3 opens/updates a support case on Panic Mode and human-handoff turns (needs the database).
    # Milestone 3: deployment environment. "production" makes the demo seed command refuse to run.
    app_env: str = "development"
    support_cases_enabled: bool = True
    # Exposes /api/v1/support/* (case APIs). Off by default, like the other internal endpoints.
    support_api_enabled: bool = False
    # Shared secret every support API call must send in X-Support-Key (demo-level access control; see checkpoint-02).
    support_api_key: SecretStr | None = None
    # Base URL of the Human Support Dashboard. When set, Agent 3 adds the case link (<url>/#/cases/<id>) to the
    # user's message only when the complaint draft is displayed or the user asks for the case / dashboard link
    # (a new case shows only its RFD reference).
    # Empty = no link. WARNING: the dashboard has no login yet; anyone who can open this URL can read every case.
    dashboard_public_url: str = "http://127.0.0.1:8081"
    # ---- Case notifications + follow-ups (services/case_notifications.py, routes/automation.py) ----------------
    # Case events write user notifications to the case_notifications outbox; n8n delivers them (simulated today).
    case_notifications_enabled: bool = True
    # Follow-up question FOLLOW_UP_FIRST_HOURS after a case is created, at most one reminder after
    # FOLLOW_UP_REMINDER_HOURS more; stops on resolution or when the user replies "stop".
    follow_up_enabled: bool = True
    follow_up_first_hours: float = Field(default=24, gt=0, le=720)
    follow_up_reminder_hours: float = Field(default=24, gt=0, le=720)
    # Key n8n sends in X-Automation-Key for /api/v1/automation/*. Empty = those endpoints answer 503.
    automation_api_key: SecretStr | None = None
    # ---- Kipps gateway (app/kipps_gateway.py, the only app reachable through ngrok) ------------------------------
    # Kipps sends this in the header X-Api-Key. Empty = no password is needed.
    message_api_key: SecretStr | None = None
    # Most seconds Gemini may use per WhatsApp message (0 = the gateway's default, 7.5); then the fixed texts answer.
    message_gemini_seconds: float = Field(default=0, ge=0, le=60)
    # ---- Voice (routes/voice.py + the separate local speech service in speech/) --------------------------------
    voice_enabled: bool = False  # false: /api/v1/voice/* answers 404; typing works the same either way
    speech_service_url: str = "http://127.0.0.1:8096"
    speech_timeout_seconds: float = Field(default=180, gt=0, le=600)  # first use also loads the model
    voice_max_audio_bytes: int = Field(default=5_000_000, ge=10_000, le=25_000_000)
    # Below this transcription confidence the user checks the text first (amounts and numbers: always checked).
    voice_min_confidence: float = Field(default=0.6, ge=0, le=1)
    # Seed the SIMULATED "[DEMO]" support teams and demo agents (never real bank / government desks).
    support_seed_demo_teams: bool = True
    # API start-up: create missing tables and add missing nullable columns (same as `worker init-db`). Idempotent.
    db_auto_migrate: bool = True
    # Trend detection windows (days) and the minimum evidence before a pattern is called a trend.
    trend_recent_days: int = Field(default=30, ge=7, le=365)
    trend_baseline_days: int = Field(default=90, ge=14, le=1095)
    trend_min_items: int = Field(default=3, ge=2, le=50)

    # ---- LangGraph integration: graph checkpoints, Redis cache, Celery workers -------------------
    # Where the LangGraph checkpointer stores one checkpoint per turn (thread_id = hashed conversation key).
    # auto: PostgreSQL when DATABASE_URL is PostgreSQL, else a separate SQLite file next to the SQLite database.
    # The `conversations` table stays the source of truth; checkpoints record each graph run.
    langgraph_checkpoint: str = Field(default="auto", pattern="^(auto|postgres|sqlite|memory|off)$")
    # Optional explicit location: a postgresql:// URL or a SQLite file path. Empty = derived from DATABASE_URL.
    langgraph_checkpoint_url: SecretStr | None = None
    # Redis = fast, temporary conversation context + Celery broker. Empty = no cache (PostgreSQL only).
    redis_url: SecretStr | None = None
    redis_history_turns: int = Field(default=20, ge=2, le=200)  # turns kept in conversation:{key}:history
    redis_ttl_seconds: int = Field(default=7 * 24 * 3600, ge=60, le=90 * 24 * 3600)
    redis_socket_timeout_seconds: float = Field(default=0.5, gt=0, le=10)
    # Celery broker (Redis). Empty = background tasks are not queued (the API still works).
    celery_broker_url: SecretStr | None = None
    # Checkpoints of conversations idle longer than this are deleted by the scheduled cleanup task.
    langgraph_checkpoint_retention_days: int = Field(default=90, ge=1, le=3650)
    # Deterministic rolling conversation summary given to Agent 3 (never replaces collected incident fields).
    conversation_summary_max_chars: int = Field(default=600, ge=100, le=4000)

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in ("production", "prod")

    @model_validator(mode="after")
    def _budget_covers_one_attempt(self) -> "Settings":
        if self.gemini_total_budget_seconds < self.gemini_timeout_seconds:
            raise ValueError("GEMINI_TOTAL_BUDGET_SECONDS must be >= GEMINI_TIMEOUT_SECONDS")
        return self

    @property
    def gemini_configured(self) -> bool:
        key = self.gemini_api_key.get_secret_value().strip() if self.gemini_api_key else ""
        return bool(key) and bool(self.gemini_model and self.gemini_model.strip())

    @property
    def database_configured(self) -> bool:
        return bool(self.database_url and self.database_url.get_secret_value().strip())

    @property
    def enabled_intel_sources(self) -> set[str]:
        return {s.strip() for s in self.intel_sources.split(",") if s.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
