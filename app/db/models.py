"""IN SIMPLE WORDS:
Describes every database table: sources and their progress, collected reports, user reports, links and
phone numbers, scam campaigns, and a log of every collection run.
FLOW: Python classes -> database tables (intel_sources, intel_records, user_observations, ... collection_runs)
WHAT'S INSIDE (technical, in easy words):
- Database tables (SQLAlchemy):
  IntelligenceSource: one row per source (RBI, CERT-In, I4C, PIB, news), reliability, etag, history cursor.
  ScamIntelRecord: one advisory / article: text, status (extracted / rules_extracted / irrelevant / pending),
    category, tactics, modus_operandi, impersonated_entities, rejection_reason, filter_version, embedding.
  UserObservation + ObservationReport: user-reported scam messages (redacted) and who reported them (hashed).
  SuspiciousIndicator: URLs / phones / UPI IDs found in records or reports.
  ScamCampaign + CampaignObservation: groups of similar scams and their members.
  CollectionRun: one row per collector run (fetched, new, irrelevant, deferred, errors ...) for monitoring.
  Conversation + ConversationMessage (Agent 3): chat state per hashed user (action, workflow status,
    collected incident details, pending question, last Agent 1/2 results, complaint draft) and every message.
  SupportTeam / SupportAgent / SupportCase / CaseNote / CaseEvent (Milestone 2): human support cases, demo teams,
    routing result, assignment, status, notes and audit trail. TrendSnapshot: persisted trend reports.
  UserObservation also stores industry, region_state, region_city, impersonated_entities (Milestone 2).
- EmbeddingType: stores vectors as pgvector on PostgreSQL, as JSON on SQLite.
- utcnow() / as_utc(): time helpers.

SQLAlchemy models for the Scam Intelligence Platform.

Tables
- intel_sources          public sources + collection checkpoints (ETag, Last-Modified, failures)
- intel_records          one collected public report (original text kept for evidence) + extraction + embedding
- intel_indicators       URLs / domains / phones / UPI IDs / apps linked to a record or an observation
- user_observations      consented, redacted user-submitted messages (deduplicated by fingerprint)
- observation_reports    one row per distinct (hashed) submitter of an observation; no identities stored
- scam_campaigns         clusters of related messages across wording and language
- campaign_observations  campaign <-> observation / official-record links
- collection_runs        one row per source per collection run (incremental / history / reprocess) for monitoring
- conversations          Agent 3: one chat per (hashed) user: action, workflow, collected incident details, draft
- conversation_messages  Agent 3: every user/assistant message (secrets redacted) + Agent 1/2 results per turn
- support_teams          Milestone 2: SIMULATED demo support queues by industry / region / category (+ GENERAL_SUPPORT)
- support_agents         Milestone 2: support people (demo), role agent | supervisor
- support_cases          Milestone 2: human-support cases (one open case per conversation), routing, priority, status
- case_notes / case_events  internal notes and the audit trail of every case change
- trend_snapshots        computed trend reports (categories, tactics, impersonated organisations, indicators)

Columns added after the first release are nullable and created by `worker init-db` (see
Database.migrate in app/db/session.py); code reads them with `or` fallbacks.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.config import get_settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything we store is UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class EmbeddingType(TypeDecorator):
    """pgvector `vector(dim)` on PostgreSQL with PGVECTOR_ENABLED=true; JSON list of floats elsewhere."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect):  # type: ignore[override]
        if dialect.name == "postgresql" and get_settings().pgvector_enabled:
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dim))
        # none_as_null: store "no embedding" as SQL NULL (not JSON 'null') so IS NULL filters work.
        return dialect.type_descriptor(JSON(none_as_null=True))

    def process_bind_param(self, value, dialect):  # type: ignore[override]
        if value is None:
            return None
        values = [float(x) for x in value]
        if len(values) != self.dim:
            raise ValueError(f"embedding has {len(values)} dimensions, expected {self.dim}")
        return values

    def process_result_value(self, value, dialect):  # type: ignore[override]
        if value is None:
            return None
        return [float(x) for x in value]


_DIM = get_settings().embedding_dim


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[str]: JSON}


