"""IN SIMPLE WORDS:
Fixed rules that answer two questions about a scam: which industry it belongs to (banking, telecom,
utilities, jobs, government, e-commerce, investment, social media) and which real organisations the scammer pretends to be (SBI, TRAI, CBI, Amazon ...).
No AI: the same input always gives the same answer.
FLOW: scam category + text -> category rule -> keyword rules -> Industry
      text -> organisation patterns -> ["State Bank of India", "TRAI"]
WHAT'S INSIDE (technical, in easy words):
- classify_industry(category, text) -> Industry: category map first (e.g. utility_bill -> utilities,
  digital_arrest -> government_services), then keywords in the text, else GENERAL. For "how" categories
  (kyc_update, otp_credential_theft, remote_access_scam) clear telecom / utility wording wins (SIM KYC -> telecom).
- detect_impersonated_entities(text) -> list[str]: organisation names found in the text (pattern list, not AI).
Used by services/support_case_service.py, services/case_routing_service.py, intelligence/observations.py and
intelligence/trend_detector.py."""

from __future__ import annotations

import re

from app.schemas.support import Industry

_F = re.IGNORECASE | re.UNICODE

# ---------------------------------------------------------------- industry

_CATEGORY_INDUSTRY: dict[str, Industry] = {
    "kyc_update": Industry.BANKING_FINANCE,
    "otp_credential_theft": Industry.BANKING_FINANCE,
    "upi_payment_fraud": Industry.BANKING_FINANCE,
    "qr_code_scam": Industry.BANKING_FINANCE,
    "bank_impersonation": Industry.BANKING_FINANCE,
    "loan_app_scam": Industry.BANKING_FINANCE,
    "remote_access_scam": Industry.BANKING_FINANCE,
    "government_impersonation": Industry.GOVERNMENT_SERVICES,
    "digital_arrest": Industry.GOVERNMENT_SERVICES,
    "courier_customs": Industry.GOVERNMENT_SERVICES,
    "utility_bill": Industry.UTILITIES,
    "job_task_scam": Industry.JOBS_EMPLOYMENT,
    "investment_trading_scam": Industry.INVESTMENT_CRYPTO,
    "crypto_scam": Industry.INVESTMENT_CRYPTO,
    "refund_scam": Industry.ECOMMERCE_DELIVERY,
    "marketplace_scam": Industry.ECOMMERCE_DELIVERY,
    "sim_swap": Industry.TELECOM_INTERNET,
    "sextortion": Industry.SOCIAL_MEDIA_MESSAGING,
    "romance_matrimony": Industry.SOCIAL_MEDIA_MESSAGING,
}
# Order matters: the first matching rule wins (more specific industries before banking, which is very common).
_KEYWORD_INDUSTRY: list[tuple[re.Pattern[str], Industry]] = [
    (re.compile(r"electricity|bijli|power (cut|supply)|light bill|\blpg\b|gas connection|water bill|बिजली", _F), Industry.UTILITIES),
    (re.compile(r"\btrai\b|sim (card|block|swap|band)|\bjio\b|airtel|vodafone|\bbsnl\b|broadband|recharge|5g upgrade|mobile number will be", _F), Industry.TELECOM_INTERNET),
    (re.compile(r"part[- ]time|work from home|\bjob\b|salary|hiring|naukri|task (based|job)|youtube like|rate hotels|नौकरी", _F), Industry.JOBS_EMPLOYMENT),
    (re.compile(r"digital arrest|\bcbi\b|police|customs|income tax|\baadhaa?r\b|pan card|e-?challan|traffic challan|court|narcotics|\bncb\b|enforcement directorate|government|सरकार|पुलिस", _F), Industry.GOVERNMENT_SERVICES),
    (re.compile(r"amazon|flipkart|myntra|meesho|\bolx\b|delivery|courier|parcel|order (id|no)|refund|cash on delivery", _F), Industry.ECOMMERCE_DELIVERY),
    (re.compile(r"stock|trading|\bipo\b|crypto|bitcoin|usdt|investment|returns|forex", _F), Industry.INVESTMENT_CRYPTO),
    (re.compile(r"instagram|facebook|whatsapp account|telegram|dating|matrimon|sextortion|video call recorded", _F), Industry.SOCIAL_MEDIA_MESSAGING),
    (re.compile(r"\bbank\b|\bupi\b|\bkyc\b|debit card|credit card|net ?banking|\bloan\b|\bsbi\b|hdfc|icici|axis|kotak|paytm|phonepe|google pay|gpay|बैंक", _F), Industry.BANKING_FINANCE),
]


