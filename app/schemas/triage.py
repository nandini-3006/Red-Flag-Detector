"""IN SIMPLE WORDS:
Defines the exact shape of Agent 1's input and output (message types, urgency levels, signals), so
every part of the code and Gemini agree on the same fields.
FLOW: data in -> checked against these shapes -> TriageInput / TriageResult
WHAT'S INSIDE (technical, in easy words):
- Enums: Intent (verify, recover, learn, chitchat, grounded, unclear), Urgency (normal, high, critical),
  Route (agent_2_investigation, agent_3_urgent, info_response, trusted_info_response, chitchat_response,
  clarification), Language (English, Hindi, Hinglish, Tamil, ... Unknown),
  Signal (financial_loss, otp_disclosed, upi_pin_disclosed, remote_access_installed, suspicious_link_clicked,
  hypothetical, negated_emergency, prompt_injection_suspected, ...).
- CRITICAL_SIGNALS / HIGH_SIGNALS / EMERGENCY_SIGNALS: which signals make a message urgent.
- TriageInput {message, context, request_id}: what Agent 1 receives.
- GeminiTriageOutput: the JSON shape Gemini must answer with.
- TriageResult: what Agent 1 returns (intent, language, urgency, signals, route, confidence, reason, classifier ...).

Typed contracts for Agent 1 (Triage). Designed to become part of a shared LangGraph state."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Intent(str, Enum):
    VERIFY = "verify"
    RECOVER = "recover"
    LEARN = "learn"
    CHITCHAT = "chitchat"
    GROUNDED = "grounded"
    UNCLEAR = "unclear"


class Urgency(str, Enum):
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


class Route(str, Enum):
    AGENT_2_INVESTIGATION = "agent_2_investigation"
    AGENT_3_URGENT = "agent_3_urgent"
    INFO_RESPONSE = "info_response"
    TRUSTED_INFO_RESPONSE = "trusted_info_response"
    CHITCHAT_RESPONSE = "chitchat_response"
    CLARIFICATION = "clarification"


class Language(str, Enum):
    ENGLISH = "English"
    HINDI = "Hindi"
    HINGLISH = "Hinglish"
    TAMIL = "Tamil"
    BENGALI = "Bengali"
    MARATHI = "Marathi"
    TELUGU = "Telugu"
    GUJARATI = "Gujarati"
    PUNJABI = "Punjabi"
    KANNADA = "Kannada"
    MALAYALAM = "Malayalam"
    ODIA = "Odia"
    MIXED = "Mixed"
    OTHER = "Other"
    UNKNOWN = "Unknown"


class Signal(str, Enum):
    # Critical: completed loss or active compromise
    FINANCIAL_LOSS = "financial_loss"
    UNAUTHORIZED_TRANSACTION = "unauthorized_transaction"
    OTP_DISCLOSED = "otp_disclosed"
    UPI_PIN_DISCLOSED = "upi_pin_disclosed"
    CARD_COMPROMISED = "card_compromised"
    BANKING_CREDENTIALS_DISCLOSED = "banking_credentials_disclosed"
    REMOTE_ACCESS_INSTALLED = "remote_access_installed"
    ACCOUNT_COMPROMISED = "account_compromised"
    # High: exposure without confirmed loss
    ACCOUNT_COMPROMISE_SUSPECTED = "account_compromise_suspected"
    CREDENTIALS_DISCLOSED = "credentials_disclosed"
    PERSONAL_DETAILS_SHARED = "personal_details_shared"
    SUSPICIOUS_LINK_CLICKED = "suspicious_link_clicked"
    COERCED_PAYMENT_ATTEMPT = "coerced_payment_attempt"
    # Informational (no urgency on their own)
    SUSPICIOUS_CONTENT = "suspicious_content"
    HYPOTHETICAL = "hypothetical"
    NEGATED_EMERGENCY = "negated_emergency"
    CONTINUING_EMERGENCY = "continuing_emergency"
    CORRECTION = "correction"
    LANGUAGE_SWITCH = "language_switch"
    PROMPT_INJECTION_SUSPECTED = "prompt_injection_suspected"


CRITICAL_SIGNALS: frozenset[Signal] = frozenset(
    {
        Signal.FINANCIAL_LOSS,
        Signal.UNAUTHORIZED_TRANSACTION,
        Signal.OTP_DISCLOSED,
        Signal.UPI_PIN_DISCLOSED,
        Signal.CARD_COMPROMISED,
        Signal.BANKING_CREDENTIALS_DISCLOSED,
        Signal.REMOTE_ACCESS_INSTALLED,
        Signal.ACCOUNT_COMPROMISED,
    }
)
HIGH_SIGNALS: frozenset[Signal] = frozenset(
    {
        Signal.ACCOUNT_COMPROMISE_SUSPECTED,
        Signal.CREDENTIALS_DISCLOSED,
        Signal.PERSONAL_DETAILS_SHARED,
        Signal.SUSPICIOUS_LINK_CLICKED,
        Signal.COERCED_PAYMENT_ATTEMPT,
    }
)
EMERGENCY_SIGNALS: frozenset[Signal] = CRITICAL_SIGNALS | HIGH_SIGNALS


class ConversationTurn(BaseModel):
    """One previous turn. Only supplied by the caller; never invented."""

    model_config = ConfigDict(extra="ignore")

    role: Literal["user", "assistant"]
    text: str = Field(..., max_length=5000)


class TriageInput(BaseModel):
    """Typed input state for Agent 1. Independent of FastAPI request objects."""

    message: str = Field(..., max_length=100_000)
    context: list[ConversationTurn] = Field(default_factory=list, max_length=50)
    request_id: str = Field(default="-", max_length=64)


class GeminiTriageOutput(BaseModel):
    """What Gemini is asked to return. Python validates and post-processes it; it is never shown to users."""

    intent: Intent
    language: Language
    confidence: float
    reported_signals: list[Signal]
    is_hypothetical_or_educational: bool
    is_ambiguous: bool
    reason: str


class TriageResult(BaseModel):
    """Validated Agent 1 output passed to the orchestrator (and later to Agents 2 and 3)."""

    model_config = ConfigDict(use_enum_values=False)

    intent: Intent
    language: Language
    urgency: Urgency
    requires_investigation: bool
    requires_urgent_action: bool
    requires_clarification: bool
    confidence: float = Field(..., ge=0.0, le=1.0)
    reason: str = Field(..., max_length=300)
    signals: list[Signal] = Field(default_factory=list)
    route: Route
    classifier: Literal["hybrid", "deterministic_fallback"]
    fallback_reason: str | None = Field(default=None, max_length=64)
    input_truncated: bool = False
