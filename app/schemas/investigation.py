"""IN SIMPLE WORDS:
Defines the exact shape of Agent 2's input and output: verdict, risk score, evidence, matched reports,
campaigns, warning signs, advice and why each report matched.
FLOW: data -> checked against these shapes -> InvestigationInput / InvestigationResult
WHAT'S INSIDE (technical, in easy words):
- Enums: Verdict (SAFE, SUSPICIOUS, KNOWN_SCAM), RiskLevel (low..critical),
  EscalationLevel (none, advise_caution, recommend_reporting, urgent_assistance),
  MatchType (indicator, keyword, semantic, hybrid, category).
- InvestigationInput {message, triage, context, ...}: what Agent 2 receives.
- Indicator, DetectedTactic, Evidence (one matched record + match_reasons), MatchedReport, MatchedCampaign.
- InvestigationEvidence: everything the investigator found (output of InvestigatorAgent).
- RiskFactor, WarningSign, EscalationRecommendation, RiskAssessment: output of RiskAnalyzerAgent.
- InvestigationResult: the final JSON returned by /investigate.

Typed contracts for Agent 2 (Investigation & Risk).

InvestigationInput -> Investigator -> InvestigationEvidence -> Risk Analyzer -> RiskAssessment -> InvestigationResult

Like Agent 1's schemas, these are independent of FastAPI so they can become LangGraph state.
Risk score (how dangerous the message looks, 0-100) and confidence (how sure we are, 0-1) are
separate on purpose: strong warning signs with no supporting intelligence = high risk, moderate confidence.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.intelligence import (
    Channel,
    IndicatorKind,
    ScamCategory,
    SourceType,
    Tactic,
    VerificationStatus,
)
from app.schemas.triage import ConversationTurn, Language, Signal, TriageResult


class Verdict(str, Enum):
    SAFE = "SAFE"
    SUSPICIOUS = "SUSPICIOUS"
    KNOWN_SCAM = "KNOWN_SCAM"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class EscalationLevel(str, Enum):
    NONE = "none"
    ADVISE_CAUTION = "advise_caution"
    RECOMMEND_REPORTING = "recommend_reporting"
    URGENT_ASSISTANCE = "urgent_assistance"  # user may already be harmed: Agent 3 urgent flow


class MatchType(str, Enum):
    INDICATOR = "indicator"  # exact URL / domain / phone / UPI ID match
    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"  # found by both keyword and semantic search
    CATEGORY = "category"  # same scam category + shared tactics only: describes the TYPE of scam, weak signal


# ---------------------------------------------------------------- input


class InvestigationInput(BaseModel):
    """Everything Agent 2 receives. `language` and `signals` default to Agent 1's values."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., max_length=100_000)
    triage: TriageResult
    context: list[ConversationTurn] = Field(default_factory=list, max_length=50)
    language: Language | None = None
    signals: list[Signal] | None = None
    request_id: str = Field(default="-", max_length=64)

    @property
    def effective_language(self) -> Language:
        return self.language or self.triage.language

    @property
    def effective_signals(self) -> list[Signal]:
        return self.signals if self.signals is not None else list(self.triage.signals)


# ---------------------------------------------------------------- evidence


class Indicator(BaseModel):
    kind: IndicatorKind
    value: str = Field(..., max_length=300)  # as shown to users (URLs/handles are evidence, not user PII)
    normalized: str = Field(..., max_length=300)
    risk_notes: list[str] = Field(default_factory=list)  # e.g. "link shortener", "lookalike of sbi"
    is_official: bool = False  # matches a known official domain / helpline


class DetectedTactic(BaseModel):
    tactic: Tactic
    source: Literal["rules", "model"]
    evidence: str = Field(default="", max_length=200)  # masked excerpt


class Evidence(BaseModel):
    """One piece of retrieved intelligence. Never invented: every item comes from the database."""

    record_type: Literal["intel_record", "user_observation"]
    record_id: int
    title: str = Field(default="", max_length=300)
    snippet: str = Field(default="", max_length=500)
    source_name: str = Field(default="", max_length=120)
    source_type: SourceType
    verification_status: VerificationStatus
    reliability: float = Field(..., ge=0, le=1)
    url: str | None = Field(default=None, max_length=1000)
    published_at: datetime | None = None
    collected_at: datetime | None = None
    age_days: int | None = None
    freshness: float = Field(..., ge=0, le=1)  # 1 = fresh, decays with age
    scam_category: ScamCategory = ScamCategory.UNKNOWN
    match_type: MatchType
    similarity: float | None = Field(default=None, ge=-1, le=1)
    keyword_score: float | None = None
    matched_indicators: list[str] = Field(default_factory=list)
    relevance: float = Field(..., ge=0, le=1)  # combined ranking score
    match_reasons: list[str] = Field(default_factory=list)  # why it matched (signals and their values)


