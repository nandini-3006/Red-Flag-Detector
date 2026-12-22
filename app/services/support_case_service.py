"""IN SIMPLE WORDS:
Creates and manages human-support cases. When Agent 3 goes into Panic Mode or the user asks for a human,
this opens ONE case for that conversation (later messages update the same case), fills it with the chat,
Agent 1/2 results, Panic Mode details and the complaint draft, sets a priority and routes it to a team.
It also performs every support-agent action (claim, assign, priority, status, notes, incident edits) with
backend checks: who may do it, and which status changes are allowed. Every change is written to an audit log.
FLOW (automatic): Agent 3 turn -> open case for this conversation? update it : create it -> priority -> route
                  -> event log
FLOW (agents):    API -> load case + acting agent -> permission + transition checks -> change -> event log
WHAT'S INSIDE (technical, in easy words):
- sync_from_conversation(session, conversation, state, action, triage, investigation, message) -> case | None
  Called by services/agent3_service.py inside the conversation's locked transaction. Opens a case on
  HUMAN_HANDOFF or PANIC_MODE; updates an existing open case on every later message. A RESOLVED case is never
  reused: a new escalation opens a new case linked by previous_case_id. The case keeps the MOST URGENT Agent 1
  result (a later plain question never replaces the emergency triage).
- compute_priority(...) -> (CasePriority, reasons): critical = money lost / remote access in Panic Mode;
  high = credentials exposed, KNOWN_SCAM or urgent triage with a handoff, handoff during Panic Mode;
  medium = SUSPICIOUS verdict; low = plain request. Automation only raises priority, never lowers it, and never
  touches a priority a human set.
- class CaseActions(session, actor): claim, assign, set_priority, set_status, add_note, update_incident,
  reply_to_user (a message from the team to the user). Case creation, assignment, status changes and replies also
  queue the user's notification (services/case_notifications.py, same transaction, duplicate-safe).
  Raise PermissionDenied (403), InvalidTransition (409) or NotFound (404).
- list_cases(session, filters, page, page_size) -> (rows, total); overview(session) -> dict;
  _conversation_info(): includes Agent 3's conversation summary (LangGraph milestone).
  case_detail(session, case) -> CaseDetail; case_summary(case, ...) -> CaseSummary.
Used by services/agent3_service.py (automatic cases) and routes/support.py (support APIs)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import (
    CaseEvent,
    CaseNote,
    Conversation,
    ConversationMessage,
    SupportAgent,
    SupportCase,
    SupportTeam,
    as_utc,
)
from app.intelligence.taxonomy import detect_tactics, infer_categories
from app.schemas.agent3 import Action, ConversationState, FieldValue, IncidentField, WorkflowStatus
from app.schemas.support import (
    ALLOWED_TRANSITIONS,
    PRIORITY_RANK,
    CaseDetail,
    CasePriority,
    CaseStatus,
    CaseSummary,
    EventOut,
    IncidentUpdate,
    Industry,
    NoteOut,
)
from app.schemas.triage import Signal
from app.services.case_routing_service import GENERAL_SUPPORT, route_case
from app.services.complaint_generator import build_complaint
from app.services.industry_classifier import classify_industry
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

MAX_ORIGINAL_MESSAGES = 10
_MONEY = {Signal.FINANCIAL_LOSS.value, Signal.UNAUTHORIZED_TRANSACTION.value}
_SEVERE = {Signal.REMOTE_ACCESS_INSTALLED.value, Signal.ACCOUNT_COMPROMISED.value}
_CREDENTIALS = {
    Signal.OTP_DISCLOSED.value, Signal.UPI_PIN_DISCLOSED.value, Signal.CARD_COMPROMISED.value,
    Signal.BANKING_CREDENTIALS_DISCLOSED.value, Signal.CREDENTIALS_DISCLOSED.value,
}


class PermissionDenied(Exception):
    pass


class InvalidTransition(Exception):
    pass


class NotFound(Exception):
    pass


def _notify():
    from app.services import case_notifications  # late import: case_notifications imports case_ref from here

    return case_notifications


def _now() -> datetime:
    return datetime.now(timezone.utc)


def case_ref(case_id: int) -> str:
    return f"RFD-{case_id:06d}"


def _event(session: Session, case: SupportCase, actor: str, event_type: str, **details) -> None:
    session.add(CaseEvent(case_id=case.id, actor=actor[:64], event_type=event_type, details=details))


# ---------------------------------------------------------------- priority


def compute_priority(
    *, action: Action | None, state: ConversationState | None, triage: dict | None, investigation: dict | None
) -> tuple[CasePriority, list[str]]:
    signals = set((triage or {}).get("signals") or [])
    reasons: list[str] = []
    panic = state is not None and state.workflow == "incident_collection"
    amount = state.collected.get(IncidentField.AMOUNT_LOST.value) if state else None
    money_reported = bool(signals & _MONEY) or (
        amount is not None and amount.status == "provided" and (amount.value or "").lower() not in ("", "none")
    )
    if panic and money_reported:
        reasons.append("Panic Mode: user reports money lost")
        return CasePriority.CRITICAL, reasons
    if panic and signals & _SEVERE:
        reasons.append("Panic Mode: remote-access app or account takeover reported")
        return CasePriority.CRITICAL, reasons
    verdict = (investigation or {}).get("verdict")
    urgency = (triage or {}).get("urgency")
    if panic:
        reasons.append("Panic Mode: credentials or sensitive details exposed")
        return CasePriority.HIGH, reasons
    if state is not None and state.workflow_active and action == Action.HUMAN_HANDOFF:
        reasons.append("human requested during an incident workflow")
        return CasePriority.HIGH, reasons
    if verdict == "KNOWN_SCAM" or urgency in ("high", "critical") or signals & _CREDENTIALS:
        reasons.append(f"human requested; verdict={verdict or 'n/a'}, urgency={urgency or 'n/a'}")
        return CasePriority.HIGH, reasons
    if verdict == "SUSPICIOUS":
        reasons.append("human requested about a suspicious message")
        return CasePriority.MEDIUM, reasons
    reasons.append("human support requested")
    return CasePriority.LOW, reasons


def _raise_priority(case: SupportCase, new: CasePriority) -> bool:
    if case.priority_locked:
        return False
    current = CasePriority(case.priority) if case.priority in CasePriority._value2member_map_ else CasePriority.LOW
    if PRIORITY_RANK[new] < PRIORITY_RANK[current]:
        case.priority = new.value
        case.priority_rank = PRIORITY_RANK[new]
        return True
    return False


# ---------------------------------------------------------------- automatic creation / update


def _category(investigation: dict | None, texts: list[str]) -> str:
    cat = (investigation or {}).get("scam_category")
    if cat and cat not in ("unknown", "other"):
        return cat
    joined = " ".join(texts).lower()
    if not joined.strip():
        return cat or "unknown"
    tactics = {h.tactic for h in detect_tactics(joined)}
    cats = infer_categories(joined, tactics)
    return cats[0].value if cats else (cat or "unknown")


def _evidence(state: ConversationState, investigation: dict | None) -> dict:
    ids = state.collected.get(IncidentField.SUSPICIOUS_IDENTIFIERS.value)
    reports = [
        {k: r.get(k) for k in ("record_id", "title", "source_name", "verification_status", "url", "published_at", "match_type", "similarity")}
        for r in (investigation or {}).get("matched_reports") or []
    ][:8]
    return {
        "user_supplied_identifiers": [x.strip() for x in (ids.value or "").split(";") if x.strip()] if ids and ids.value else [],
        "verdict": (investigation or {}).get("verdict"),
        "risk_score": (investigation or {}).get("risk_score"),
        "warning_signs": (investigation or {}).get("warning_signs") or [],
        "matched_reports": reports,
        "note": "References to stored intelligence records (intel_records.id); user-supplied identifiers are unverified.",
    }


_URGENCY_RANK = {"normal": 0, "high": 1, "critical": 2}


def _urgency_rank(triage: dict | None) -> int:
    return _URGENCY_RANK.get((triage or {}).get("urgency") or "normal", 0) if triage else -1


def _panic(state: ConversationState, triage: dict | None) -> dict | None:
    if state.workflow != "incident_collection":
        return None
    return {
        "workflow_status": state.workflow_status.value,
        "pending_question": state.pending_question.value if state.pending_question else None,
        "collected": {k: v.model_dump() for k, v in state.collected.items()},
        "missing": [m.value for m in state.missing],
        "signals": (triage or {}).get("signals") or [],
    }


def _suspicious_history(session: Session, conversation_id: int) -> list[dict]:
    rows = session.execute(
        select(ConversationMessage.text, ConversationMessage.created_at, ConversationMessage.investigation)
        .where(
            ConversationMessage.conversation_id == conversation_id,
            ConversationMessage.role == "user",
            ConversationMessage.investigation.is_not(None),
        )
        .order_by(ConversationMessage.id.desc())
        .limit(5)
    ).all()
    return [
        {"kind": "suspicious_message", "text": r.text[:2000], "at": as_utc(r.created_at).isoformat() if r.created_at else None,
         "verdict": (r.investigation or {}).get("verdict")}
        for r in reversed(rows)
    ]


def sync_from_conversation(
    session: Session,
    *,
    conversation: Conversation,
    state: ConversationState,
    action: Action,
    triage: dict | None,
    investigation: dict | None,
    message: str,
) -> SupportCase | None:
    open_case = session.execute(
        select(SupportCase).where(SupportCase.open_key == conversation.id).with_for_update()
    ).scalar_one_or_none()
    escalates = action in (Action.HUMAN_HANDOFF, Action.PANIC_MODE)
    if open_case is None and not escalates:
        return None

    redacted = redact_secrets(message)[:2000]
    now = _now()
    if open_case is None:
        previous = session.execute(
            select(SupportCase.id).where(SupportCase.conversation_id == conversation.id).order_by(SupportCase.id.desc()).limit(1)
        ).scalar_one_or_none()
        priority, reasons = compute_priority(action=action, state=state, triage=triage, investigation=investigation)
        originals = _suspicious_history(session, conversation.id)
        kind = "handoff_request" if action == Action.HUMAN_HANDOFF else "incident_report"
        originals.append({"kind": kind, "text": redacted, "at": now.isoformat()})
        texts = [o["text"] for o in originals]
        collected_text = " ".join(v.value or "" for v in state.collected.values())
        category = _category(investigation or state.last_investigation, texts + [collected_text])
        industry = classify_industry(category, " ".join(texts) + " " + collected_text)
        case = SupportCase(
            conversation_id=conversation.id,
            open_key=conversation.id,
            previous_case_id=previous,
            source="human_handoff" if action == Action.HUMAN_HANDOFF else "panic_mode",
            status=CaseStatus.NEW.value,
            priority=priority.value,
            priority_rank=PRIORITY_RANK[priority],
            escalation_reason="; ".join(reasons)[:400],
            scam_category=category,
            industry=industry.value,
            contact={
                "channel": conversation.channel,
                "user_ref": conversation.user_ref,  # salted hash; the phone number is not stored
                "language": state.language,
                "how_to_reach": "Reply through the bot conversation (Kipps). No phone number is stored.",
            },
            original_messages=originals[-MAX_ORIGINAL_MESSAGES:],
            evidence=_evidence(state, investigation or state.last_investigation),
            triage=triage,
            investigation=investigation or state.last_investigation,
            verdict=(investigation or state.last_investigation or {}).get("verdict"),
            risk_score=(investigation or state.last_investigation or {}).get("risk_score"),
            panic=_panic(state, triage),
            complaint_draft=state.complaint_draft,
            routing={},
        )
        session.add(case)
        session.flush()
        decision = route_case(session, case.industry, case.scam_category)
        case.team_id = decision.team.id
        case.routing = decision.as_dict()
        _event(session, case, "system", "created", source=case.source, priority=case.priority, reasons=reasons)
        _event(session, case, "system", "routed", **decision.as_dict())
        _notify().on_case_created(session, case, get_settings(), now)
        logger.info("support_case_created case_id=%s priority=%s team=%s", case.id, case.priority, decision.team.code)
        return case

    # ---- update the existing open case (no new case per message)
    case = open_case
    changes: dict = {}
    if investigation:
        case.investigation = investigation
        case.verdict = investigation.get("verdict")
        case.risk_score = investigation.get("risk_score")
        case.evidence = _evidence(state, investigation)
        originals = list(case.original_messages or [])
        originals.append({"kind": "suspicious_message", "text": redacted, "at": now.isoformat(), "verdict": investigation.get("verdict")})
        case.original_messages = originals[-MAX_ORIGINAL_MESSAGES:]
        changes["new_suspicious_message"] = True
    elif state.workflow == "incident_collection":
        case.evidence = _evidence(state, case.investigation)
    if action == Action.HUMAN_HANDOFF:
        originals = list(case.original_messages or [])
        originals.append({"kind": "handoff_request", "text": redacted, "at": now.isoformat()})
        case.original_messages = originals[-MAX_ORIGINAL_MESSAGES:]
        changes["handoff_requested_again"] = True
    if triage and _urgency_rank(triage) >= _urgency_rank(case.triage):
        case.triage = triage  # a later, less urgent message (e.g. "send me the link") never hides the emergency
    new_panic = _panic(state, case.triage)
    if new_panic and new_panic != case.panic:
        old_status = (case.panic or {}).get("workflow_status")
        case.panic = new_panic
        if old_status != new_panic["workflow_status"]:
            changes["panic_status"] = [old_status, new_panic["workflow_status"]]
        else:
            changes["panic_details_updated"] = True
    if state.language and (case.contact or {}).get("language") != state.language:
        case.contact = {**(case.contact or {}), "language": state.language}  # notifications + follow-ups use this
        changes["language"] = state.language
    if state.complaint_draft and state.complaint_draft != case.complaint_draft:
        case.complaint_draft = state.complaint_draft
        changes["complaint_draft_updated"] = state.complaint_draft.get("status")
    if escalates or investigation:
        priority, reasons = compute_priority(action=action, state=state, triage=triage, investigation=investigation or case.investigation)
        if _raise_priority(case, priority):
            case.escalation_reason = ("; ".join(reasons) + " | " + (case.escalation_reason or ""))[:400]
            changes["priority_raised"] = priority.value
    if case.status == CaseStatus.NEW.value and case.assigned_agent_id is None and changes.get("new_suspicious_message"):
        texts = [o.get("text", "") for o in case.original_messages or []]
        category = _category(case.investigation, texts)
        industry = classify_industry(category, " ".join(texts))
        if category != case.scam_category or industry.value != case.industry:
            case.scam_category, case.industry = category, industry.value
            decision = route_case(session, case.industry, case.scam_category)
            if decision.team.id != case.team_id:
                case.team_id = decision.team.id
                case.routing = decision.as_dict()
                _event(session, case, "system", "rerouted", **decision.as_dict())
    if changes:
        _event(session, case, "system", "updated_from_conversation", **changes)
    case.updated_at = now
    return case


# ---------------------------------------------------------------- serialization


def _lookup(session: Session, case: SupportCase) -> tuple[str | None, str | None]:
    team = session.get(SupportTeam, case.team_id) if case.team_id else None
    agent = session.get(SupportAgent, case.assigned_agent_id) if case.assigned_agent_id else None
    return (team.code if team else None), (agent.handle if agent else None)


def _is_panic(case: SupportCase) -> bool:
    return bool(case.panic) and (case.panic or {}).get("workflow_status") != "support_entered"


def case_summary(session: Session, case: SupportCase) -> CaseSummary:
    team_code, agent_handle = _lookup(session, case)
    return CaseSummary(
        id=case.id,
        case_ref=case_ref(case.id),
        status=CaseStatus(case.status),
        priority=CasePriority(case.priority),
        escalation_reason=case.escalation_reason or "",
        source=case.source,
        scam_category=case.scam_category,
        industry=case.industry,
        team_code=team_code,
        assigned_agent=agent_handle,
        verdict=case.verdict,
        risk_score=case.risk_score,
        panic_mode=_is_panic(case),
        is_demo=bool(case.is_demo),
        created_at=as_utc(case.created_at),
        updated_at=as_utc(case.updated_at),
    )


def case_detail(session: Session, case: SupportCase) -> CaseDetail:
    summary = case_summary(session, case)
    notes = session.execute(select(CaseNote).where(CaseNote.case_id == case.id).order_by(CaseNote.id)).scalars().all()
    authors = {a.id: a.handle for a in session.execute(select(SupportAgent)).scalars()}
    events = session.execute(select(CaseEvent).where(CaseEvent.case_id == case.id).order_by(CaseEvent.id)).scalars().all()
    return CaseDetail(
        **summary.model_dump(),
        conversation_id=case.conversation_id,
        contact=case.contact or {},
        original_messages=list(case.original_messages or []),
        evidence=case.evidence or {},
        triage=case.triage,
        investigation=case.investigation,
        panic=case.panic,
        complaint_draft=case.complaint_draft,
        routing=case.routing or {},
        previous_case_id=case.previous_case_id,
        resolution_note=case.resolution_note,
        first_assigned_at=as_utc(case.first_assigned_at),
        resolved_at=as_utc(case.resolved_at),
        notes=[NoteOut(id=n.id, author=authors.get(n.author_agent_id, "unknown"), body=n.body, created_at=as_utc(n.created_at)) for n in notes],
        events=[EventOut(id=e.id, actor=e.actor, event_type=e.event_type, details=e.details or {}, created_at=as_utc(e.created_at)) for e in events],
        indicators=_case_indicators(case),
        conversation_info=_conversation_info(session, case),
        follow_up=case.follow_up,
        notifications=_notifications(session, case),
    )


def _notifications(session: Session, case: SupportCase) -> list[dict]:
    from app.db.models import CaseNotification
    from app.services.case_notifications import notification_out

    rows = session.execute(select(CaseNotification).where(CaseNotification.case_id == case.id).order_by(CaseNotification.id)).scalars()
    return [notification_out(r) for r in rows]


def _case_indicators(case: SupportCase) -> list[dict]:
    """Links, phone numbers, UPI ids ... found in the case's (already redacted) messages. Unverified leads."""
    from app.intelligence.indicators import extract_indicators

    seen: dict[tuple[str, str], dict] = {}
    for msg in case.original_messages or []:
        for ind in extract_indicators(str(msg.get("text") or "")):
            key = (ind.kind.value, ind.normalized)
            if key not in seen:
                seen[key] = {"kind": ind.kind.value, "value": ind.value, "normalized": ind.normalized,
                             "risk_notes": list(ind.risk_notes), "official_domain": ind.is_official}
    return list(seen.values())[:30]


