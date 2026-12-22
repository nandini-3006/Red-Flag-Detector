"""IN SIMPLE WORDS:
Looks at the earlier messages in the chat (if any were sent) to understand short follow-ups like
'is this real?' and to know whether the user already pasted a suspicious message before.
FLOW: current message + chat history -> find previous suspicious message / follow-up -> context summary
WHAT'S INSIDE (technical, in easy words):
- analyze_context(current_text, history) -> ContextAnalysis
  Looks at earlier chat turns: carries forward emergency signals, notices a correction ('no I meant...'),
  a follow-up safety question ('is it safe now?'), the previous language, and builds the turns sent to Gemini.
- class ContextAnalysis: used, carried_signals, previous_had_artifact, is_correction,
  is_followup_safety_question, previous_language, user_history_text, turns_for_llm.

Layer B: conversation-context understanding.

Works only with history the caller supplies; it never invents turns. Kipps currently sends no history,
so in production today this usually receives an empty list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.schemas.triage import EMERGENCY_SIGNALS, ConversationTurn, Language, Signal
from app.utils.emergency_detection import detect_emergencies
from app.utils.input_normalizer import detect_language, normalize

_CORRECTION_RE = re.compile(
    r"(\bactually\b|\bsorry\b|\bcorrection\b|\bi mean\b|\bwait\b|\bi was wrong\b|\bmy mistake\b|\bi forgot\b|"
    r"\bgalti se\b|\bgalat bola\b|\basal mein\b|\bnahi nahi\b|\bek min\b|असल में|गलती से|माफ़ कीजिए)",
    re.IGNORECASE,
)
_FOLLOWUP_SAFETY_RE = re.compile(
    r"(is (it|this|that) (safe|real|genuine|fake|a scam|legit)|should i (trust|click|reply|pay)|what should i do|"
    r"(safe|real|fake|sahi|asli) (hai|he) ?(kya)?|kya karu|kya karun|ab kya|क्या करूं|सुरक्षित है)",
    re.IGNORECASE,
)


@dataclass
class ContextAnalysis:
    used: bool = False
    carried_signals: set[Signal] = field(default_factory=set)
    previous_had_artifact: bool = False
    is_correction: bool = False
    is_followup_safety_question: bool = False
    previous_language: Language | None = None
    user_history_text: str = ""
    turns_for_llm: list[ConversationTurn] = field(default_factory=list)


def analyze_context(current_text: str, history: list[ConversationTurn], *, max_turns: int = 8) -> ContextAnalysis:
    analysis = ContextAnalysis()
    analysis.is_correction = bool(_CORRECTION_RE.search(current_text))
    analysis.is_followup_safety_question = bool(_FOLLOWUP_SAFETY_RE.search(current_text))
    turns = history[-max_turns:] if max_turns else []
    if not turns:
        return analysis

    analysis.used = True
    analysis.turns_for_llm = turns
    user_texts: list[str] = []
    for turn in turns:
        if turn.role != "user":
            continue
        norm = normalize(turn.text)
        if norm.is_empty:
            continue
        user_texts.append(norm.match_text)
        if norm.has_url or norm.has_phone or norm.features.get("suspicious_content"):
            analysis.previous_had_artifact = True
        analysis.previous_language = detect_language(norm.clean)

    analysis.user_history_text = "\n".join(user_texts)
    # Emergencies reported earlier in the conversation stay active unless later negated.
    # Evaluate turns in order so a later correction ("no money was actually deducted") cancels an earlier report.
    active: set[Signal] = set()
    for text in user_texts:
        result = detect_emergencies(text, extra_context=analysis.user_history_text)
        active -= result.negated
        active |= result.signals & EMERGENCY_SIGNALS
    analysis.carried_signals = active
    return analysis
