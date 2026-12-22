"""IN SIMPLE WORDS:
Defines the exact shapes Agent 3 works with: which action was chosen (normal answer, panic mode, human
handoff), the incident details collected from a victim, the complaint draft, and Agent 3's final result.
FLOW: Agent 1 + Agent 2 results -> ActionDecision -> (IncidentState / ComplaintDraft) -> Agent3Result
WHAT'S INSIDE (technical, in easy words):
- Action: NORMAL_RESPONSE | PANIC_MODE | HUMAN_HANDOFF (chosen by agents/action_selector.py).
- WorkflowStatus: idle, collecting, awaiting_review, confirmed, cancelled (incident-collection workflow).
- IncidentField: the 9 details Panic Mode collects (amount_lost ... recovery_steps_taken).
- FieldValue: one collected answer: value, status (provided / skipped / not_applicable), source.
- ActionDecision: action + reasons + safety_level + workflow command; output of select_action().
- ComplaintDraft: structured complaint (confirmed vs missing details); output of complaint_generator.
- ResponseDraft: the JSON shape Gemini must return for a normal reply ({reply}).
- Agent3Input / Agent3Result: what services/agent3_service.py takes in and returns to the message route
  (Milestone 2: Agent3Result.support_case;
  LangGraph milestone: Agent3Result.graph_path / controller / cache, ConversationState.facts / summary).

Typed contracts for Agent 3 (Response, Panic Mode, Conversation State). Independent of FastAPI."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.triage import ConversationTurn, TriageResult


class Action(str, Enum):
    NORMAL_RESPONSE = "NORMAL_RESPONSE"
    PANIC_MODE = "PANIC_MODE"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"


class WorkflowStatus(str, Enum):
    IDLE = "idle"
    COLLECTING = "collecting"  # asking incident questions one at a time
    AWAITING_REVIEW = "awaiting_review"  # complaint draft shown, waiting for CONFIRM / CHANGE
    CONFIRMED = "confirmed"  # user approved the draft (it is NOT submitted anywhere by us)
    CANCELLED = "cancelled"


class IncidentField(str, Enum):
    AMOUNT_LOST = "amount_lost"
    PAYMENT_METHOD = "payment_method"
    BANK_OR_PROVIDER = "bank_or_provider"
    TRANSACTION_REFERENCE = "transaction_reference"
    INCIDENT_DATETIME = "incident_datetime"
    INCIDENT_DESCRIPTION = "incident_description"
    SUSPICIOUS_IDENTIFIERS = "suspicious_identifiers"
    CREDENTIALS_SHARED = "credentials_shared"
    RECOVERY_STEPS_TAKEN = "recovery_steps_taken"


class FieldValue(BaseModel):
    value: str | None = Field(default=None, max_length=1500)  # what we record (redacted, never an OTP/PIN)
    status: Literal["provided", "skipped", "not_applicable"] = "provided"
    source: Literal["user_answer", "initial_message", "agent1_signal"] = "user_answer"


class ActionDecision(BaseModel):
    action: Action
    reasons: list[str] = Field(default_factory=list)
    # none: plain answer; caution: deterministic safety note is added; urgent: emergency steps (panic).
    safety_level: Literal["none", "caution", "urgent"] = "none"
    # What to do with the incident workflow on this turn.
    workflow_command: Literal["none", "start", "continue", "cancel", "handoff"] = "none"


class ComplaintDraft(BaseModel):
    title: str
    incident_description: str | None = None
    amount: str | None = None
    payment_method: str | None = None
    bank_or_provider: str | None = None
    transaction_reference: str | None = None
    incident_datetime: str | None = None
    suspicious_identifiers: list[str] = Field(default_factory=list)
    credentials_shared: str | None = None
    actions_taken: str | None = None
    evidence: list[str] = Field(default_factory=list)  # only from stored Agent 2 results / user answers
    confirmed_fields: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    where_to_file: list[str] = Field(default_factory=list)
    status: Literal["draft", "confirmed"] = "draft"
    generated_at: str


class ConversationState(BaseModel):
    """In-memory copy of one `conversations` row. Loaded before every message, saved after it."""

    conversation_key: str | None = None  # None = stateless (no user id / conversation id supplied)
    language: str | None = None
    current_action: Action | None = None
    workflow: Literal["incident_collection"] | None = None
    workflow_status: WorkflowStatus = WorkflowStatus.IDLE
    collected: dict[str, FieldValue] = Field(default_factory=dict)
    missing: list[IncidentField] = Field(default_factory=list)
    pending_question: IncidentField | None = None
    question_attempts: int = 0
    last_triage: dict | None = None
    last_investigation: dict | None = None
    complaint_draft: dict | None = None
    closed_workflows: list[dict] = Field(default_factory=list)
    handoff_requested: bool = False
    message_count: int = 0
    # LangGraph milestone: what the conversation is about, kept across messages (deterministic, redacted):
    # organisations, scammer requests, things the user denied/confirmed, evidence seen, last question asked.
    facts: dict = Field(default_factory=dict)
    summary: str | None = None  # compact rolling summary built from `facts` + workflow (never replaces `collected`)

    @property
    def workflow_active(self) -> bool:
        return self.workflow == "incident_collection" and self.workflow_status in (
            WorkflowStatus.COLLECTING,
            WorkflowStatus.AWAITING_REVIEW,
        )


class ResponseDraft(BaseModel):
    """What Gemini must return for a NORMAL_RESPONSE. Python checks it before it is sent."""

    reply: str


LanguageChoice = Literal["auto", "en", "hi", "hinglish", "mr", "ta", "bn"]


class Agent3Input(BaseModel):
    message: str = Field(..., max_length=100_000)
    context: list[ConversationTurn] = Field(default_factory=list, max_length=50)
    user_id: str | None = Field(default=None, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=128)
    message_id: str | None = Field(default=None, max_length=128)
    channel: str = Field(default="whatsapp", max_length=32)
    request_id: str = Field(default="-", max_length=64)
    language: LanguageChoice | None = None  # the user's own choice (language picker); "auto" = follow the messages again


class Agent3Result(BaseModel):
    reply: str
    action: Action
    decision: ActionDecision
    triage: TriageResult | None = None
    investigation: dict | None = None  # compact Agent 2 summary (see agent3_service.summarize_investigation)
    workflow_status: WorkflowStatus = WorkflowStatus.IDLE
    pending_question: IncidentField | None = None
    collected: dict[str, FieldValue] = Field(default_factory=dict)
    missing: list[IncidentField] = Field(default_factory=list)
    complaint: ComplaintDraft | None = None
    response_source: Literal["gemini", "template", "fallback", "duplicate"] = "template"
    persisted: bool = False
    conversation_ref: str | None = None  # hashed conversation key (never the raw user id)
    support_case: dict | None = None  # {"id", "case_ref", "status", "priority", "team_code"} when a case exists
    notes: list[str] = Field(default_factory=list)
    detected_language: str | None = None  # language of this message
    preferred_language: str | None = None  # language of the replies (saved in conversations.language)
    # LangGraph milestone: which graph nodes ran, what the conversation controller decided, and cache use.
    graph_path: list[str] = Field(default_factory=list)
    controller: dict | None = None  # {"route", "run_triage", "run_investigation", "reasons", "new_indicators"}
    cache: str | None = None  # history source: redis_hit | rebuilt | database | disabled | stateless
    # Debug view (POST /api/v1/agent3 only; the user-facing /message endpoint returns just the reply):
    # the full Agent 2 result of this message (risk factors with points, tactics, indicators, every matched report,
    # confidence notes) and the conversation's saved findings that Agent 3 and the support case use.
    investigation_detail: dict | None = None
    saved_findings: dict | None = None