class IntelligenceSource(Base):
    __tablename__ = "intel_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    organization: Mapped[str] = mapped_column(String(120))
    source_type: Mapped[str] = mapped_column(String(32))
    verification_status: Mapped[str] = mapped_column(String(32))
    reliability: Mapped[float] = mapped_column(Float)
    homepage_url: Mapped[str] = mapped_column(String(1000))
    feed_url: Mapped[str] = mapped_column(String(1000))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # checkpoint
    etag: Mapped[str | None] = mapped_column(String(300), default=None)
    last_modified: Mapped[str | None] = mapped_column(String(100), default=None)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_status: Mapped[str | None] = mapped_column(String(40), default=None)
    last_error: Mapped[str | None] = mapped_column(String(500), default=None)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    items_collected: Mapped[int] = mapped_column(Integer, default=0)
    # Historical collection (older advisories): resumable cursor, e.g. "2024:30" for CERT-In.
    history_cursor: Mapped[str | None] = mapped_column(String(100), default=None, nullable=True)
    history_complete: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)
    history_last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ScamIntelRecord(Base):
    __tablename__ = "intel_records"
    __table_args__ = (UniqueConstraint("source_id", "external_id", name="uq_record_source_item"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("intel_sources.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(300))
    url: Mapped[str | None] = mapped_column(String(1000), default=None)
    title: Mapped[str] = mapped_column(String(500))
    summary: Mapped[str | None] = mapped_column(Text, default=None)  # original excerpt from the source
    content: Mapped[str | None] = mapped_column(Text, default=None)  # original text (bounded) for evidence
    content_fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None, index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    language: Mapped[str] = mapped_column(String(16), default="Unknown")
    # pending_extraction | extracted | rules_extracted | irrelevant
    status: Mapped[str] = mapped_column(String(24), default="pending_extraction", index=True)
    is_fraud_related: Mapped[bool] = mapped_column(Boolean, default=False)
    scam_category: Mapped[str] = mapped_column(String(40), default="unknown", index=True)
    scam_type: Mapped[str | None] = mapped_column(String(80), default=None)
    channels: Mapped[list[str]] = mapped_column(JSON, default=list)
    target_population: Mapped[list[str]] = mapped_column(JSON, default=list)
    tactics: Mapped[list[str]] = mapped_column(JSON, default=list)
    warning_signs: Mapped[list[str]] = mapped_column(JSON, default=list)
    recommendations: Mapped[list[str]] = mapped_column(JSON, default=list)
    extraction_method: Mapped[str | None] = mapped_column(String(16), default=None)  # gemini | rules
    extraction_model: Mapped[str | None] = mapped_column(String(80), default=None)
    extraction_error: Mapped[str | None] = mapped_column(String(64), default=None)
    # Extraction v2 fields.
    impersonated_entities: Mapped[list[str] | None] = mapped_column(JSON, default=list, nullable=True)
    modus_operandi: Mapped[str | None] = mapped_column(Text, default=None, nullable=True)
    # Why a record was rejected ("keyword" or "model" stage), and with which filter version, so rejected
    # records can be re-evaluated safely when the rules improve (worker reprocess).
    rejection_stage: Mapped[str | None] = mapped_column(String(16), default=None, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(300), default=None, nullable=True)
    filter_version: Mapped[int | None] = mapped_column(Integer, default=0, nullable=True)
    reprocessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None, nullable=True)
    search_text: Mapped[str | None] = mapped_column(Text, default=None)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingType(_DIM), default=None)
    embedding_model: Mapped[str | None] = mapped_column(String(120), default=None)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    source: Mapped[IntelligenceSource] = relationship(lazy="joined")


class UserObservation(Base):
    __tablename__ = "user_observations"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)  # exact-forward dedupe
    template_hash: Mapped[str] = mapped_column(String(64), index=True)  # same template, different numbers
    redacted_text: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(16), default="Unknown")
    channel: Mapped[str] = mapped_column(String(32), default="whatsapp")
    scam_category: Mapped[str] = mapped_column(String(40), default="unknown", index=True)
    tactics: Mapped[list[str]] = mapped_column(JSON, default=list)
    verification_status: Mapped[str] = mapped_column(String(32), default="user_reported")
    consent_version: Mapped[str] = mapped_column(String(32))
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    submission_count: Mapped[int] = mapped_column(Integer, default=1)  # includes repeated forwards
    distinct_submitters: Mapped[int] = mapped_column(Integer, default=0)  # counted via salted hashes only
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    search_text: Mapped[str | None] = mapped_column(Text, default=None)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingType(_DIM), default=None)
    embedding_model: Mapped[str | None] = mapped_column(String(120), default=None)
    # Milestone 2 (nullable, added by Database.migrate on existing databases).
    industry: Mapped[str | None] = mapped_column(String(32), default=None, nullable=True, index=True)
    region_state: Mapped[str | None] = mapped_column(String(60), default=None, nullable=True)
    region_city: Mapped[str | None] = mapped_column(String(60), default=None, nullable=True)
    impersonated_entities: Mapped[list[str] | None] = mapped_column(JSON, default=list, nullable=True)


