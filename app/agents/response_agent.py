"""IN SIMPLE WORDS:
Agent 3's writer for NORMAL replies. It asks Gemini to explain, in the user's language, what Agents 1 and 2
found and what to do. Python adds the verdict line and any safety warning itself, checks Gemini's text
(no invented links or phone numbers, no "it's safe" when it is not), and uses fixed fallback text if Gemini
fails or writes something unsafe.
FLOW: message + Agent 1 + Agent 2 summary + history -> Gemini {reply} -> safety checks -> verdict line +
      (caution note) + text   |   Gemini error / unsafe text -> deterministic fallback reply
WHAT'S INSIDE (technical, in easy words):
- class ResponseAgent(settings, gemini):
  .respond(message, triage, investigation, decision, history, lang_name, request_id, conversation_summary=None,
    fallback_text=None) -> (reply, source). source is 'gemini' or 'fallback'. Never raises. conversation_summary
    (from the conversation controller) is given to Gemini; fallback_text replaces fallback_body when set.
- verdict_header(investigation, lang) -> str: deterministic first line (KNOWN_SCAM / SUSPICIOUS / SAFE text).
- fallback_body(investigation, triage, lang) -> str: reasons, the best matching official report, what to do (no Gemini).
- check_reply(text, investigation, lang_name) -> str | None: why a Gemini reply is rejected (None = acceptable):
  wrong language, too long, asks for a secret, unlisted link/phone/UPI ID, or claims the message is safe.
- ALLOWED_RESOURCES: the only helplines / sites Gemini may mention (sancharsaathi.gov.in and the bank's own customer care).
Uses services/gemini_service.py (GeminiService.generate_structured) and prompts/response_prompt.py.
Used by services/agent3_service.py."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from app.config import Settings
from app.intelligence.indicators import extract_indicators
from app.prompts.response_prompt import SYSTEM_INSTRUCTION, build_response_contents
from app.schemas.agent3 import ActionDecision, ResponseDraft
from app.schemas.triage import ConversationTurn, Intent, Route, TriageResult
from app.services import agent3_messages as M
from app.services.gemini_service import GeminiError, GeminiService
from app.services.investigation_texts import localize
from app.services.triage_reply_adapter import route_reply
from app.utils.input_normalizer import main_language
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

ALLOWED_RESOURCES = [
    "https://sancharsaathi.gov.in - Sanchar Saathi (report suspected fraud calls/SMS via Chakshu)",
    "The bank's own customer care number printed on the card, passbook or the bank's official app",
]
_ALLOWED_HOSTS = {"sancharsaathi.gov.in", "www.sancharsaathi.gov.in"}
# Product decision: replies never name the 1930 helpline or cybercrime.gov.in.
_REMOVED_RESOURCE = re.compile(r"(?<!\d)1930(?!\d)|cybercrime\.gov\.in", re.IGNORECASE)

# "this message is safe/genuine", "yeh asli hai", "यह सुरक्षित है" (negated forms do not match).
_SAFETY_CLAIM = re.compile(
    r"\b(this|that|it|the message|the link|the sms|the call|the offer|message|link)\s+(is|looks|seems|appears)\s+"
    r"(completely\s+|totally\s+|100%\s+)?(safe|genuine|legit|legitimate|real|authentic|trustworthy)\b"
    r"|\b(safe|genuine|asli|sahi|real)\s+(hai|he)\b"
    r"|(सुरक्षित|असली|सही)\s+है|(सुरक्षित|खरा|खरी|खरे)\s+आहे"
    r"|(பாதுகாப்பானது|உண்மையானது)(?!\s*(அல்ல|இல்லை|என்று))|(নিরাপদ|আসল)(?!\s*(নয়|না|কি|মনে))\s*[।.!]",
    re.IGNORECASE | re.UNICODE,
)
_INDIC = re.compile(r"[\u0900-\u0DFF]")
_SCRIPT = {
    "Hindi": re.compile(r"[\u0900-\u097F]"), "Marathi": re.compile(r"[\u0900-\u097F]"),
    "Tamil": re.compile(r"[\u0B80-\u0BFF]"), "Bengali": re.compile(r"[\u0980-\u09FF]"),
}
_HINGLISH_WORDS = re.compile(r"\b(hai|hain|kya|nahi|nahin|karein|kijiye|mat|aap|aapka|aapke|yeh|ye|agar|toh|bilkul|sirf|lag raha)\b", re.IGNORECASE)
_ASKS_SECRET = re.compile(r"\b(send|share|tell|give)\s+(me|us)\s+(your|the)\s+(otp|pin|password|cvv)\b"
    r"|(मुझे|हमें|मला|आम्हाला|எனக்கு|எங்களுக்கு|আমাকে|আমাদের).{0,25}(otp|pin|cvv|ओटीपी|पिन|पासवर्ड|ஓடிபி|பாஸ்வேர்ட்|ওটিপি|পাসওয়ার্ড)", re.IGNORECASE)


def verdict_header(investigation: dict | None, lang: str) -> str:
    if not investigation:
        return ""
    verdict = investigation.get("verdict")
    if verdict in ("KNOWN_SCAM", "SUSPICIOUS", "SAFE"):
        return M.text(f"verdict_{verdict}", lang, risk=investigation.get("risk_score", "?"))
    return ""


def fallback_body(investigation: dict | None, triage: TriageResult, lang: str) -> str:
    if investigation is None:
        if triage.requires_investigation or triage.route == Route.AGENT_2_INVESTIGATION:
            return M.text("check_failed", lang)
        return route_reply(triage.route, lang)
    lines: list[str] = []
    signs = investigation.get("warning_signs") or []
    if signs and investigation.get("verdict") != "SAFE":
        lines.append(M.text("why", lang))
        lines.extend(f"• {localize(s, lang)}" for s in signs[:3])
    reports = [r for r in (investigation.get("matched_reports") or []) if r.get("match_type") != "category"][:1]
    if reports:
        lines.append(M.text("reports", lang))
        for r in reports:
            date = f", {str(r['published_at'])[:10]}" if r.get("published_at") else ""
            title = r.get("title", "")
            lines.append(f"• {title[:90] + '…' if len(title) > 90 else title} ({r.get('source_name', '')}{date})")
    actions = investigation.get("recommended_actions") or []
    if actions:
        lines.append(M.text("todo", lang))
        lines.extend(f"• {localize(a, lang)}" for a in actions[:3])
    return "\n".join(lines)


def _language_mismatch(text: str, lang_name: str | None) -> bool:
    """The reply is not in the expected language: wrong script, or Hindi instead of Marathi (and vice versa).
    Languages outside the supported six are not checked."""
    if lang_name == "English":
        return bool(_INDIC.search(text)) or len(_HINGLISH_WORDS.findall(text)) >= 3
    if lang_name == "Hinglish":
        return bool(_INDIC.search(text))
    if lang_name in _SCRIPT:
        own = _SCRIPT[lang_name]
        letters = _INDIC.findall(text.replace("।", "").replace("॥", ""))  # "।" is shared by Hindi and Bengali
        return not letters or any(not own.match(ch) for ch in letters) or main_language(text).value != lang_name
    return False


def check_reply(reply: str, investigation: dict | None, lang_name: str | None = None) -> str | None:
    text = reply.strip()
    if _language_mismatch(text, lang_name):
        return "wrong_language"
    if len(text) < 10:
        return "too_short"
    if len(text) > 1500:
        return "too_long"
    if _ASKS_SECRET.search(text):
        return "asks_for_secret"
    if _REMOVED_RESOURCE.search(text):
        return "names_removed_resource"
    allowed_hosts = set(_ALLOWED_HOSTS)
    for r in (investigation or {}).get("matched_reports") or []:
        host = urlsplit(r.get("url") or "").hostname
        if host:
            allowed_hosts.add(host.lower())
    for ind in extract_indicators(text):
        kind = ind.kind.value
        if kind in ("url", "domain"):
            value = ind.value if "://" in ind.value else f"http://{ind.value}"
            host = (urlsplit(value).hostname or "").lower()
            if host not in allowed_hosts:
                return f"unlisted_{kind}"
        elif kind in ("phone", "upi_id", "email"):
            return f"unlisted_{kind}"
    if investigation is not None and _SAFETY_CLAIM.search(text):
        return "claims_safe"
    if investigation is None and _SAFETY_CLAIM.search(text):
        return "claims_safe_without_check"
    return None


def _investigation_facts(investigation: dict | None, triage: TriageResult) -> str:
    if investigation is None:
        if triage.requires_investigation:
            return "Scam check (Agent 2): could not be completed. Do not judge the message as safe or as a scam."
        return "Scam check (Agent 2): not run (the user did not share a message to check)."
    lines = [
        f"Scam check (Agent 2) verdict: {investigation.get('verdict')} (risk {investigation.get('risk_score')}/100, "
        f"confidence {investigation.get('confidence')}, category {investigation.get('scam_category')})",
    ]
    if investigation.get("warning_signs"):
        lines.append("Warning signs found: " + "; ".join(investigation["warning_signs"][:5]))
    reports = investigation.get("matched_reports") or []
    if reports:
        lines.append("Matching stored reports (only these exist):")
        for r in reports[:4]:
            lines.append(
                f"- {r.get('title', '')[:160]} | publisher: {r.get('source_name')} | "
                f"published: {str(r.get('published_at') or 'unknown')[:10]} | match: {r.get('match_type')}"
            )
    else:
        lines.append("Matching stored reports: none. This is NOT evidence that the message is safe.")
    if investigation.get("recommended_actions"):
        lines.append("Recommended actions: " + "; ".join(investigation["recommended_actions"][:4]))
    return "\n".join(lines)


class ResponseAgent:
    def __init__(self, settings: Settings, gemini: GeminiService | None = None) -> None:
        self._settings = settings
        self._gemini = gemini if gemini is not None else GeminiService(settings)

    def respond(
        self,
        *,
        message: str,
        triage: TriageResult,
        investigation: dict | None,
        decision: ActionDecision,
        history: list[ConversationTurn],
        lang: str,
        lang_name: str,
        request_id: str = "-",
        conversation_summary: str | None = None,
        fallback_text: str | None = None,
    ) -> tuple[str, str]:
        """Return (reply, source). Never raises."""
        header = verdict_header(investigation, lang)
        caution = M.text("caution", lang) if decision.safety_level == "caution" else ""

        body: str | None = None
        source = "fallback"
        use_gemini = self._settings.agent3_use_gemini and self._gemini.available
        # A verify request whose check failed gets the fixed caution text: nothing reliable for Gemini to explain.
        if investigation is None and (triage.requires_investigation or triage.intent == Intent.VERIFY):
            use_gemini = False
        if use_gemini:
            try:
                draft = self._gemini.generate_structured(
                    system_instruction=SYSTEM_INSTRUCTION,
                    contents=build_response_contents(
                        message=redact_secrets(message)[: self._settings.triage_max_llm_chars],
                        language=lang_name,
                        triage_note=f"intent={triage.intent.value}, urgency={triage.urgency.value}, "
                        f"signals={[s.value for s in triage.signals]}",
                        investigation_facts=_investigation_facts(investigation, triage),
                        history=[ConversationTurn(role=t.role, text=redact_secrets(t.text)) for t in history],
                        allowed_resources=ALLOWED_RESOURCES,
                        conversation_summary=conversation_summary,
                    ),
                    schema=ResponseDraft,
                    request_id=request_id,
                    max_output_tokens=self._settings.agent3_response_max_tokens,
                )
                problem = check_reply(draft.reply, investigation, lang_name)
                if problem is None:
                    body, source = draft.reply.strip(), "gemini"
                else:
                    logger.warning("agent3_response_rejected request_id=%s reason=%s", request_id, problem)
            except GeminiError as exc:
                logger.warning("agent3_response_gemini_failed request_id=%s kind=%s", request_id, exc.kind)
            except Exception:  # noqa: BLE001 - the reply must never fail
                logger.exception("agent3_response_unexpected request_id=%s", request_id)
        if body is None:
            body = fallback_text or fallback_body(investigation, triage, lang)
        parts = [p for p in (caution, header, body) if p]
        return "\n\n".join(parts), source
