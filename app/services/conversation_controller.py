"""IN SIMPLE WORDS:
Agent 3's "conversation controller": the first thing that looks at every new message. Before any other agent
runs, it reads the message together with what this conversation already knows (open Panic Mode question,
earlier facts, the bot's last question) and decides what kind of message it is: small talk, an answer to the
bot's question, an answer to a Panic Mode question, new evidence (a link / number / UPI ID), a new emergency,
a request for a human, or a brand-new message. From that it decides whether Agent 1 (triage) and Agent 2
(investigation) need to run at all. It also keeps the conversation's FACTS (which bank was named, what the
scammer asked for, what the user said they did or did not share, evidence seen) and a short summary.
Plain Python rules only: Gemini never decides here.
FLOW: message + saved state + last bot question -> control words? -> active incident? -> emergency words?
      -> yes/no to the bot's question? -> new evidence? -> small talk? -> short follow-up? -> new message
      -> ControllerDecision(route, run_triage, run_investigation)   (+ facts updated, summary rebuilt)
WHAT'S INSIDE (technical, in easy words):
- decide(message, state, *, last_assistant) -> ControllerDecision. Routes:
    language_switch    'reply in Tamil' and nothing else      no Agent 1/2; nothing is saved as an answer
    human_request      'talk to a human'                     Agent 1 only if emergency words are present
    workflow_control   CONFIRM / CHANGE / CANCEL / skip ...  during Panic Mode, no Agent 1/2
    workflow_answer    answer to the pending Panic question  no Agent 1/2
    workflow_evidence  new link/number/UPI ID during Panic   Agent 2 (Agent 1 only if no stored triage)
    emergency_report   'I shared my OTP', 'money was taken'  Agent 1 (then Panic Mode, Agent 2 skipped)
    harm_confirmed     'yes' to 'did you share your OTP?'    Agent 1 on an explicit restatement
    new_evidence       a link / number / UPI ID not seen     Agent 1 + Agent 2
    smalltalk          hi / thanks / ok                      no Agent 1/2
    follow_up          short reply to the bot's question     no Agent 1/2 (earlier results + facts reused)
    new_message        anything else                         Agent 1 (+ Agent 2 if Agent 1 asks for it)
  SAFETY INVARIANT: if the deterministic emergency rules see a fresh harm report, Agent 1 always runs, so
  Panic Mode is never skipped by the controller.
- neutral_triage(state, intent, route) -> TriageResult: a no-signal triage used when Agent 1 is skipped (an old
  triage is never reused as-is, so a finished incident can never restart Panic Mode by accident).
- observe_user_message(facts, message, decision, emergency) / observe_reply(facts, reply): keep the facts.
- build_summary(state, max_chars) -> str: compact text for Agent 3 (facts + incident progress; no secrets).
- asked_about(reply) -> 'otp' | 'pin' | 'password' | 'card' | 'payment' | 'app' | 'link' | None: what the bot just asked.
- requested_kinds(message) -> list[str]: what the user says the scammer asked for (used to ask "did you already
  share it?" deterministically when Gemini is not used).
Used by app/graph/nodes.py (node `conversation_controller`)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from app.agents.action_selector import PANIC_SIGNALS, wants_human
from app.agents.incident_collector import (
    _BANK_RES,
    _SHOW_DRAFT_RE,
    change_request,
    is_cancel,
    is_confirm,
    is_continue,
    is_skip,
)
from app.intelligence.indicators import extract_indicators
from app.schemas.agent3 import ConversationState, IncidentField
from app.schemas.triage import Intent, Language, Route, Signal, TriageResult, Urgency
from app.services.industry_classifier import detect_impersonated_entities
from app.services.language_policy import switch_request
from app.utils.emergency_detection import EmergencyAssessment, detect_emergencies
from app.utils.input_normalizer import normalize
from app.utils.reply_words import NO_RE, YES_RE
from app.utils.secret_redaction import redact_secrets

_F = re.IGNORECASE | re.UNICODE

HUMAN_REQUEST = "human_request"
WORKFLOW_CONTROL = "workflow_control"
WORKFLOW_ANSWER = "workflow_answer"
WORKFLOW_EVIDENCE = "workflow_evidence"
EMERGENCY_REPORT = "emergency_report"
HARM_CONFIRMED = "harm_confirmed"
NEW_EVIDENCE = "new_evidence"
SMALLTALK = "smalltalk"
FOLLOW_UP = "follow_up"
NEW_MESSAGE = "new_message"
LANGUAGE_SWITCH = "language_switch"

_SMALLTALK_RE = re.compile(
    r"^\W*(hi+|hello+|hey+|hii+|namaste|namaskar|good (morning|afternoon|evening|night)|thanks?|thank you|thank u|"
    r"thx|ok+|okay|okk|fine|cool|great|bye|goodbye|shukriya|dhanyavad|dhanyawad|accha|acha|theek hai|thik hai|"
    r"नमस्ते|नमस्कार|धन्यवाद|शुक्रिया|ठीक है|अच्छा|ठीक आहे|बरं|வணக்கம்|நன்றி|சரி|নমস্কার|হ্যালো|ধন্যবাদ|ঠিক আছে|আচ্ছা)(\s+(ji|sir|madam|bhai|didi|you|so much|a lot))?\W*$",
    _F,
)
# What the bot asked in its last reply ("Did you already share it?"). Question mark required.
_ASKED: list[tuple[str, re.Pattern[str]]] = [
    ("pin", re.compile(r"(upi\s*pin|m-?pin|\bpin\b|पिन).{0,60}\?|(share|shared|enter|entered|diya|daala|bataya|दिया|डाला|बताया).{0,40}(pin|पिन)|(பின்|পিন).{0,60}\?", _F)),
    ("otp", re.compile(r"(otp|ओटीपी|ஓடிபி|ওটিপি|code).{0,60}\?|(share|shared|diya|bataya|दिया|बताया).{0,40}(otp|ओटीपी|code)", _F)),
    ("password", re.compile(r"(password|पासवर्ड|பாஸ்வேர்ட்|பாஸ்வேர்டை|கடவுச்சொல்|পাসওয়ার্ড).{0,60}\?", _F)),
    ("payment", re.compile(r"\b(paid|pay|payment|transfer(red)?|send money|sent money|paise (bheje|diye))\b.{0,60}\?|(भुगतान|पैसे भेजे|पैसे पाठवले|பணம் அனுப்பி|টাকা পাঠি).{0,60}\?", _F)),
    ("card", re.compile(r"\b(card|cvv)\b.{0,60}\?|(कार्ड|கார்டு|কার্ড).{0,60}\?", _F)),
    ("app", re.compile(r"\b(install(ed)?|download(ed)?)\b.{0,40}\b(app|apk|application)\b.{0,40}\?|\b(app|apk)\b.{0,30}\b(install|download)|(ऐप|ॲप|ஆப்|ஆப்பை|অ্যাপ).{0,40}\?", _F)),
    ("link", re.compile(r"\b(click(ed)?|open(ed)?|tap(ped)?)\b.{0,30}\b(link|url)\b.{0,40}\?|(लिंक|லிங்க்|லிங்கை|লিঙ্ক|লিংক).{0,40}\?", _F)),
]
# Explicit restatement given to Agent 1 when the user answers "yes" to such a question (deterministic, English).
_CONFIRM_TEXT = {
    "otp": "Yes, I already shared my OTP with them.",
    "pin": "Yes, I already shared my UPI PIN with them.",
    "password": "Yes, I already shared my password with them.",
    "payment": "Yes, I already paid money to them and the money is gone.",
    "app": "Yes, I already installed the remote access app they asked me to install.",
    "link": "Yes, I already clicked the link they sent.",
    "card": "Yes, I already shared my card details with them.",
}
# The scammer asked the user for something ("they asked for my OTP", "OTP maanga", "app install karne bola").
_REQUESTS: list[tuple[str, re.Pattern[str]]] = [
    ("otp", re.compile(r"(ask|asked|asking|want|wanted|demand|maang|mang|bola|bole|kaha|माँग|मांग|कहा).{0,30}(otp|ओटीपी)|(otp|ओटीपी).{0,30}(ask|asked|maang|mang|bola|kaha|माँग|मांग|कहा)", _F)),
    ("pin", re.compile(r"(ask|asked|want|maang|mang|bola|kaha|माँग|कहा).{0,30}(pin|पिन)|(pin|पिन).{0,30}(ask|asked|maang|mang|bola|kaha)", _F)),
    ("password", re.compile(r"(ask|asked|want|maang|mang|bola|kaha).{0,30}password|password.{0,30}(ask|asked|maang|mang|bola|kaha)", _F)),
    ("card", re.compile(r"(ask|asked|want|maang|mang|bola|kaha).{0,30}(card|cvv)|(card|cvv).{0,30}(details|number).{0,20}(ask|asked|maang|mang)", _F)),
    ("app", re.compile(r"(ask|asked|told|bola|kaha).{0,40}(install|download).{0,20}(app|apk)|(anydesk|teamviewer|quicksupport|rustdesk)", _F)),
    ("payment", re.compile(r"(ask|asked|told|bola|kaha).{0,40}(pay|transfer|send money|fee|charge|paise (bhej|de))", _F)),
]
# The same in Hindi, Marathi, Tamil and Bengali script: thing + "asked for" / "told to".
_ASKED_FOR = r"(?:मांग|माँग|मागित|मागत|मागतो|கேட்ட|கேட்கிற|চেয়েছ|চাইছ|চাইল|চাচ্ছ)"
_TOLD_TO = r"(?:कहा|बोला|बोले|सांगित|சொன்ன|சொல்கிற|বলেছ|বলল|বলছ)"
_REQUESTS += [
    ("otp", re.compile(rf"(?:ओटीपी|otp|ஓடிபி|ওটিপি).{{0,30}}{_ASKED_FOR}", _F)),
    ("pin", re.compile(rf"(?:पिन|pin|யூபிஐ பின்|পিন).{{0,30}}{_ASKED_FOR}", _F)),
    ("password", re.compile(rf"(?:पासवर्ड|password|பாஸ்வேர்ட்|கடவுச்சொல்|পাসওয়ার্ড).{{0,30}}{_ASKED_FOR}", _F)),
    ("card", re.compile(rf"(?:कार्ड|cvv|கார்டு|কার্ড).{{0,30}}{_ASKED_FOR}", _F)),
    ("app", re.compile(rf"(?:इंस्टॉल|इन्स्टॉल|डाउनलोड|இன்ஸ்டால்|பதிவிறக்|ইনস্টল|ডাউনলোড).{{0,25}}{_TOLD_TO}", _F)),
    ("payment", re.compile(rf"(?:पैसे|रुपये|பணம்|টাকা).{{0,25}}(?:{_ASKED_FOR}|(?:भेजने|पाठवायला|அனுப்ப|পাঠাতে).{{0,6}}{_TOLD_TO})", _F)),
]
_SIGNAL_KIND = {
    Signal.OTP_DISCLOSED: "otp",
    Signal.UPI_PIN_DISCLOSED: "pin",
    Signal.BANKING_CREDENTIALS_DISCLOSED: "password",
    Signal.CREDENTIALS_DISCLOSED: "password",
    Signal.CARD_COMPROMISED: "card",
    Signal.REMOTE_ACCESS_INSTALLED: "app",
    Signal.FINANCIAL_LOSS: "payment",
    Signal.UNAUTHORIZED_TRANSACTION: "payment",
    Signal.SUSPICIOUS_LINK_CLICKED: "link",
}
_KIND_LABEL = {"otp": "OTP", "pin": "UPI PIN", "password": "password", "card": "card details",
               "app": "installing an app", "payment": "a payment", "link": "clicking a link"}
_MAX_LIST = 12


@dataclass
class ControllerDecision:
    route: str
    run_triage: bool
    run_investigation: bool = False  # True = Agent 2 must run (new evidence); Agent 1 may still request it
    reasons: list[str] = field(default_factory=list)
    new_indicators: list[str] = field(default_factory=list)
    triage_message: str | None = None  # text given to Agent 1 instead of the raw message (harm_confirmed)
    asked_about: str | None = None  # what the bot's previous reply asked about (otp / pin / payment ...)

    def as_dict(self) -> dict:
        data = asdict(self)
        data.pop("triage_message", None)  # an English restatement; not needed in results
        return data


def requested_kinds(message: str) -> list[str]:
    """What the user says the scammer asked for in this message: otp / pin / password / card / app / payment."""
    text = redact_secrets(message)
    return list(dict.fromkeys(kind for kind, pattern in _REQUESTS if pattern.search(text)))


def asked_about(reply: str | None) -> str | None:
    """The harm the bot's reply asked about ("Did you share your OTP?"), or None."""
    if not reply or "?" not in reply:
        return None
    # Only the question sentences count ("...see your OTPs. Did you install the app?" is about the app).
    questions = [q.strip() + "?" for q in re.findall(r"([^.!?।\n]*)\?", reply) if q.strip()]
    for question in reversed(questions):
        for kind, pattern in _ASKED:
            if pattern.search(question):
                return kind
    return None