class ObservationReport(Base):
    """Distinct-submitter bookkeeping. `submitter_hash` is an HMAC; the raw id is never stored."""

    __tablename__ = "observation_reports"
    __table_args__ = (UniqueConstraint("observation_id", "submitter_hash", name="uq_obs_submitter"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey("user_observations.id", ondelete="CASCADE"), index=True)
    submitter_hash: Mapped[str] = mapped_column(String(64))
    times: Mapped[int] = mapped_column(Integer, default=1)
    first_submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SuspiciousIndicator(Base):
    __tablename__ = "intel_indicators"
    __table_args__ = (Index("ix_indicator_kind_value", "kind", "normalized_value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    value: Mapped[str] = mapped_column(String(300))
    normalized_value: Mapped[str] = mapped_column(String(300))
    origin: Mapped[str] = mapped_column(String(16))  # official | news | user_report
    record_id: Mapped[int | None] = mapped_column(ForeignKey("intel_records.id", ondelete="CASCADE"), index=True, default=None)
    observation_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_observations.id", ondelete="CASCADE"), index=True, default=None
    )
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScamCampaign(Base):
    __tablename__ = "scam_campaigns"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(200))
    scam_category: Mapped[str] = mapped_column(String(40), default="unknown", index=True)
    status: Mapped[str] = mapped_column(String(16), default="unverified", index=True)  # emerging|active|declining|unverified
    officially_corroborated: Mapped[bool] = mapped_column(Boolean, default=False)
    centroid: Mapped[list[float] | None] = mapped_column(EmbeddingType(_DIM), default=None)
    distinct_observations: Mapped[int] = mapped_column(Integer, default=0)
    distinct_submitters: Mapped[int] = mapped_column(Integer, default=0)
    official_record_count: Mapped[int] = mapped_column(Integer, default=0)
    languages: Mapped[list[str]] = mapped_column(JSON, default=list)
    variations: Mapped[list[str]] = mapped_column(JSON, default=list)  # redacted sample wordings
    indicators: Mapped[list[str]] = mapped_column(JSON, default=list)  # "kind:normalized"
    regions: Mapped[list[str]] = mapped_column(JSON, default=list)  # only if reliably known; usually empty
    first_observed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_observed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    status_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("scam_campaigns.id"), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CampaignObservation(Base):
    """Links a campaign to a user observation or to an official record that corroborates it."""

    __tablename__ = "campaign_observations"
    __table_args__ = (
        UniqueConstraint("campaign_id", "observation_id", name="uq_campaign_obs"),
        UniqueConstraint("campaign_id", "record_id", name="uq_campaign_record"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("scam_campaigns.id", ondelete="CASCADE"), index=True)
    observation_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_observations.id", ondelete="CASCADE"), index=True, default=None
    )
    record_id: Mapped[int | None] = mapped_column(ForeignKey("intel_records.id", ondelete="CASCADE"), index=True, default=None)
    similarity: Mapped[float | None] = mapped_column(Float, default=None)
    method: Mapped[str] = mapped_column(String(32))  # semantic | semantic+category | indicator | template
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class CollectionRun(Base):
    """Statistics of one collector run (or reprocess run) for monitoring. Counts only, no content."""

    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # incremental | history | reprocess
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    status: Mapped[str] = mapped_column(String(24), default="running")  # ok | empty | not_modified | failed
    fetched: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    irrelevant: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    gemini_extracted: Mapped[int] = mapped_column(Integer, default=0)
    rules_extracted: Mapped[int] = mapped_column(Integer, default=0)
    embedded: Mapped[int] = mapped_column(Integer, default=0)
    deferred: Mapped[int | None] = mapped_column(Integer, default=0, nullable=True)  # awaiting a Gemini decision
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)  # short error codes only
    cursor: Mapped[str | None] = mapped_column(String(100), default=None)  # history position after the run



