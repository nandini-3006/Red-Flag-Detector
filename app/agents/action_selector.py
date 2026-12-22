"""IN SIMPLE WORDS:
Decides what Agent 3 does with each message: a normal answer, Panic Mode (the user is a victim right now),
or handing over to a human. Plain Python rules only, so Gemini can never change a safety decision.
FLOW: Agent 1 result + conversation state (+ Agent 2 result) -> rules in priority order -> ActionDecision
WHAT'S INSIDE (technical, in easy words):
- select_action(triage, state, message, investigation=None) -> ActionDecision
  Priority: 1) explicit request for a human -> HUMAN_HANDOFF
            2) an incident workflow is already running -> continue it (PANIC_MODE), or cancel it
            3) Agent 1 reports the USER's own money loss / OTP / PIN / password / card / remote-access /
               account takeover (not hypothetical, not only carried from an old, finished incident) -> PANIC_MODE
            4) everything else -> NORMAL_RESPONSE, with safety_level 'caution' when Agent 1 urgency is high
               (e.g. a link was clicked) or Agent 2 found a scam the user has already interacted with.
  Agent 2's verdict alone never starts Panic Mode: a forwarded scam message does not make the user a victim.
- wants_human(text) -> bool: 'talk to a human / agent / person', 'insaan se baat', 'इंसान से बात' ...
- PANIC_SIGNALS: Agent 1 signals that mean real harm already happened.
Used by services/agent3_service.py (called before Agent 2 and again after it)."""

from __future__ import annotations

import re

from app.agents.incident_collector import is_cancel
from app.schemas.agent3 import Action, ActionDecision, ConversationState, WorkflowStatus
from app.schemas.triage import CRITICAL_SIGNALS, Intent, Signal, TriageResult, Urgency
from app.utils.emergency_detection import detect_emergencies
from app.utils.input_normalizer import normalize

PANIC_SIGNALS: frozenset[Signal] = frozenset(CRITICAL_SIGNALS | {Signal.CREDENTIALS_DISCLOSED})
# Exposure the user reports without confirmed loss: careful advice, but not the incident workflow.
_CAUTION_SIGNALS = frozenset(
    {
        Signal.SUSPICIOUS_LINK_CLICKED,
        Signal.PERSONAL_DETAILS_SHARED,
        Signal.ACCOUNT_COMPROMISE_SUSPECTED,
        Signal.COERCED_PAYMENT_ATTEMPT,
    }
)

_HUMAN_RE = re.compile(
    r"\b(talk|speak|chat|connect)\b.{0,25}\b(human|person|someone real|real person|agent|executive|officer|support team|operator)\b"
    r"|\b(human|real person|live agent|customer support|support agent)\b.{0,15}\b(please|chahiye|needed|required)\b"
    r"|^\W*(human|agent|operator|support)\W*$"
    r"|\b(insaan|insan|aadmi|kisi se)\b.{0,20}\b(baat|bat)\b"
    r"|इंसान|किसी व्यक्ति से|असली व्यक्ति|(?:अधिकारी|एजेंट|प्रतिनिधि|किसी) से बात (?:करनी|करना चाह|करा|करवा)"
    r"|(?:माणसाशी|व्यक्तीशी|प्रतिनिधीशी|अधिकाऱ्याशी|एजंटशी|कोणाशी तरी).{0,12}(?:बोलाय|बोलू|संपर्क करायच|बोलता येईल)"
    r"|(?:மனிதர|நபர|அதிகாரி|பிரதிநிதி|ஏஜென்ட|யாரிடமாவது).{0,20}(?:பேச|தொடர்பு ?கொள்ள) ?(?:வேண்டும்|விரும்பு|முடியுமா|ணும்)"
    r"|(?:மனிதர|நபர|பிரதிநிதி).{0,15}பேசணும்"
    r"|(?:মানুষের|কারও|কারো|প্রতিনিধির|কর্মীর|এজেন্টের|অফিসারের).{0,10}(?:সাথে|সঙ্গে).{0,10}(?:কথা বলতে (?:চাই|পারি)|কথা বলব|যোগাযোগ করতে চাই)",
    re.IGNORECASE | re.UNICODE,
)


def wants_human(text: str) -> bool:
    return bool(_HUMAN_RE.search(text.strip()))


def _fresh_panic_signals(triage: TriageResult, message: str) -> set[Signal]:
    """Panic signals reported in THIS message (Agent 1 may also carry signals from earlier turns)."""
    reported = set(triage.signals) & PANIC_SIGNALS
    if not reported:
        return set()
    current = detect_emergencies(normalize(message).match_text).signals & PANIC_SIGNALS
    if Signal.CONTINUING_EMERGENCY not in triage.signals:
        return reported  # nothing carried: everything Agent 1 reports comes from this message
    return reported & current if current else set()


def select_action(
    triage: TriageResult,
    state: ConversationState,
    message: str,
    investigation: dict | None = None,
) -> ActionDecision:
    reasons: list[str] = []

    # 1. Explicit human request always wins (the incident data stays saved).
    if wants_human(message):
        return ActionDecision(
            action=Action.HUMAN_HANDOFF,
            reasons=["user explicitly asked for a human"],
            safety_level="urgent" if state.workflow_active else "none",
            workflow_command="handoff",
        )

    # 2. A running incident workflow continues; it is never restarted by a new message.
    if state.workflow_active:
        if is_cancel(message):
            return ActionDecision(
                action=Action.NORMAL_RESPONSE,
                reasons=["user cancelled the incident workflow"],
                workflow_command="cancel",
            )
        return ActionDecision(
            action=Action.PANIC_MODE,
            reasons=[f"incident workflow in progress ({state.workflow_status.value})"],
            safety_level="urgent",
            workflow_command="continue",
        )

    # 3. The user reports harm that already happened to them.
    hypothetical = Signal.HYPOTHETICAL in triage.signals and triage.intent != Intent.RECOVER
    panic_signals = set(triage.signals) & PANIC_SIGNALS
    if panic_signals and not hypothetical:
        finished_before = state.workflow == "incident_collection" and state.workflow_status in (
            WorkflowStatus.CONFIRMED,
            WorkflowStatus.CANCELLED,
        )
        fresh = _fresh_panic_signals(triage, message)
        if finished_before and not fresh:
            reasons.append("emergency signals only carried from an incident that was already handled")
        else:
            return ActionDecision(
                action=Action.PANIC_MODE,
                reasons=[f"user reported: {', '.join(sorted(s.value for s in (fresh or panic_signals)))}"],
                safety_level="urgent",
                workflow_command="start",
            )
    elif panic_signals and hypothetical:
        reasons.append("emergency words were hypothetical or educational")

    # 4. Normal answer, possibly with a deterministic caution note.
    safety: str = "none"
    caution = set(triage.signals) & _CAUTION_SIGNALS
    if caution or triage.urgency in (Urgency.HIGH, Urgency.CRITICAL):
        safety = "caution"
        reasons.append(f"Agent 1 urgency {triage.urgency.value}" + (f", signals {sorted(s.value for s in caution)}" if caution else ""))
    if investigation:
        verdict = investigation.get("verdict")
        reasons.append(
            f"Agent 2 verdict {verdict} risk {investigation.get('risk_score')} confidence {investigation.get('confidence')}"
        )
        if verdict == "KNOWN_SCAM" and caution:
            safety = "caution"  # a known scam the user has already interacted with (clicked / shared details)
    if not reasons:
        reasons.append(f"intent {triage.intent.value}, no emergency")
    return ActionDecision(action=Action.NORMAL_RESPONSE, reasons=reasons, safety_level=safety)  # type: ignore[arg-type]