def _indicator_values(text: str) -> list[str]:
    values: list[str] = []
    found = [i for i in extract_indicators(text) if not i.is_official]
    urls = [i.value.lower() for i in found if i.kind.value == "url"]
    for ind in found:
        if ind.kind.value == "domain" and any(ind.value.lower() in u for u in urls):
            continue
        if ind.value not in values:
            values.append(ind.value)
    return values[:8]


def _known_evidence(state: ConversationState) -> set[str]:
    known = {v.lower() for v in (state.facts.get("indicators") or [])}
    ids = state.collected.get(IncidentField.SUSPICIOUS_IDENTIFIERS.value)
    if ids and ids.value:
        known |= {p.strip().lower() for p in ids.value.split(";") if p.strip()}
    return known


def _assess(message: str) -> EmergencyAssessment:
    return detect_emergencies(normalize(message).match_text)


def decide(message: str, state: ConversationState, *, last_assistant: str | None = None) -> ControllerDecision:
    text = message.strip()
    emergency = _assess(text)
    fresh_harm = (emergency.signals & PANIC_SIGNALS) - emergency.hypothetical
    indicators = _indicator_values(text)
    new_inds = [v for v in indicators if v.lower() not in _known_evidence(state)]

    if wants_human(text):
        return ControllerDecision(
            HUMAN_REQUEST, run_triage=bool(fresh_harm),
            reasons=["explicit request for a human"] + (["emergency words present: Agent 1 runs for priority"] if fresh_harm else []),
        )

    if not fresh_harm and switch_request(text)[1]:
        return ControllerDecision(LANGUAGE_SWITCH, run_triage=False, reasons=["only asked to change the reply language"])

    if state.workflow_active:
        pending = state.pending_question
        if is_cancel(text) or is_confirm(text) or is_continue(text) or is_skip(text) or change_request(text) is not None:
            return ControllerDecision(WORKFLOW_CONTROL, run_triage=False, reasons=["Panic Mode control word"])
        if _SHOW_DRAFT_RE.search(text) and len(text) < 60:
            return ControllerDecision(WORKFLOW_CONTROL, run_triage=False, reasons=["asked to see the complaint draft"])
        if new_inds and pending != IncidentField.SUSPICIOUS_IDENTIFIERS:
            return ControllerDecision(
                WORKFLOW_EVIDENCE, run_triage=state.last_triage is None, run_investigation=True, new_indicators=new_inds,
                reasons=[f"new evidence during Panic Mode ({len(new_inds)} new link/number/ID); incident progress kept"],
            )
        return ControllerDecision(
            WORKFLOW_ANSWER, run_triage=False,
            reasons=[f"answer to the pending Panic Mode question ({pending.value if pending else state.workflow_status.value})"],
        )

    if fresh_harm:
        return ControllerDecision(
            EMERGENCY_REPORT, run_triage=True, new_indicators=new_inds,
            reasons=[f"emergency rules: {', '.join(sorted(s.value for s in fresh_harm))}"],
        )

    asked = state.facts.get("asked_about") or asked_about(last_assistant)
    if asked and len(text) <= 60 and not new_inds:
        if YES_RE.match(text) and not NO_RE.match(text):
            return ControllerDecision(
                HARM_CONFIRMED, run_triage=True, triage_message=_CONFIRM_TEXT.get(asked), asked_about=asked,
                reasons=[f"user answered YES to the bot's question about {_KIND_LABEL.get(asked, asked)}"],
            )
        if NO_RE.match(text):
            return ControllerDecision(
                FOLLOW_UP, run_triage=False, asked_about=asked,
                reasons=[f"user answered NO to the bot's question about {_KIND_LABEL.get(asked, asked)}"],
            )

    if new_inds:
        return ControllerDecision(
            NEW_EVIDENCE, run_triage=True, run_investigation=True, new_indicators=new_inds,
            reasons=[f"new link/number/ID to check ({len(new_inds)})"],
        )
    if _SMALLTALK_RE.match(text) and not emergency.signals:
        return ControllerDecision(SMALLTALK, run_triage=False, reasons=["small talk"])
    if (
        state.last_triage
        and last_assistant
        and "?" in last_assistant
        and len(text) <= 80
        and not emergency.signals
        and not indicators
    ):
        return ControllerDecision(FOLLOW_UP, run_triage=False, reasons=["short reply to the bot's question"])
    return ControllerDecision(NEW_MESSAGE, run_triage=True, reasons=["new message: needs triage"])