# ---------------------------------------------------------------- Agent 3: conversation state


class Conversation(Base):
    """One chat per user (or per caller-supplied conversation id). Holds Agent 3's workflow state.

    Identity is stored only as salted hashes (conversation_key, user_ref): never a phone number."""

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_key: Mapped[str] = mapped_column(String(64), unique=True)  # HMAC of user_id / conversation_id
    user_ref: Mapped[str | None] = mapped_column(String(64), index=True, default=None)  # HMAC of user_id
    channel: Mapped[str] = mapped_column(String(32), default="whatsapp")
    language: Mapped[str | None] = mapped_column(String(32), default=None)
    current_action: Mapped[str | None] = mapped_column(String(32), default=None)  # last Action
    workflow: Mapped[str | None] = mapped_column(String(32), default=None)  # "incident_collection" or None
    workflow_status: Mapped[str] = mapped_column(String(32), default="idle")
    collected: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # IncidentField -> FieldValue
    missing: Mapped[list[str]] = mapped_column(JSON, default=list)
    pending_question: Mapped[str | None] = mapped_column(String(48), default=None)
    question_attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_triage: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    last_investigation: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    complaint_draft: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    closed_workflows: Mapped[list[Any]] = mapped_column(JSON, default=list)  # earlier finished/cancelled incidents
    # LangGraph milestone: conversation facts (organisations, scammer requests, denials, evidence) and a compact
    # deterministic summary. Nullable so `init_schema` can add them to existing databases.
    facts: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, default=None, nullable=True)
    handoff_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, index=True)