def _conversation_info(session: Session, case: SupportCase) -> dict | None:
    if case.conversation_id is None:
        return None
    conv = session.get(Conversation, case.conversation_id)
    if conv is None:
        return None
    return {
        "channel": conv.channel,
        "language": conv.language,
        "message_count": conv.message_count,
        "workflow": conv.workflow,
        "workflow_status": conv.workflow_status,
        "pending_question": conv.pending_question,
        "current_action": conv.current_action,
        "handoff_requested_at": as_utc(conv.handoff_requested_at),
        "started_at": as_utc(conv.created_at),
        "last_activity_at": as_utc(conv.updated_at),
        # LangGraph milestone: Agent 3's deterministic conversation summary (facts, no secrets).
        "summary": conv.summary,
    }


# ---------------------------------------------------------------- listing / overview


def list_cases(
    session: Session,
    *,
    status: str | None = None,
    priority: str | None = None,
    industry: str | None = None,
    category: str | None = None,
    team: str | None = None,
    assigned: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[SupportCase], int]:
    q = select(SupportCase)
    if status:
        q = q.where(SupportCase.status == status)
    if priority:
        q = q.where(SupportCase.priority == priority)
    if industry:
        q = q.where(SupportCase.industry == industry)
    if category:
        q = q.where(SupportCase.scam_category == category)
    if team:
        q = q.join(SupportTeam, SupportTeam.id == SupportCase.team_id).where(SupportTeam.code == team)
    if assigned == "unassigned":
        q = q.where(SupportCase.assigned_agent_id.is_(None))
    elif assigned:
        q = q.join(SupportAgent, SupportAgent.id == SupportCase.assigned_agent_id).where(SupportAgent.handle == assigned)
    total = session.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    rows = session.execute(
        q.order_by(SupportCase.priority_rank, SupportCase.created_at, SupportCase.id).offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()
    return list(rows), int(total)


def overview(session: Session) -> dict:
    now = _now()
    cases = session.execute(select(SupportCase)).scalars().all()
    teams = {t.id: t.code for t in session.execute(select(SupportTeam)).scalars()}
    by_status: dict[str, int] = {s.value: 0 for s in CaseStatus}
    by_priority: dict[str, int] = {p.value: 0 for p in CasePriority}
    by_industry: dict[str, int] = {}
    by_team: dict[str, int] = {}
    unassigned = panic_open = resolved_7d = 0
    oldest: datetime | None = None
    for c in cases:
        by_status[c.status] = by_status.get(c.status, 0) + 1
        if c.status == CaseStatus.RESOLVED.value:
            if c.resolved_at and as_utc(c.resolved_at) >= now - timedelta(days=7):
                resolved_7d += 1
            continue
        by_priority[c.priority] = by_priority.get(c.priority, 0) + 1
        by_industry[c.industry] = by_industry.get(c.industry, 0) + 1
        code = teams.get(c.team_id, "unrouted")
        by_team[code] = by_team.get(code, 0) + 1
        unassigned += c.assigned_agent_id is None
        panic_open += _is_panic(c)
        created = as_utc(c.created_at)
        if oldest is None or created < oldest:
            oldest = created
    return {
        "total_cases": len(cases),
        "by_status": by_status,
        "by_priority_open": by_priority,
        "by_industry_open": dict(sorted(by_industry.items())),
        "by_team_open": dict(sorted(by_team.items())),
        "unassigned_open": unassigned,
        "panic_mode_open": panic_open,
        "oldest_open_case_age_hours": round((now - oldest).total_seconds() / 3600, 2) if oldest else None,
        "resolved_last_7_days": resolved_7d,
        "generated_at": now,
    }


# ---------------------------------------------------------------- human actions


class CaseActions:
    """Every human action on a case. Permission and transition rules live here, not in any frontend."""

    def __init__(self, session: Session, actor: SupportAgent) -> None:
        self.s = session
        self.actor = actor

    @property
    def is_supervisor(self) -> bool:
        return self.actor.role == "supervisor"

    def load(self, case_id: int, *, lock: bool = True) -> SupportCase:
        q = select(SupportCase).where(SupportCase.id == case_id)
        if lock:
            q = q.with_for_update()
        case = self.s.execute(q).scalar_one_or_none()
        if case is None:
            raise NotFound(f"case {case_id} not found")
        return case

    def _team_code(self, case: SupportCase) -> str | None:
        team = self.s.get(SupportTeam, case.team_id) if case.team_id else None
        return team.code if team else None

    def _require_owner(self, case: SupportCase, what: str) -> None:
        if self.is_supervisor or case.assigned_agent_id == self.actor.id:
            return
        raise PermissionDenied(f"only the assigned agent or a supervisor can {what}")

    def _require_team_member(self, case: SupportCase, what: str) -> None:
        if self.is_supervisor or case.assigned_agent_id == self.actor.id:
            return
        if case.team_id is not None and self.actor.team_id == case.team_id:
            return
        if self._team_code(case) == GENERAL_SUPPORT:
            return  # the fallback queue is open to every agent
        raise PermissionDenied(f"only members of the case's team or a supervisor can {what}")

    def claim(self, case_id: int) -> SupportCase:
        case = self.load(case_id)
        if case.status == CaseStatus.RESOLVED.value:
            raise InvalidTransition("a resolved case cannot be claimed; reopen it first")
        if case.assigned_agent_id is not None:
            if case.assigned_agent_id == self.actor.id:
                return case
            raise InvalidTransition("case is already assigned; ask a supervisor to reassign it")
        self._require_team_member(case, "claim this case")
        case.assigned_agent_id = self.actor.id
        case.first_assigned_at = case.first_assigned_at or _now()
        old = case.status
        if case.status == CaseStatus.NEW.value:
            case.status = CaseStatus.IN_PROGRESS.value
        _event(self.s, case, self.actor.handle, "claimed", status=[old, case.status])
        _notify().on_assigned(self.s, case, get_settings(), old)
        return case

    def assign(self, case_id: int, agent_handle: str | None, team_code: str | None, reason: str) -> SupportCase:
        case = self.load(case_id)
        status_before = case.status
        if case.status == CaseStatus.RESOLVED.value:
            raise InvalidTransition("a resolved case cannot be assigned; reopen it first")
        releasing_self = agent_handle is None and team_code is None and case.assigned_agent_id == self.actor.id
        if not (self.is_supervisor or releasing_self):
            raise PermissionDenied("only a supervisor can assign or reassign cases (agents may only release their own)")
        details: dict = {"reason": reason}
        if team_code is not None:
            team = self.s.execute(select(SupportTeam).where(SupportTeam.code == team_code, SupportTeam.active.is_(True))).scalar_one_or_none()
            if team is None:
                raise NotFound(f"active team {team_code} not found")
            if team.id != case.team_id:
                details["team"] = [self._team_code(case), team.code]
                case.team_id = team.id
                case.routing = {**(case.routing or {}), "manual_team": team.code, "manual_by": self.actor.handle}
                if agent_handle is None and case.assigned_agent_id is not None:
                    agent_handle = None  # moving team without a named agent unassigns
                    details["unassigned_because_team_changed"] = True
                    case.assigned_agent_id = None
        old_agent = case.assigned_agent_id
        if agent_handle is not None:
            agent = self.s.execute(select(SupportAgent).where(SupportAgent.handle == agent_handle, SupportAgent.active.is_(True))).scalar_one_or_none()
            if agent is None:
                raise NotFound(f"active agent {agent_handle} not found")
            if agent.role != "supervisor" and agent.team_id != case.team_id and self._team_code(case) != GENERAL_SUPPORT:
                raise InvalidTransition(f"{agent_handle} is not in the case's team; move the case to their team first")
            case.assigned_agent_id = agent.id
            case.first_assigned_at = case.first_assigned_at or _now()
            if case.status == CaseStatus.NEW.value:
                case.status = CaseStatus.IN_PROGRESS.value
        elif team_code is None:
            case.assigned_agent_id = None
            if case.status == CaseStatus.IN_PROGRESS.value:
                case.status = CaseStatus.NEW.value
        if case.assigned_agent_id is None and case.status == CaseStatus.IN_PROGRESS.value:
            case.status = CaseStatus.NEW.value
        details["agent"] = [old_agent, case.assigned_agent_id]
        _event(self.s, case, self.actor.handle, "reassigned" if old_agent else "assigned", **details)
        if case.assigned_agent_id is not None and case.assigned_agent_id != old_agent:
            _notify().on_assigned(self.s, case, get_settings(), status_before)
        return case

    def set_priority(self, case_id: int, priority: CasePriority, reason: str) -> SupportCase:
        case = self.load(case_id)
        self._require_owner(case, "change priority")
        old = case.priority
        case.priority = priority.value
        case.priority_rank = PRIORITY_RANK[priority]
        case.priority_locked = True
        _event(self.s, case, self.actor.handle, "priority_changed", priority=[old, priority.value], reason=reason)
        return case

    def set_status(self, case_id: int, status: CaseStatus, note: str) -> SupportCase:
        case = self.load(case_id)
        current = CaseStatus(case.status)
        if status == current:
            return case
        if status not in ALLOWED_TRANSITIONS[current]:
            raise InvalidTransition(f"{current.value} -> {status.value} is not allowed")
        self._require_owner(case, "change status")
        if status == CaseStatus.IN_PROGRESS and case.assigned_agent_id is None:
            raise InvalidTransition("assign or claim the case before setting IN_PROGRESS")
        if status == CaseStatus.RESOLVED:
            if len(note.strip()) < 5:
                raise InvalidTransition("a resolution note (at least 5 characters) is required to resolve a case")
            case.resolution_note = note.strip()[:2000]
            case.resolved_at = _now()
            case.open_key = None  # a later escalation in this conversation opens a new case
        if current == CaseStatus.RESOLVED:  # reopen
            if case.conversation_id is not None:
                other = self.s.execute(select(SupportCase.id).where(SupportCase.open_key == case.conversation_id)).scalar_one_or_none()
                if other is not None:
                    raise InvalidTransition(f"conversation already has open case {case_ref(other)}; work on that case instead")
            case.open_key = case.conversation_id
            case.resolved_at = None
        if status == CaseStatus.NEW:
            case.assigned_agent_id = None
        case.status = status.value
        _event(self.s, case, self.actor.handle, "status_changed", status=[current.value, status.value], note=note[:500])
        _notify().on_status(self.s, case, get_settings(), current.value, status.value, _now())
        return case

    def reply_to_user(self, case_id: int, message: str) -> SupportCase:
        """A message from the support team to the user ('You have received an update on your case')."""
        case = self.load(case_id)
        self._require_team_member(case, "message the user")
        if case.status == CaseStatus.RESOLVED.value:
            raise InvalidTransition("reopen the case before messaging the user")
        if len(message.strip()) < 2:
            raise InvalidTransition("the message is empty")
        _notify().human_reply(self.s, case, get_settings(), self.actor.handle, message)
        case.updated_at = _now()
        return case

    def add_note(self, case_id: int, body: str) -> CaseNote:
        case = self.load(case_id)
        self._require_team_member(case, "add notes")
        note = CaseNote(case_id=case.id, author_agent_id=self.actor.id, body=redact_secrets(body.strip())[:4000])
        self.s.add(note)
        self.s.flush()
        _event(self.s, case, self.actor.handle, "note_added", note_id=note.id)
        case.updated_at = _now()
        return note

    def update_incident(self, case_id: int, update: IncidentUpdate) -> SupportCase:
        case = self.load(case_id)
        self._require_owner(case, "edit incident information")
        if case.status == CaseStatus.RESOLVED.value:
            raise InvalidTransition("reopen the case before editing it")
        data = update.model_dump(exclude_unset=True)
        reroute = data.pop("reroute", False)
        changed: dict = {}
        panic = dict(case.panic or {"workflow_status": "support_entered", "collected": {}, "missing": [], "signals": []})
        collected = dict(panic.get("collected") or {})
        for field in IncidentField:
            if field.value in data:
                value = data.pop(field.value)
                value = redact_secrets(value.strip())[:1500] if value else None
                collected[field.value] = FieldValue(value=value, status="provided" if value else "skipped").model_dump() | {"source": "support_agent"}
                changed[field.value] = value
        if changed:
            panic["collected"] = collected
            case.panic = panic
            fv = {k: FieldValue(value=v.get("value"), status=v.get("status", "provided")) for k, v in collected.items() if k in IncidentField._value2member_map_}
            draft = build_complaint(fv, case.investigation).model_dump()
            draft["edited_by_support"] = self.actor.handle
            case.complaint_draft = draft
        if "scam_category" in data and data["scam_category"]:
            changed["scam_category"] = [case.scam_category, data["scam_category"]]
            case.scam_category = data["scam_category"]
        if "industry" in data and data["industry"]:
            ind = data["industry"].value if isinstance(data["industry"], Industry) else str(data["industry"])
            changed["industry"] = [case.industry, ind]
            case.industry = ind
        if reroute:
            if not (self.is_supervisor or case.status == CaseStatus.NEW.value or case.assigned_agent_id == self.actor.id):
                raise PermissionDenied("rerouting needs a supervisor or the assigned agent")
            decision = route_case(self.s, case.industry, case.scam_category)
            if decision.team.id != case.team_id:
                case.team_id = decision.team.id
                case.routing = decision.as_dict()
                case.assigned_agent_id = None
                if case.status == CaseStatus.IN_PROGRESS.value:
                    case.status = CaseStatus.NEW.value
                changed["rerouted_to"] = decision.team.code
        if changed:
            _event(self.s, case, self.actor.handle, "incident_updated", **changed)
        case.updated_at = _now()
        return case


def conversation_messages(session: Session, case: SupportCase, page: int, page_size: int) -> tuple[list[ConversationMessage], int]:
    if case.conversation_id is None:
        return [], 0
    q = select(ConversationMessage).where(ConversationMessage.conversation_id == case.conversation_id)
    total = session.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    rows = session.execute(q.order_by(ConversationMessage.id).offset((page - 1) * page_size).limit(page_size)).scalars().all()
    return list(rows), int(total)


__all__ = [
    "CaseActions", "InvalidTransition", "NotFound", "PermissionDenied", "case_detail", "case_ref", "case_summary",
    "compute_priority", "conversation_messages", "list_cases", "overview", "sync_from_conversation", "WorkflowStatus",
]
