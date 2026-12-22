"""IN SIMPLE WORDS:
Defines the exact shapes used by human support: case status (NEW / IN_PROGRESS / RESOLVED), priority,
industry, and the request/response bodies of the support APIs (case list, case details, claim, assign,
status, priority, notes, incident updates, overview).
FLOW: API request JSON -> validated here -> support services -> response models defined here
WHAT'S INSIDE (technical, in easy words):
- CaseStatus: NEW, IN_PROGRESS, RESOLVED. ALLOWED_TRANSITIONS: which status changes the backend accepts.
- CasePriority: critical, high, medium, low (+ PRIORITY_RANK for queue order: critical first).
- Industry: banking_finance, telecom_internet, utilities, jobs_employment, government_services, ecommerce_delivery,
  investment_crypto, social_media_messaging, general.
- CaseSummary / CaseDetail / CaseListPage / NoteOut / EventOut / TeamOut / OverviewOut: API responses.
- AssignRequest / ClaimRequest / PriorityUpdate / StatusUpdate / NoteCreate / IncidentUpdate: API request bodies.
Used by app/routes/support.py, app/services/support_case_service.py and app/services/case_routing_service.py."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class CaseStatus(str, Enum):
    NEW = "NEW"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"


# Backend-enforced transitions. RESOLVED -> IN_PROGRESS is a reopen.
ALLOWED_TRANSITIONS: dict[CaseStatus, set[CaseStatus]] = {
    CaseStatus.NEW: {CaseStatus.IN_PROGRESS},
    CaseStatus.IN_PROGRESS: {CaseStatus.RESOLVED, CaseStatus.NEW},
    CaseStatus.RESOLVED: {CaseStatus.IN_PROGRESS},
}


class CasePriority(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


PRIORITY_RANK = {CasePriority.CRITICAL: 0, CasePriority.HIGH: 1, CasePriority.MEDIUM: 2, CasePriority.LOW: 3}


class Industry(str, Enum):
    BANKING_FINANCE = "banking_finance"
    TELECOM_INTERNET = "telecom_internet"
    UTILITIES = "utilities"
    JOBS_EMPLOYMENT = "jobs_employment"
    GOVERNMENT_SERVICES = "government_services"
    ECOMMERCE_DELIVERY = "ecommerce_delivery"
    INVESTMENT_CRYPTO = "investment_crypto"
    SOCIAL_MEDIA_MESSAGING = "social_media_messaging"
    GENERAL = "general"


# ---------------------------------------------------------------- responses


class TeamOut(BaseModel):
    code: str
    name: str
    industry: str
    categories: list[str]
    is_demo: bool
    active: bool
    open_cases: int = 0


class AgentOut(BaseModel):
    handle: str
    display_name: str
    team_code: str | None
    role: str
    is_demo: bool


class CaseSummary(BaseModel):
    id: int
    case_ref: str
    status: CaseStatus
    priority: CasePriority
    escalation_reason: str
    source: str
    scam_category: str
    industry: str
    team_code: str | None
    assigned_agent: str | None
    verdict: str | None
    risk_score: int | None
    panic_mode: bool
    is_demo: bool = False  # created by the demo seed command (Milestone 3)
    created_at: datetime
    updated_at: datetime


class NoteOut(BaseModel):
    id: int
    author: str
    body: str
    created_at: datetime


class EventOut(BaseModel):
    id: int
    actor: str
    event_type: str
    details: dict
    created_at: datetime


class CaseDetail(CaseSummary):
    conversation_id: int | None
    contact: dict  # what is known about reaching the user (never a raw phone number)
    original_messages: list[dict]
    evidence: dict
    triage: dict | None
    investigation: dict | None
    panic: dict | None
    complaint_draft: dict | None
    routing: dict
    previous_case_id: int | None
    resolution_note: str | None
    first_assigned_at: datetime | None
    resolved_at: datetime | None
    notes: list[NoteOut]
    events: list[EventOut]
    # Milestone 3 (dashboard): links / numbers / UPI ids found in the case's messages (unverified), and
    # non-identifying facts about the conversation (channel, language, counts, workflow).
    indicators: list[dict] = []
    conversation_info: dict | None = None
    # Follow-ups and user notifications (services/case_notifications.py).
    follow_up: dict | None = None
    notifications: list[dict] = []


class MetaOut(BaseModel):
    """Filter options for the dashboard, so the frontend hardcodes no lists."""

    statuses: list[str]
    priorities: list[str]
    industries: list[str]
    categories: list[str]
    incident_fields: list[str]
    transitions: dict[str, list[str]]


class CaseListPage(BaseModel):
    items: list[CaseSummary]
    page: int
    page_size: int
    total: int
    pages: int


class ConversationMessageOut(BaseModel):
    id: int
    role: str
    text: str
    action: str | None
    created_at: datetime


class ConversationOut(BaseModel):
    case_id: int
    conversation_id: int | None
    messages: list[ConversationMessageOut]
    page: int
    page_size: int
    total: int


class OverviewOut(BaseModel):
    total_cases: int
    by_status: dict[str, int]
    by_priority_open: dict[str, int]
    by_industry_open: dict[str, int]
    by_team_open: dict[str, int]
    unassigned_open: int
    panic_mode_open: int
    oldest_open_case_age_hours: float | None
    resolved_last_7_days: int
    generated_at: datetime


# ---------------------------------------------------------------- requests


class AssignRequest(BaseModel):
    agent_handle: str | None = Field(default=None, max_length=64)  # None = unassign
    team_code: str | None = Field(default=None, max_length=64)  # move to another team
    reason: str = Field(default="", max_length=300)


class PriorityUpdate(BaseModel):
    priority: CasePriority
    reason: str = Field(..., min_length=3, max_length=300)


class StatusUpdate(BaseModel):
    status: CaseStatus
    note: str = Field(default="", max_length=2000)  # required (>= 5 chars) when resolving


class NoteCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)


class UserReply(BaseModel):
    """A message from the support team TO THE USER (unlike notes, which stay internal)."""

    message: str = Field(..., min_length=2, max_length=1500)


class IncidentUpdate(BaseModel):
    """Support-agent corrections. Only the provided fields change; every change is audited."""

    amount_lost: str | None = Field(default=None, max_length=100)
    payment_method: str | None = Field(default=None, max_length=120)
    bank_or_provider: str | None = Field(default=None, max_length=120)
    transaction_reference: str | None = Field(default=None, max_length=64)
    incident_datetime: str | None = Field(default=None, max_length=120)
    incident_description: str | None = Field(default=None, max_length=1500)
    suspicious_identifiers: str | None = Field(default=None, max_length=500)
    credentials_shared: str | None = Field(default=None, max_length=120)
    recovery_steps_taken: str | None = Field(default=None, max_length=500)
    scam_category: str | None = Field(default=None, max_length=40)
    industry: Industry | None = None
    reroute: bool = False  # re-run routing after changing industry / category