# Categories that say HOW the scam works, not WHICH sector is impersonated ("update your KYC" may be a bank,
# a SIM card or an electricity connection). For these, clear telecom / utility wording wins over the default.
_GENERIC_CATEGORIES = {"kyc_update", "otp_credential_theft", "remote_access_scam"}
_SECTOR_OVERRIDES = {Industry.TELECOM_INTERNET, Industry.UTILITIES}


def classify_industry(category: str | None, text: str = "") -> Industry:
    if category in _GENERIC_CATEGORIES:
        for pattern, industry in _KEYWORD_INDUSTRY:
            if industry in _SECTOR_OVERRIDES and pattern.search(text or ""):
                return industry
    if category and category in _CATEGORY_INDUSTRY:
        return _CATEGORY_INDUSTRY[category]
    for pattern, industry in _KEYWORD_INDUSTRY:
        if pattern.search(text or ""):
            return industry
    return Industry.GENERAL


# ---------------------------------------------------------------- impersonated organisations

_ENTITIES: list[tuple[str, str]] = [
    (r"\bsbi\b|state bank", "State Bank of India"),
    (r"\bhdfc\b", "HDFC Bank"),
    (r"\bicici\b", "ICICI Bank"),
    (r"\baxis bank\b", "Axis Bank"),
    (r"\bkotak\b", "Kotak Mahindra Bank"),
    (r"\bpnb\b|punjab national", "Punjab National Bank"),
    (r"\brbi\b|reserve bank", "Reserve Bank of India"),
    (r"\bnpci\b", "NPCI"),
    (r"paytm", "Paytm"),
    (r"phone ?pe", "PhonePe"),
    (r"google ?pay|\bgpay\b", "Google Pay"),
    (r"\btrai\b", "TRAI"),
    (r"\bjio\b", "Jio"),
    (r"airtel", "Airtel"),
    (r"\bbsnl\b", "BSNL"),
    (r"\bcbi\b|central bureau of investigation", "CBI"),
    (r"narcotics|\bncb\b", "Narcotics Control Bureau"),
    (r"enforcement directorate|\bed officer", "Enforcement Directorate"),
    (r"income tax", "Income Tax Department"),
    (r"customs", "Customs"),
    (r"cyber (cell|crime)|police", "Police / Cyber Cell"),
    (r"\buidai\b|aadhaa?r", "UIDAI (Aadhaar)"),
    (r"e-?challan|parivahan|traffic police", "Traffic police / Parivahan"),
    (r"electricity (board|office|department)|bijli (vibhag|board)|\bmseb\b|\bmsedcl\b|\bbescom\b|tata power|adani electricity", "Electricity distribution company"),
    (r"amazon", "Amazon"),
    (r"flipkart", "Flipkart"),
    (r"fedex|\bdhl\b|blue ?dart|india post|speed post", "Courier company"),
    (r"whatsapp support|meta support", "WhatsApp / Meta"),
]
_ENTITY_RES = [(re.compile(p, _F), name) for p, name in _ENTITIES]


def detect_impersonated_entities(text: str) -> list[str]:
    found: list[str] = []
    for pattern, name in _ENTITY_RES:
        if pattern.search(text or "") and name not in found:
            found.append(name)
    return found[:6]