def neutral_triage(state: ConversationState, *, intent: Intent, route: Route, reason: str) -> TriageResult:
    """A no-signal TriageResult for turns where Agent 1 is skipped (never a copy of an old triage's signals)."""
    lang = Language.ENGLISH
    if state.language:
        try:
            lang = Language(state.language)
        except ValueError:
            lang = Language.ENGLISH
    return TriageResult(
        intent=intent,
        language=lang,
        urgency=Urgency.NORMAL,
        requires_investigation=False,
        requires_urgent_action=False,
        requires_clarification=False,
        confidence=1.0,
        reason=reason[:300],
        signals=[],
        route=route,
        classifier="deterministic_fallback",
        fallback_reason="agent1_skipped",
    )


def _add(items: list, values, limit: int = _MAX_LIST) -> list:
    out = list(items or [])
    for v in values:
        if v and v not in out:
            out.append(v)
    return out[-limit:]


def observe_user_message(
    facts: dict, message: str, decision: ControllerDecision, *, asked: str | None = None
) -> dict:
    """Update the conversation facts from one user message. Only what the text says; nothing is inferred."""
    asked = decision.asked_about or asked
    text = redact_secrets(message)
    facts = dict(facts or {})
    emergency = _assess(message)
    orgs = list(detect_impersonated_entities(text))
    for name in (n for pattern, n in _BANK_RES if pattern.search(text)):
        short = name.split(" (")[0].lower()
        if not any(o.lower().startswith(short) or short.startswith(o.lower()) for o in orgs + facts.get("organisations", [])):
            orgs.append(name)
    facts["organisations"] = _add(facts.get("organisations", []), orgs)
    facts["scammer_requests"] = _add(facts.get("scammer_requests", []), requested_kinds(message))
    denied = [_SIGNAL_KIND[s] for s in emergency.negated if s in _SIGNAL_KIND]
    confirmed = [_SIGNAL_KIND[s] for s in (emergency.signals - emergency.hypothetical) if s in _SIGNAL_KIND]
    if asked and decision.route == FOLLOW_UP and NO_RE.match(message.strip()):
        denied.append(asked)
    if asked and decision.route == HARM_CONFIRMED:
        confirmed.append(asked)
    facts["user_denied"] = [k for k in _add(facts.get("user_denied", []), denied) if k not in confirmed]
    facts["user_confirmed"] = _add(facts.get("user_confirmed", []), confirmed)
    facts["indicators"] = _add(facts.get("indicators", []), _indicator_values(message), limit=20)
    facts["last_route"] = decision.route
    return facts


