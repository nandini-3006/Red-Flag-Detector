"""IN SIMPLE WORDS:
The shared word lists for scams (categories like 'digital_arrest', tricks like 'asks for OTP', channels
like 'SMS') and the exact answer format Gemini must use when it reads a report or a message.
FLOW: used by collectors, extraction, search and Agent 2 -> everyone uses the same names
WHAT'S INSIDE (technical, in easy words):
- Enums: ScamCategory (digital arrest, KYC, job, investment, ...), Channel (sms, whatsapp, call ...),
  Tactic (urgency, otp_request, threat ...), IndicatorKind (url, domain, phone, upi ...),
  SourceType (official, news ...), VerificationStatus.
- IntelExtraction: the JSON shape Gemini must fill for each advisory (is_fraud_related, relevance_reason,
  scam_category, modus_operandi, impersonated_entities, tactics, warning_signs, URLs, phones, recommendations).
- MessageAnalysis: the JSON shape Gemini fills when Agent 2 analyses a user message.
- ObservationReceipt: answer of POST /observations (stored?, duplicate?, ids, category, message).

Shared scam-intelligence vocabulary and the structured outputs Gemini is asked to return.

The enums are used by the collectors, the extraction step, campaign tracking and Agent 2, so every
component speaks the same categories. Gemini output models carry no length constraints in their
JSON schema (the API's schema support is limited); Python bounds the values after validation.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, field_validator


class ScamCategory(str, Enum):
    PHISHING_LINK = "phishing_link"
    KYC_UPDATE = "kyc_update"
    OTP_CREDENTIAL_THEFT = "otp_credential_theft"
    UPI_PAYMENT_FRAUD = "upi_payment_fraud"
    QR_CODE_SCAM = "qr_code_scam"
    REMOTE_ACCESS_SCAM = "remote_access_scam"
    MALICIOUS_APP = "malicious_app"
    BANK_IMPERSONATION = "bank_impersonation"
    GOVERNMENT_IMPERSONATION = "government_impersonation"
    EXECUTIVE_IMPERSONATION = "executive_impersonation"  # "boss"/CEO scam: fake senior executive asks staff to pay
    DIGITAL_ARREST = "digital_arrest"
    COURIER_CUSTOMS = "courier_customs"
    UTILITY_BILL = "utility_bill"
    FAKE_CUSTOMER_CARE = "fake_customer_care"
    JOB_TASK_SCAM = "job_task_scam"
    INVESTMENT_TRADING_SCAM = "investment_trading_scam"
    LOAN_APP_SCAM = "loan_app_scam"
    LOTTERY_PRIZE = "lottery_prize"
    REFUND_SCAM = "refund_scam"
    SEXTORTION = "sextortion"
    ROMANCE_MATRIMONY = "romance_matrimony"
    MARKETPLACE_SCAM = "marketplace_scam"
    SIM_SWAP = "sim_swap"
    CRYPTO_SCAM = "crypto_scam"
    OTHER = "other"
    UNKNOWN = "unknown"


class Channel(str, Enum):
    SMS = "sms"
    WHATSAPP = "whatsapp"
    PHONE_CALL = "phone_call"
    EMAIL = "email"
    LINK_WEBSITE = "link_website"
    UPI = "upi"
    QR_CODE = "qr_code"
    SOCIAL_MEDIA = "social_media"
    MOBILE_APP = "mobile_app"
    OTHER = "other"


class Tactic(str, Enum):
    URGENCY = "urgency"
    THREAT_LEGAL = "threat_legal"
    THREAT_DISCONNECTION = "threat_disconnection"
    ACCOUNT_SUSPENSION = "account_suspension"
    IMPERSONATION_BANK = "impersonation_bank"
    IMPERSONATION_GOVERNMENT = "impersonation_government"
    IMPERSONATION_COMPANY = "impersonation_company"
    CREDENTIAL_REQUEST = "credential_request"
    PERSONAL_INFO_REQUEST = "personal_info_request"
    PAYMENT_REQUEST = "payment_request"
    REFUND_MANIPULATION = "refund_manipulation"
    COLLECT_REQUEST_PIN = "collect_request_pin"
    QR_CODE_PAYMENT = "qr_code_payment"
    REMOTE_ACCESS_APP = "remote_access_app"
    MALICIOUS_APP_DOWNLOAD = "malicious_app_download"
    SUSPICIOUS_LINK = "suspicious_link"
    PRIZE_REWARD = "prize_reward"
    UNREALISTIC_RETURNS = "unrealistic_returns"
    JOB_OFFER = "job_offer"
    SECRECY_ISOLATION = "secrecy_isolation"
    FAKE_CUSTOMER_CARE = "fake_customer_care"


class IndicatorKind(str, Enum):
    URL = "url"
    DOMAIN = "domain"
    PHONE = "phone"
    UPI_ID = "upi_id"
    EMAIL = "email"
    APP = "app"


class SourceType(str, Enum):
    REGULATOR = "regulator"  # RBI
    GOVERNMENT_CERT = "government_cert"  # CERT-In
    LAW_ENFORCEMENT = "law_enforcement"  # I4C / MHA
    GOVERNMENT_PRESS = "government_press"  # PIB releases (as listed by I4C)
    REPUTABLE_NEWS = "reputable_news"
    USER_REPORT = "user_report"


class VerificationStatus(str, Enum):
    OFFICIAL = "official"  # published by a government / regulator source
    REPUTABLE_NEWS = "reputable_news"  # published by an established security news outlet
    USER_REPORTED = "user_reported"  # voluntarily submitted by a user; not verified


def _clip_list(values: list[str], max_items: int, max_len: int) -> list[str]:
    out: list[str] = []
    for v in values:
        v = " ".join(str(v).split())[:max_len]
        if v and v not in out:
            out.append(v)
        if len(out) >= max_items:
            break
    return out


class IntelExtraction(BaseModel):
    """Gemini's structured reading of ONE collected public report. Indicators are re-checked in
    Python against the source text; anything not literally present is discarded."""

    is_fraud_related: bool
    relevance_reason: str  # one short sentence: why it is (not) about a scam affecting people
    scam_category: ScamCategory
    scam_type: str
    modus_operandi: str  # how the scammers operate, as described in the report
    impersonated_entities: list[str]  # organisations / roles the scammers pretend to be
    channels: list[Channel]
    target_population: list[str]
    tactics: list[Tactic]
    warning_signs: list[str]
    mentioned_urls: list[str]
    mentioned_phone_numbers: list[str]
    other_indicators: list[str]
    recommendations: list[str]
    summary: str

    @field_validator("scam_type")
    @classmethod
    def _short_type(cls, v: str) -> str:
        return " ".join(v.split())[:80]

    @field_validator("summary")
    @classmethod
    def _short_summary(cls, v: str) -> str:
        return " ".join(v.split())[:500]

    @field_validator("relevance_reason")
    @classmethod
    def _short_reason(cls, v: str) -> str:
        return " ".join(v.split())[:200]

    @field_validator("modus_operandi")
    @classmethod
    def _short_method(cls, v: str) -> str:
        return " ".join(v.split())[:600]

    @field_validator("impersonated_entities")
    @classmethod
    def _entities(cls, v: list[str]) -> list[str]:
        return _clip_list(v, 6, 80)

    @field_validator("target_population")
    @classmethod
    def _targets(cls, v: list[str]) -> list[str]:
        return _clip_list(v, 6, 80)

    @field_validator("warning_signs", "recommendations")
    @classmethod
    def _signs(cls, v: list[str]) -> list[str]:
        return _clip_list(v, 8, 200)

    @field_validator("mentioned_urls", "mentioned_phone_numbers", "other_indicators")
    @classmethod
    def _indicators(cls, v: list[str]) -> list[str]:
        return _clip_list(v, 25, 300)

    @field_validator("channels", "tactics")
    @classmethod
    def _dedupe_enums(cls, v: list) -> list:
        return list(dict.fromkeys(v))


class MessageAnalysis(BaseModel):
    """Gemini's contextual reading of the user's message for Agent 2. It may suggest a category and
    tactics; it cannot add indicators, evidence or a verdict — Python decides those."""

    scam_category: ScamCategory
    tactics: list[Tactic]
    impersonated_entity: str
    appears_legitimate: bool
    legitimacy_reason: str
    summary: str

    @field_validator("impersonated_entity")
    @classmethod
    def _entity(cls, v: str) -> str:
        return " ".join(v.split())[:80]

    @field_validator("legitimacy_reason", "summary")
    @classmethod
    def _short(cls, v: str) -> str:
        return " ".join(v.split())[:300]

    @field_validator("tactics")
    @classmethod
    def _dedupe(cls, v: list[Tactic]) -> list[Tactic]:
        return list(dict.fromkeys(v))


class ObservationReceipt(BaseModel):
    """Returned to the caller of the observation service. Contains no personal data."""

    stored: bool
    duplicate: bool = False
    observation_id: int | None = None
    campaign_id: int | None = None
    scam_category: ScamCategory = ScamCategory.UNKNOWN
    # Milestone 2: a stored observation is always an unverified lead, never confirmation of a scam.
    verification_status: str = "user_reported"
    verified: bool = False
    industry: str | None = None
    impersonated_entities: list[str] = Field(default_factory=list)
    indicators_count: int = 0
    message: str = Field(default="", max_length=300)
