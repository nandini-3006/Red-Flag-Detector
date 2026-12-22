"""IN SIMPLE WORDS:
The fixed rules Agent 1 uses to pick the message type and urgency without any AI, for example: a message
with a link is something to check; 'I lost money' is urgent.
FLOW: cleaned message + detected signals -> rules -> message type, urgency, next step
WHAT'S INSIDE (technical, in easy words):
- deterministic_intent(normalized) -> (Intent, confidence): guesses intent with regex rules only
  (e.g. a link/phone number present -> verify; 'hi' -> chitchat).
- has_artifact(normalized) -> bool: does the message contain something to check (URL, phone, forwarded text)?
- urgency_for(signals) -> Urgency: critical signals (money lost, OTP/PIN given) -> critical; some -> high.
- max_urgency(a, b) -> Urgency: picks the more urgent of two.
- decide(...) -> Decision: final merge of rules + Gemini + emergency signals + conversation context.
  Safety rules always win over Gemini (e.g. money already lost is always urgent).
- class Decision: intent, urgency, route, requires_* flags, confidence, signals, overridden.

Layers E and F: deterministic priority and routing. Pure functions, independent of Gemini output format."""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas.triage import (
    CRITICAL_SIGNALS,
    EMERGENCY_SIGNALS,
    HIGH_SIGNALS,
    GeminiTriageOutput,
    Intent,
    Route,
    Signal,
    Urgency,
)
from app.utils.input_normalizer import NormalizedInput

_URGENCY_ORDER = {Urgency.NORMAL: 0, Urgency.HIGH: 1, Urgency.CRITICAL: 2}


def max_urgency(a: Urgency, b: Urgency) -> Urgency:
    return a if _URGENCY_ORDER[a] >= _URGENCY_ORDER[b] else b


def urgency_for(signals: set[Signal]) -> Urgency:
    if signals & CRITICAL_SIGNALS:
        return Urgency.CRITICAL
    if signals & HIGH_SIGNALS:
        return Urgency.HIGH
    return Urgency.NORMAL


def has_artifact(norm: NormalizedInput) -> bool:
    """Something concrete to investigate: a link, phone number, scam-lure wording or embedded instructions."""
    return norm.has_url or norm.has_phone or norm.features.get("suspicious_content", False) or norm.features.get(
        "prompt_injection", False
    )


def deterministic_intent(norm: NormalizedInput, *, previous_had_artifact: bool, followup_safety: bool) -> tuple[Intent, float]:
    """Fallback intent when Gemini is unavailable. Conservative: never 'chitchat' unless it is a bare greeting."""
    f = norm.features
    if norm.is_empty:
        return Intent.UNCLEAR, 1.0
    if f.get("greeting_only"):
        return Intent.CHITCHAT, 0.9
    if f.get("verify_question") and (has_artifact(norm) or previous_had_artifact):
        return Intent.VERIFY, 0.8
    if norm.has_url or norm.has_phone:
        return Intent.VERIFY, 0.75
    if f.get("grounded_request"):
        return Intent.GROUNDED, 0.7
    if f.get("learn_question"):
        return Intent.LEARN, 0.6
    if f.get("suspicious_content") or f.get("prompt_injection"):
        return Intent.VERIFY, 0.65
    if (f.get("verify_question") or followup_safety) and previous_had_artifact:
        return Intent.VERIFY, 0.7
    if f.get("verify_question"):
        return Intent.UNCLEAR, 0.5  # asks "is this safe?" but shares nothing to check
    return Intent.UNCLEAR, 0.3


@dataclass
class Decision:
    intent: Intent
    urgency: Urgency
    route: Route
    requires_investigation: bool
    requires_urgent_action: bool
    requires_clarification: bool
    confidence: float
    signals: set[Signal]
    overridden: bool  # Python changed Gemini's intent or urgency