def observe_reply(facts: dict, reply: str) -> dict:
    facts = dict(facts or {})
    facts["asked_about"] = asked_about(reply)
    return facts


def build_summary(state: ConversationState, max_chars: int = 600) -> str:
    """Compact, deterministic summary of what this conversation is about (for Agent 3 / Gemini context)."""
    f = state.facts or {}
    parts: list[str] = []
    if f.get("organisations"):
        parts.append("Organisations mentioned: " + ", ".join(f["organisations"][:5]) + ".")
    if f.get("scammer_requests"):
        parts.append("Scammer asked for: " + ", ".join(_KIND_LABEL.get(k, k) for k in f["scammer_requests"]) + ".")
    if f.get("user_denied"):
        parts.append("User said they did NOT do: " + ", ".join(_KIND_LABEL.get(k, k) for k in f["user_denied"]) + ".")
    if f.get("user_confirmed"):
        parts.append("User said this already happened: " + ", ".join(_KIND_LABEL.get(k, k) for k in f["user_confirmed"]) + ".")
    if f.get("indicators"):
        parts.append("Evidence shared: " + ", ".join(f["indicators"][-4:]) + ".")
    inv = state.last_investigation or {}
    if inv.get("verdict"):
        parts.append(f"Last scam check: {inv.get('verdict')} (risk {inv.get('risk_score')}, {inv.get('scam_category')}).")
    if state.workflow == "incident_collection":
        done = [k for k, v in state.collected.items() if v.status == "provided"]
        line = f"Incident report: {state.workflow_status.value}, {len(done)} details collected"
        if state.pending_question:
            line += f", waiting for: {state.pending_question.value}"
        parts.append(line + ".")
    if state.handoff_requested:
        parts.append("User asked for a human; a support case exists.")
    text = " ".join(parts)
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"
