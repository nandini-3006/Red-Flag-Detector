"""IN SIMPLE WORDS:
Agent 1. It reads the user's message and decides what kind of message it is (a suspicious message to
check, a question, someone who already lost money, ...), how urgent it is and what should happen next.
It uses fast rules first and asks Gemini only when the rules are unsure.
FLOW: message -> clean text -> emergency check -> rules -> (Gemini if unsure) -> combine -> TriageResult
WHAT'S INSIDE (technical, in easy words):
- class TriageAgent(settings, gemini): this is Agent 1.
- TriageAgent.run(TriageInput) -> TriageResult
  Classifies the message: intent (verify / recover / learn / chitchat / grounded / unclear), language,
  urgency (normal / high / critical), signals (e.g. otp_disclosed, financial_loss, suspicious_link_clicked),
  and route (agent_2_investigation, agent_3_urgent, info_response, chitchat_response, clarification ...).
  Steps: normalize text -> detect_emergencies -> deterministic_intent rules -> Gemini only if rules are
  unsure -> triage_rules.decide combines everything. If Gemini fails it falls back to the rules result.
- _python_reason(intent, signals) -> str: writes the short 'reason' text when Gemini was not used.

Agent 1: Triage.

Typed in (TriageInput) -> typed out (TriageResult). No FastAPI dependency, so it can later be wrapped
as a LangGraph node, e.g. `lambda state: {"triage": agent.run(state["triage_input"])}`.

Agent 1 does NOT decide whether something is fraud, search scam databases, collect UTR/amount/account
details, or write the final answer. Those belong to Agents 2 and 3.
"""

from __future__ import annotations

import logging
import time

from app.agents.context_manager import analyze_context
from app.agents.triage_rules import decide, deterministic_intent
from app.config import Settings
from app.prompts.triage_prompt import SYSTEM_INSTRUCTION, build_triage_contents
from app.schemas.triage import (
    EMERGENCY_SIGNALS,
    GeminiTriageOutput,
    Intent,
    Language,
    Signal,
    TriageInput,
    TriageResult,
)
from app.services.gemini_service import GeminiError, GeminiService
from app.utils.emergency_detection import detect_emergencies
from app.utils.input_normalizer import detect_language, mask_sensitive, normalize

logger = logging.getLogger(__name__)

_SIGNAL_REASON = {
    Signal.FINANCIAL_LOSS: "user reports money lost or taken",
    Signal.UNAUTHORIZED_TRANSACTION: "user reports an unauthorized transaction",
    Signal.OTP_DISCLOSED: "user reports sharing an OTP",
    Signal.UPI_PIN_DISCLOSED: "user reports sharing or entering a UPI PIN",
    Signal.CARD_COMPROMISED: "user reports card details compromised",
    Signal.BANKING_CREDENTIALS_DISCLOSED: "user reports sharing banking credentials",
    Signal.REMOTE_ACCESS_INSTALLED: "user reports installing a remote-access app at someone's request",
    Signal.ACCOUNT_COMPROMISED: "user reports a compromised financial account",
    Signal.ACCOUNT_COMPROMISE_SUSPECTED: "user suspects account compromise",
    Signal.CREDENTIALS_DISCLOSED: "user reports sharing login credentials",
    Signal.PERSONAL_DETAILS_SHARED: "user reports sharing personal details",
    Signal.SUSPICIOUS_LINK_CLICKED: "user reports clicking a suspicious link",
    Signal.COERCED_PAYMENT_ATTEMPT: "user is being pressured to pay",
}
_INTENT_REASON = {
    Intent.VERIFY: "user wants a message, link or offer checked",
    Intent.LEARN: "general or educational question",
    Intent.GROUNDED: "request for official or trusted information",
    Intent.CHITCHAT: "greeting or small talk",
    Intent.UNCLEAR: "request is unclear; clarification needed",
    Intent.RECOVER: "user may need urgent help after an incident",
}


def _python_reason(intent: Intent, signals: set[Signal]) -> str:
    emergency = [s for s in _SIGNAL_REASON if s in signals]
    if emergency:
        return "; ".join(_SIGNAL_REASON[s] for s in emergency[:3]).capitalize()
    return _INTENT_REASON[intent].capitalize()