def decide(
    *,
    norm: NormalizedInput,
    det_signals: set[Signal],
    det_negated: set[Signal],
    det_hypothetical: set[Signal],
    carried_signals: set[Signal],
    gemini: GeminiTriageOutput | None,
    fallback_intent: tuple[Intent, float],
    confidence_threshold: float,
) -> Decision:
    signals: set[Signal] = set(det_signals) | set(carried_signals)
    clarification = False
    overridden = False

    # Gemini may ADD emergency signals (indirect reports) but never remove deterministic ones.
    gemini_confident = gemini is not None and gemini.confidence >= confidence_threshold
    if gemini is not None and gemini_confident and gemini.intent in (Intent.RECOVER, Intent.VERIFY) and not gemini.is_hypothetical_or_educational:
        proposed = set(gemini.reported_signals) & EMERGENCY_SIGNALS
        conflicting = proposed & (det_negated | det_hypothetical)
        accepted = proposed - conflicting
        signals |= accepted
        if conflicting:
            # Gemini says it happened, the rules saw a negation/hypothetical: do not panic, do not ignore.
            signals |= {Signal.ACCOUNT_COMPROMISE_SUSPECTED}
            clarification = True

    urgency = urgency_for(signals)

    # --- intent
    if gemini is None:
        intent, confidence = fallback_intent
    elif gemini_confident:
        intent, confidence = gemini.intent, gemini.confidence
    else:
        # Low-confidence Gemini: use a strong deterministic guess, otherwise ask.
        det_intent, det_conf = fallback_intent
        if det_conf >= 0.8:
            intent, confidence = det_intent, det_conf
        else:
            intent, confidence = Intent.UNCLEAR, gemini.confidence
        if gemini.intent == Intent.RECOVER:
            # Possible emergency we could not confirm: treat as high and ask, rather than dropping it.
            intent = Intent.RECOVER
            urgency = max_urgency(urgency, Urgency.HIGH)
            clarification = True
        overridden = True

    if gemini is not None and gemini.is_ambiguous and urgency == Urgency.NORMAL and intent != Intent.CHITCHAT:
        clarification = True

    # Python validation of the intent.
    if intent in (Intent.CHITCHAT, Intent.UNCLEAR) and has_artifact(norm):
        intent, overridden = Intent.VERIFY, True  # never small-talk a pasted lure or injection attempt
        confidence = min(confidence, 0.7) if gemini is not None else confidence
    if intent == Intent.RECOVER and urgency == Urgency.NORMAL:
        urgency = Urgency.HIGH  # recovery requests are always urgent-path
    if urgency in (Urgency.HIGH, Urgency.CRITICAL) and intent != Intent.RECOVER:
        intent, overridden = Intent.RECOVER, True  # safety override

    # Low Gemini confidence never weakens a rule-detected emergency.
    if urgency == Urgency.CRITICAL and det_signals & CRITICAL_SIGNALS:
        confidence = max(confidence, 0.9)
    elif urgency == Urgency.HIGH and det_signals & HIGH_SIGNALS:
        confidence = max(confidence, 0.75)

    # --- routing (independent of Gemini)
    if urgency in (Urgency.HIGH, Urgency.CRITICAL):
        route = Route.AGENT_3_URGENT
    else:
        route = {
            Intent.VERIFY: Route.AGENT_2_INVESTIGATION,
            Intent.LEARN: Route.INFO_RESPONSE,
            Intent.GROUNDED: Route.TRUSTED_INFO_RESPONSE,
            Intent.CHITCHAT: Route.CHITCHAT_RESPONSE,
            Intent.UNCLEAR: Route.CLARIFICATION,
            Intent.RECOVER: Route.AGENT_3_URGENT,
        }[intent]

    requires_urgent_action = urgency in (Urgency.HIGH, Urgency.CRITICAL)
    requires_investigation = intent == Intent.VERIFY or (urgency == Urgency.HIGH and has_artifact(norm))
    requires_clarification = intent == Intent.UNCLEAR or clarification

    return Decision(
        intent=intent,
        urgency=urgency,
        route=route,
        requires_investigation=requires_investigation,
        requires_urgent_action=requires_urgent_action,
        requires_clarification=requires_clarification,
        confidence=round(min(max(confidence, 0.0), 1.0), 3),
        signals=signals,
        overridden=overridden,
    )
