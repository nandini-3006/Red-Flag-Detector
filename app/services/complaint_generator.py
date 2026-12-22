"""IN SIMPLE WORDS:
Builds the cyber-fraud complaint draft from the details the user gave in Panic Mode, and formats it as a
WhatsApp message the user can review. Every line comes from the user's own answers, Agent 1's signals or
stored Agent 2 evidence; anything not given is listed as missing, never guessed.
FLOW: collected answers + earlier Agent 2 result -> ComplaintDraft (confirmed vs missing) -> readable text
WHAT'S INSIDE (technical, in easy words):
- build_complaint(collected, last_investigation, received_at) -> ComplaintDraft
  Fills description, amount, payment method, bank, UTR, date/time, scammer identifiers, credentials shared,
  actions taken and evidence (official reports Agent 2 matched earlier in this chat; category-only matches are
  left out because they are background, not evidence about this incident). Splits fields into
  confirmed_fields and missing_fields.
- render_complaint(draft, lang) -> str: the draft as text, with 'Not provided' for missing details.
Used by agents/incident_collector.py when all questions are answered (and after each CHANGE)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.schemas.agent3 import ComplaintDraft, FieldValue, IncidentField
from app.services.agent3_messages import FIELD_LABELS
from app.services.indic_texts import COMPLAINT

_IST = timezone(timedelta(hours=5, minutes=30))

_NOT_PROVIDED = {"en": "Not provided", "hinglish": "Nahi diya gaya", "hi": "नहीं दिया गया"}
_TITLE = {
    "en": "📝 *Complaint draft (cyber fraud)*",
    "hinglish": "📝 *Complaint draft (cyber fraud)*",
    "hi": "📝 *शिकायत ड्राफ्ट (साइबर धोखाधड़ी)*",
}
_EVIDENCE = {"en": "Evidence", "hinglish": "Saboot (evidence)", "hi": "साक्ष्य"}
_MISSING = {"en": "Still missing", "hinglish": "Abhi bhi missing", "hi": "अभी भी बाकी"}
_RECEIVED = {
    "en": "Reported to Red Flag Detector on",
    "hinglish": "Red Flag Detector ko report kiya",
    "hi": "Red Flag Detector को बताया गया",
}
for _table, _key in ((_NOT_PROVIDED, "not_provided"), (_TITLE, "title"), (_EVIDENCE, "evidence"), (_MISSING, "missing"),
                     (_RECEIVED, "received")):
    _table.update(COMPLAINT[_key])
# Stored values stay as they are (English, the same for every language); only these plain words are shown translated.
_SHOWN = {
    "Yes": {"hinglish": "Haan", "hi": "हाँ", "mr": "होय", "ta": "ஆம்", "bn": "হ্যাঁ"},
    "No": {"hinglish": "Nahi", "hi": "नहीं", "mr": "नाही", "ta": "இல்லை", "bn": "না"},
    "None yet": {"hinglish": "Abhi tak kuch nahi", "hi": "अभी तक कुछ नहीं", "mr": "अजून काही नाही", "ta": "இதுவரை எதுவும் இல்லை", "bn": "এখনও কিছু না"},
    "none": {"hinglish": "Koi paisa nahi gaya", "hi": "कोई पैसा नहीं गया", "mr": "पैसे गेले नाहीत", "ta": "பணம் எதுவும் போகவில்லை", "bn": "কোনো টাকা যায়নি"},
}


def _shown(value: str, lang: str) -> str:
    word, bracket, rest = value.partition(" (")
    return _SHOWN.get(word, {}).get(lang, word) + bracket + rest


_FILE_AT = ["Your bank's official customer care"]


def _value(collected: dict[str, FieldValue], field: IncidentField) -> str | None:
    fv = collected.get(field.value)
    if fv is None or fv.status != "provided" or not fv.value:
        return None
    return fv.value


def build_complaint(
    collected: dict[str, FieldValue],
    last_investigation: dict | None,
    received_at: datetime | None = None,
) -> ComplaintDraft:
    received = (received_at or datetime.now(timezone.utc)).astimezone(_IST)
    confirmed: list[str] = []
    missing: list[str] = []
    for field in IncidentField:
        fv = collected.get(field.value)
        if fv is not None and fv.status == "not_applicable":
            continue
        (confirmed if _value(collected, field) else missing).append(field.value)

    identifiers_raw = _value(collected, IncidentField.SUSPICIOUS_IDENTIFIERS)
    identifiers = [x.strip() for x in identifiers_raw.split(";") if x.strip()] if identifiers_raw else []

    evidence: list[str] = []
    if last_investigation:
        for report in (last_investigation.get("matched_reports") or [])[:3]:
            title = (report.get("title") or "").strip()
            if not title or report.get("match_type") == "category":
                continue  # a "same scam category" match is background, not evidence about this incident
            line = f"{title[:150]} ({report.get('source_name') or 'official source'}"
            if report.get("published_at"):
                line += f", {str(report['published_at'])[:10]}"
            line += ")"
            if report.get("url"):
                line += f" {report['url']}"
            evidence.append(line)
        verdict = last_investigation.get("verdict")
        if verdict in ("KNOWN_SCAM", "SUSPICIOUS"):
            evidence.insert(
                0,
                f"Red Flag Detector check of the message: {verdict} "
                f"(risk {last_investigation.get('risk_score')}/100, category {last_investigation.get('scam_category')})",
            )

    amount = _value(collected, IncidentField.AMOUNT_LOST)
    return ComplaintDraft(
        title=f"Cyber fraud complaint{f' - amount involved {amount}' if amount and amount.lower() != 'none' else ''}",
        incident_description=_value(collected, IncidentField.INCIDENT_DESCRIPTION),
        amount=amount,
        payment_method=_value(collected, IncidentField.PAYMENT_METHOD),
        bank_or_provider=_value(collected, IncidentField.BANK_OR_PROVIDER),
        transaction_reference=_value(collected, IncidentField.TRANSACTION_REFERENCE),
        incident_datetime=_value(collected, IncidentField.INCIDENT_DATETIME),
        suspicious_identifiers=identifiers,
        credentials_shared=_value(collected, IncidentField.CREDENTIALS_SHARED),
        actions_taken=_value(collected, IncidentField.RECOVERY_STEPS_TAKEN),
        evidence=evidence,
        confirmed_fields=confirmed,
        missing_fields=missing,
        where_to_file=list(_FILE_AT),
        status="draft",
        generated_at=received.strftime("%d %b %Y, %I:%M %p IST"),
    )


def render_complaint(draft: ComplaintDraft, lang: str = "en") -> str:
    na = _NOT_PROVIDED.get(lang, _NOT_PROVIDED["en"])

    def label(field: IncidentField) -> str:
        return FIELD_LABELS[field].get(lang) or FIELD_LABELS[field]["en"]

    rows: list[tuple[IncidentField, str | None]] = [
        (IncidentField.INCIDENT_DESCRIPTION, draft.incident_description),
        (IncidentField.AMOUNT_LOST, draft.amount),
        (IncidentField.PAYMENT_METHOD, draft.payment_method),
        (IncidentField.BANK_OR_PROVIDER, draft.bank_or_provider),
        (IncidentField.TRANSACTION_REFERENCE, draft.transaction_reference),
        (IncidentField.INCIDENT_DATETIME, draft.incident_datetime),
        (IncidentField.SUSPICIOUS_IDENTIFIERS, ", ".join(draft.suspicious_identifiers) or None),
        (IncidentField.CREDENTIALS_SHARED, draft.credentials_shared),
        (IncidentField.RECOVERY_STEPS_TAKEN, draft.actions_taken),
    ]
    lines = [_TITLE.get(lang, _TITLE["en"])]
    for field, value in rows:
        if field.value not in draft.confirmed_fields and field.value not in draft.missing_fields:
            continue  # not applicable (e.g. no transaction because no money was lost)
        lines.append(f"• *{label(field)}:* {_shown(value, lang) if value else na}")
    if draft.evidence:
        lines.append(f"• *{_EVIDENCE.get(lang, _EVIDENCE['en'])}:*")
        lines.extend(f"   - {e}" for e in draft.evidence)
    lines.append(f"• {_RECEIVED.get(lang, _RECEIVED['en'])}: {draft.generated_at}")
    if draft.missing_fields:
        names = ", ".join(label(IncidentField(f)) for f in draft.missing_fields)
        lines.append(f"_{_MISSING.get(lang, _MISSING['en'])}: {names}_")
    return "\n".join(lines)