class ConversationMessage(Base):
    """One message in a conversation (user or assistant). Text is stored with OTPs/PINs/passwords redacted."""

    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "external_message_id", name="uq_conversation_external_message"),
        Index("ix_conversation_messages_conv_id", "conversation_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    text: Mapped[str] = mapped_column(Text)
    action: Mapped[str | None] = mapped_column(String(32), default=None)
    triage: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # Agent 1 result (user messages)
    investigation: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # Agent 2 summary
    external_message_id: Mapped[str | None] = mapped_column(String(128), default=None)  # Kipps message id (dedupe)
    in_reply_to: Mapped[int | None] = mapped_column(Integer, default=None)  # assistant -> user message id
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- Milestone 2: human support and trends


class SupportTeam(Base):
    """A support queue. Seeded rows are SIMULATED hackathon demo teams (is_demo=True), not real bank/government desks."""

    __tablename__ = "support_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)  # e.g. DEMO_BANKING_MH, GENERAL_SUPPORT
    name: Mapped[str] = mapped_column(String(160))
    industry: Mapped[str] = mapped_column(String(32), index=True)  # schemas.support.Industry or "general"
    region: Mapped[str] = mapped_column(String(60), default="ALL")  # canonical Indian state/UT name or ALL
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty = every category of the industry
    description: Mapped[str] = mapped_column(String(400), default="")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SupportAgent(Base):
    """A support person. `handle` is what the API caller identifies as (X-Support-Agent header)."""

    __tablename__ = "support_agents"

    id: Mapped[int] = mapped_column(primary_key=True)
    handle: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    team_id: Mapped[int | None] = mapped_column(ForeignKey("support_teams.id"), index=True, default=None)
    role: Mapped[str] = mapped_column(String(16), default="agent")  # agent | supervisor
    is_demo: Mapped[bool] = mapped_column(Boolean, default=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SupportCase(Base):
    """One human-support case. At most one OPEN case per conversation (open_key is unique; NULL once resolved)."""

    __tablename__ = "support_cases"
    __table_args__ = (
        UniqueConstraint("open_key", name="uq_support_case_open_conversation"),
        Index("ix_support_cases_queue", "status", "priority_rank", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), index=True, default=None)
    open_key: Mapped[int | None] = mapped_column(Integer, default=None)  # = conversation_id while not RESOLVED
    previous_case_id: Mapped[int | None] = mapped_column(Integer, default=None)
    source: Mapped[str] = mapped_column(String(32))  # human_handoff | panic_mode
    status: Mapped[str] = mapped_column(String(16), default="NEW", index=True)
    priority: Mapped[str] = mapped_column(String(16), default="medium")
    priority_rank: Mapped[int] = mapped_column(Integer, default=2)  # 0 critical .. 3 low (queue order)
    priority_locked: Mapped[bool] = mapped_column(Boolean, default=False)  # set by a human: automation won't change it
    escalation_reason: Mapped[str] = mapped_column(String(400), default="")
    scam_category: Mapped[str] = mapped_column(String(40), default="unknown", index=True)
    industry: Mapped[str] = mapped_column(String(32), default="general", index=True)
    region_state: Mapped[str | None] = mapped_column(String(60), default=None, index=True)
    region_city: Mapped[str | None] = mapped_column(String(60), default=None)
    contact: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # channel, hashed user ref, language
    original_messages: Mapped[list[Any]] = mapped_column(JSON, default=list)  # suspicious / incident messages (redacted)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # indicators + matched report references
    triage: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    investigation: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    verdict: Mapped[str | None] = mapped_column(String(16), default=None)
    risk_score: Mapped[int | None] = mapped_column(Integer, default=None)
    panic: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # workflow status + collected details
    complaint_draft: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("support_teams.id"), index=True, default=None)
    assigned_agent_id: Mapped[int | None] = mapped_column(ForeignKey("support_agents.id"), index=True, default=None)
    routing: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # rule, candidates, reason
    resolution_note: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    first_assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Milestone 3: True only for cases created by the explicit demo seed command (app/demo/seed_support.py).
    is_demo: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)
    # Follow-ups (services/case_notifications.py): status scheduled | awaiting_reply | completed | no_response |
    # stopped, due_at, reminder_due_at, reminders_sent, question, opted_out, replies. NULL = no follow-up planned.
    follow_up: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None, nullable=True)


class CaseNote(Base):
    """Internal note written by a support agent. Never shown to the user."""

    __tablename__ = "case_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("support_cases.id", ondelete="CASCADE"), index=True)
    author_agent_id: Mapped[int | None] = mapped_column(ForeignKey("support_agents.id"), default=None)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CaseEvent(Base):
    """Audit trail: every automatic or human change to a case (created, routed, claimed, status, priority ...)."""

    __tablename__ = "case_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("support_cases.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(64))  # agent handle or "system"
    event_type: Mapped[str] = mapped_column(String(32))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CaseNotification(Base):
    """Outbox of user-facing case messages (case created, human assigned / replied, status, resolved, follow-up).
    The backend writes a row in the same transaction as the case change; n8n claims pending rows and delivers them
    (today: simulated, no WhatsApp). dedupe_key is unique, so the same event never produces two messages.
    simulated=True rows come from the test interface and never change a case."""

    __tablename__ = "case_notifications"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_case_notification_dedupe"),
        Index("ix_case_notifications_status", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("support_cases.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[int | None] = mapped_column(Integer, index=True, default=None)
    event: Mapped[str] = mapped_column(String(32))  # case_created | human_assigned | human_response | status_changed | case_resolved | follow_up_due | follow_up_reminder
    dedupe_key: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(16), default="en")
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | sending | delivered | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    delivery_channel: Mapped[str | None] = mapped_column(String(32), default=None)  # "simulated" today; "kipps" later
    last_error: Mapped[str | None] = mapped_column(String(300), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class TrendSnapshot(Base):
    """One computed trend report (intelligence + user observations). Kept for history; the latest is served."""

    __tablename__ = "trend_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    window: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