class TriageAgent:
    def __init__(self, settings: Settings, gemini: GeminiService | None = None) -> None:
        self._settings = settings
        self._gemini = gemini if gemini is not None else GeminiService(settings)

    def run(self, state: TriageInput) -> TriageResult:
        started = time.monotonic()
        s = self._settings
        norm = normalize(state.message, max_llm_chars=s.triage_max_llm_chars, max_detection_chars=s.triage_max_detection_chars)
        ctx = analyze_context(norm.match_text, state.context, max_turns=s.triage_max_context_turns)

        det = detect_emergencies(norm.match_text, extra_context=ctx.user_history_text)
        # Current-message negations cancel signals carried from earlier turns ("actually no money was deducted").
        carried = ctx.carried_signals - det.negated
        det_language = detect_language(norm.clean)
        fallback = deterministic_intent(
            norm,
            previous_had_artifact=ctx.previous_had_artifact,
            followup_safety=ctx.is_followup_safety_question,
        )

        gemini_out: GeminiTriageOutput | None = None
        fallback_reason: str | None = None
        if norm.is_empty:
            fallback_reason = "empty_input"
        elif not self._gemini.available:
            fallback_reason = "gemini_not_configured"
        else:
            try:
                gemini_out = self._gemini.generate_structured(
                    system_instruction=SYSTEM_INSTRUCTION,
                    contents=build_triage_contents(norm.llm_text, ctx.turns_for_llm),
                    schema=GeminiTriageOutput,
                    request_id=state.request_id,
                )
            except GeminiError as exc:
                fallback_reason = exc.kind
            except Exception:  # noqa: BLE001 - the agent must never crash the request
                logger.exception("triage_unexpected_gemini_failure request_id=%s", state.request_id)
                fallback_reason = "gemini_unexpected_error"

        decision = decide(
            norm=norm,
            det_signals=det.signals,
            det_negated=det.negated,
            det_hypothetical=det.hypothetical,
            carried_signals=carried,
            gemini=gemini_out,
            fallback_intent=fallback,
            confidence_threshold=s.triage_confidence_threshold,
        )

        signals = set(decision.signals)
        if carried - det.signals:
            signals.add(Signal.CONTINUING_EMERGENCY)
        if det.negated and not (det.signals & EMERGENCY_SIGNALS):
            signals.add(Signal.NEGATED_EMERGENCY)
        if det.hypothetical or (gemini_out and gemini_out.is_hypothetical_or_educational):
            signals.add(Signal.HYPOTHETICAL)
        if ctx.is_correction and ctx.used:
            signals.add(Signal.CORRECTION)
        if norm.features.get("prompt_injection"):
            signals.add(Signal.PROMPT_INJECTION_SUSPECTED)
        if decision.requires_investigation and (norm.features.get("suspicious_content") or norm.has_url or norm.has_phone):
            signals.add(Signal.SUSPICIOUS_CONTENT)

        language = gemini_out.language if gemini_out else det_language
        # Script evidence beats the model for non-Latin scripts it mislabels as English.
        if gemini_out and language == Language.ENGLISH and det_language not in (Language.ENGLISH, Language.HINGLISH, Language.UNKNOWN):
            language = det_language
        if ctx.previous_language and language not in (Language.UNKNOWN,) and ctx.previous_language != language:
            signals.add(Signal.LANGUAGE_SWITCH)

        if gemini_out and not decision.overridden and not (decision.signals - det.signals - carried) and gemini_out.reason.strip():
            reason = gemini_out.reason.strip()
        else:
            reason = _python_reason(decision.intent, decision.signals)
        reason = mask_sensitive(reason)[:300]

        result = TriageResult(
            intent=decision.intent,
            language=language,
            urgency=decision.urgency,
            requires_investigation=decision.requires_investigation,
            requires_urgent_action=decision.requires_urgent_action,
            requires_clarification=decision.requires_clarification,
            confidence=decision.confidence,
            reason=reason,
            signals=sorted(signals, key=lambda x: x.value),
            route=decision.route,
            classifier="hybrid" if gemini_out else "deterministic_fallback",
            fallback_reason=fallback_reason,
            input_truncated=norm.truncated,
        )
        # Metadata only: never the message, reason text, OTPs, PINs or account details.
        logger.info(
            "triage request_id=%s intent=%s urgency=%s route=%s lang=%s classifier=%s fallback=%s "
            "signals=%s context_turns=%d chars=%d latency_ms=%d",
            state.request_id, result.intent.value, result.urgency.value, result.route.value, result.language.value,
            result.classifier, fallback_reason or "-", ",".join(x.value for x in result.signals) or "-",
            len(ctx.turns_for_llm), len(norm.clean), int((time.monotonic() - started) * 1000),
        )
        return result