class MatchedReport(BaseModel):
    """A matched official advisory or news report (subset of Evidence, for Agent 3 and users)."""

    record_id: int
    title: str
    source_name: str
    verification_status: VerificationStatus
    url: str | None = None
    published_at: datetime | None = None
    similarity: float | None = None
    match_type: MatchType


class MatchedCampaign(BaseModel):
    campaign_id: int
    label: str
    scam_category: ScamCategory
    status: Literal["emerging", "active", "declining", "unverified"]
    officially_corroborated: bool
    first_observed: datetime | None = None
    last_observed: datetime | None = None
    distinct_observations: int = 0
    distinct_submitters: int = 0
    languages: list[str] = Field(default_factory=list)
    similarity: float | None = None
    match_reason: str = Field(default="", max_length=200)


class SourceReference(BaseModel):
    title: str
    publisher: str
    url: str | None = None
    published_at: datetime | None = None
    verification_status: VerificationStatus


class InvestigationEvidence(BaseModel):
    """Investigator output, input to the Risk Analyzer."""

    message_excerpt: str = Field(default="", max_length=500)  # masked
    language: Language
    indicators: list[Indicator] = Field(default_factory=list)
    tactics: list[DetectedTactic] = Field(default_factory=list)
    candidate_categories: list[ScamCategory] = Field(default_factory=list)
    channels: list[Channel] = Field(default_factory=list)
    impersonated_entity: str | None = Field(default=None, max_length=80)
    model_says_legitimate: bool | None = None
    model_summary: str | None = Field(default=None, max_length=300)
    evidence: list[Evidence] = Field(default_factory=list)
    campaigns: list[MatchedCampaign] = Field(default_factory=list)
    searched_database: bool = False
    semantic_search_used: bool = False
    intelligence_records_available: int = 0
    used_gemini: bool = False
    limitations: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- risk


class RiskFactor(BaseModel):
    code: str = Field(..., max_length=64)
    label: str = Field(..., max_length=200)
    points: int  # positive raises risk, negative lowers it
    group: Literal["content", "pattern", "indicator", "intelligence", "campaign", "user_situation", "mitigating"]


class WarningSign(BaseModel):
    code: str
    label: str = Field(..., max_length=200)
    severity: Literal["low", "medium", "high", "critical"]


class EscalationRecommendation(BaseModel):
    level: EscalationLevel
    route_to_agent_3_urgent: bool
    report_to: list[str] = Field(default_factory=list)  # official channels only
    reasons: list[str] = Field(default_factory=list)


class RiskAssessment(BaseModel):
    """Risk Analyzer output. Every number is explained by `factors`."""

    verdict: Verdict
    scam_category: ScamCategory
    risk_score: int = Field(..., ge=0, le=100)
    risk_level: RiskLevel
    confidence: float = Field(..., ge=0, le=1)
    factors: list[RiskFactor] = Field(default_factory=list)
    confidence_notes: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    warning_signs: list[WarningSign] = Field(default_factory=list)
    explanation: str = Field(..., max_length=1500)
    recommended_actions: list[str] = Field(default_factory=list)
    escalation: EscalationRecommendation


# ---------------------------------------------------------------- final output


class TriageSnapshot(BaseModel):
    intent: str
    urgency: str
    language: Language
    signals: list[Signal]
    route: str


class InvestigationResult(BaseModel):
    """Validated Agent 2 output, ready for Agent 3 and future LangGraph state."""

    request_id: str
    verdict: Verdict
    scam_category: ScamCategory
    risk_score: int = Field(..., ge=0, le=100)
    risk_level: RiskLevel
    confidence: float = Field(..., ge=0, le=1)
    warning_signs: list[WarningSign]
    evidence: list[Evidence]
    matched_reports: list[MatchedReport]
    matched_campaigns: list[MatchedCampaign]
    sources: list[SourceReference]
    indicators: list[Indicator]
    tactics: list[DetectedTactic]
    explanation: str
    recommended_actions: list[str]
    escalation: EscalationRecommendation
    limitations: list[str]
    risk_factors: list[RiskFactor]
    confidence_notes: list[str]
    contradictions: list[str]
    language: Language
    triage: TriageSnapshot
    analysis_method: Literal["hybrid", "deterministic_fallback"]
    duration_ms: int = 0
