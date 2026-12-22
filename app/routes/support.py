"""IN SIMPLE WORDS:
The web API that human support agents (and the dashboard) use to work on cases that Agent 3 opened, when a
user entered Panic Mode or asked for a human. Agents can list and open cases, claim them, assign them, change
priority / status, write internal notes and correct incident details. Every rule (who may do what, which
status change is allowed) is checked here on the server, never trusted to the browser.
FLOW: request -> switch on? (else 404) -> X-Support-Key correct? (503 / 401) -> X-Support-Agent known? (403)
      -> support_case_service (list / detail / CaseActions) -> JSON  (403 / 404 / 409 on rule errors)
WHAT'S INSIDE (technical, in easy words):
- ACCESS CONTROL (demo-level, there is no user login system yet):
  SUPPORT_API_ENABLED=false -> every endpoint returns 404. SUPPORT_API_KEY must be set (else 503); callers send
  it in X-Support-Key (401 if wrong, compared with hmac.compare_digest). X-Support-Agent = handle of an active
  support_agents row (403 if unknown); its role (agent | supervisor) and team drive the permission checks.
  The key is shared, so the handle is trusted: fine for a hackathon demo, NOT for production (needs per-agent
  login, e.g. OIDC / SSO).
- ENDPOINTS (prefix /api/v1/support):
  GET   /overview                      queue statistics (dashboard KPIs)
  GET   /cases                         paginated list; filters status, priority, industry, category,
                                       team, assigned (handle | "unassigned" | "me")
  GET   /cases/{id}                    full case (evidence, triage, investigation, panic, complaint, notes, audit)
  GET   /cases/{id}/conversation       the stored (redacted) WhatsApp conversation, paginated
  POST  /cases/{id}/claim              take an unassigned case
  POST  /cases/{id}/assign             assign / reassign / unassign / move team (supervisor; agents may release)
  POST  /cases/{id}/priority           change priority (owner or supervisor; locks automatic raises)
  POST  /cases/{id}/status             NEW / IN_PROGRESS / RESOLVED with transition rules (409 if invalid)
  POST  /cases/{id}/notes              internal note (never sent to the user; secrets redacted)
  POST  /cases/{id}/reply              message TO the user (team member / supervisor); queued as the
                                       "You have received an update on your case" notification
  PATCH /cases/{id}/incident           correct incident details / category / industry, optional reroute
  GET   /teams, /agents, /me           routing teams (all labelled DEMO) and agents
  GET   /meta                          filter options (statuses, priorities, industries, categories)
  GET   /observations                  recent user-reported observations (unverified), filters
  GET   /trends                        latest stored trend report; ?refresh=true recomputes and stores one
- Every write endpoint commits BEFORE it answers (_committed): FastAPI runs get_session's own commit only after
  the response is sent, so the next click could otherwise see old data.
Called by: dashboard/server.py (Milestone 3, which adds the key server-side), curl, or TestClient.
Uses services/support_case_service.py (all case logic) and services/case_routing_service.py (teams)."""

from __future__ import annotations

import hmac
import logging
import math
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import SupportAgent, SupportCase, SupportTeam, UserObservation, as_utc
from app.intelligence.runtime import get_runtime
from app.intelligence.trend_detector import build_report, latest_snapshot, save_snapshot
from app.schemas.support import (
    AgentOut,
    AssignRequest,
    CaseDetail,
    CaseListPage,
    CasePriority,
    ALLOWED_TRANSITIONS,
    CaseStatus,
    ConversationMessageOut,
    MetaOut,
    ConversationOut,
    IncidentUpdate,
    Industry,
    NoteCreate,
    NoteOut,
    OverviewOut,
    PriorityUpdate,
    StatusUpdate,
    TeamOut,
    UserReply,
)
from app.services.case_routing_service import ensure_demo_seed
from app.services.support_case_service import (
    CaseActions,
    InvalidTransition,
    NotFound,
    PermissionDenied,
    case_detail,
    case_summary,
    conversation_messages,
    list_cases,
    overview,
)


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/support", tags=["support"])

_seeded = False


def get_session(settings: Settings = Depends(get_settings)) -> Iterator[Session]:
    if not settings.support_api_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    runtime = get_runtime()
    if runtime.db is None:
        raise HTTPException(status_code=503, detail="Support database is not configured")
    global _seeded
    if not _seeded:  # first request: make sure the support tables exist (checkfirst; never alters existing ones)
        from app.db.models import Base, CaseEvent, CaseNote, CaseNotification, SupportTeam as _T, SupportAgent as _A, SupportCase as _C, TrendSnapshot

        Base.metadata.create_all(
            runtime.db.engine, tables=[m.__table__ for m in (_T, _A, _C, CaseNote, CaseEvent, CaseNotification, TrendSnapshot)], checkfirst=True
        )
    with runtime.db.session() as session:
        if settings.support_seed_demo_teams and not _seeded:
            ensure_demo_seed(session)
            session.flush()
            _seeded = True
        yield session


def current_agent(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    x_support_key: str | None = Header(default=None),
    x_support_agent: str | None = Header(default=None),
) -> SupportAgent:
    configured = settings.support_api_key.get_secret_value() if settings.support_api_key else ""
    if not configured:
        raise HTTPException(status_code=503, detail="SUPPORT_API_KEY is not configured")
    if not x_support_key or not hmac.compare_digest(x_support_key.encode(), configured.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Support-Key")
    handle = (x_support_agent or "").strip().lower()
    agent = session.execute(select(SupportAgent).where(SupportAgent.handle == handle)).scalar_one_or_none() if handle else None
    if agent is None or not agent.active:
        raise HTTPException(status_code=403, detail="Unknown or inactive support agent (X-Support-Agent)")
    return agent


def _run(fn):
    try:
        return fn()
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


def _committed(session: Session, response):
    """Commit BEFORE answering. get_session's own commit runs only after FastAPI has sent the response, so without
    this a fast next request (e.g. Claim then Priority) could read the old row, and a failed commit would still
    have answered 200. The response is built first, then committed; a commit error becomes a 500."""
    session.flush()
    session.commit()
    return response


def _agent_out(session: Session, a: SupportAgent) -> AgentOut:
    team = session.get(SupportTeam, a.team_id) if a.team_id else None
    return AgentOut(handle=a.handle, display_name=a.display_name, team_code=team.code if team else None, role=a.role, is_demo=a.is_demo)


# ---------------------------------------------------------------- read endpoints


@router.get("/me", response_model=AgentOut)
def me(agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> AgentOut:
    return _agent_out(session, agent)


@router.get("/meta", response_model=MetaOut)
def get_meta(agent: SupportAgent = Depends(current_agent)) -> MetaOut:
    from app.schemas.agent3 import IncidentField
    from app.schemas.intelligence import ScamCategory

    return MetaOut(
        statuses=[s.value for s in CaseStatus],
        priorities=[p.value for p in CasePriority],
        industries=[i.value for i in Industry],
        categories=[c.value for c in ScamCategory],
        incident_fields=[f.value for f in IncidentField],
        transitions={k.value: sorted(v.value for v in vals) for k, vals in ALLOWED_TRANSITIONS.items()},
    )


@router.get("/overview", response_model=OverviewOut)
def get_overview(agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> OverviewOut:
    return OverviewOut(**overview(session))


@router.get("/cases", response_model=CaseListPage)
def get_cases(
    status: CaseStatus | None = None,
    priority: CasePriority | None = None,
    industry: Industry | None = None,
    category: str | None = Query(default=None, max_length=40),
    team: str | None = Query(default=None, max_length=64),
    assigned: str | None = Query(default=None, max_length=64, description='agent handle, "me" or "unassigned"'),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    agent: SupportAgent = Depends(current_agent),
    session: Session = Depends(get_session),
) -> CaseListPage:
    if assigned == "me":
        assigned = agent.handle
    rows, total = list_cases(
        session,
        status=status.value if status else None,
        priority=priority.value if priority else None,
        industry=industry.value if industry else None,
        category=category,
        team=team,
        assigned=assigned,
        page=page,
        page_size=page_size,
    )
    return CaseListPage(
        items=[case_summary(session, c) for c in rows],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(case_id: int, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).load(case_id, lock=False))
    return case_detail(session, case)


@router.get("/cases/{case_id}/conversation", response_model=ConversationOut)
def get_case_conversation(
    case_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    agent: SupportAgent = Depends(current_agent),
    session: Session = Depends(get_session),
) -> ConversationOut:
    case = _run(lambda: CaseActions(session, agent).load(case_id, lock=False))
    rows, total = conversation_messages(session, case, page, page_size)
    return ConversationOut(
        case_id=case.id,
        conversation_id=case.conversation_id,
        messages=[ConversationMessageOut(id=m.id, role=m.role, text=m.text, action=m.action, created_at=as_utc(m.created_at)) for m in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/teams", response_model=list[TeamOut])
def get_teams(agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> list[TeamOut]:
    open_counts = dict(
        session.execute(
            select(SupportCase.team_id, func.count()).where(SupportCase.status != CaseStatus.RESOLVED.value).group_by(SupportCase.team_id)
        ).all()
    )
    teams = session.execute(select(SupportTeam).where(SupportTeam.region == "ALL").order_by(SupportTeam.code)).scalars().all()
    return [
        TeamOut(
            code=t.code, name=t.name, industry=t.industry, categories=list(t.categories or []),
            is_demo=t.is_demo, active=t.active, open_cases=int(open_counts.get(t.id, 0)),
        )
        for t in teams
    ]


@router.get("/agents", response_model=list[AgentOut])
def get_agents(agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> list[AgentOut]:
    rows = session.execute(select(SupportAgent).where(SupportAgent.active.is_(True)).order_by(SupportAgent.handle)).scalars().all()
    # Agents of the old state-based teams are hidden: the user's location is not collected, so nothing is routed there.
    old_teams = set(session.execute(select(SupportTeam.id).where(SupportTeam.region != "ALL")).scalars())
    return [_agent_out(session, a) for a in rows if a.team_id not in old_teams]


# ---------------------------------------------------------------- actions


@router.post("/cases/{case_id}/claim", response_model=CaseDetail)
def claim_case(case_id: int, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).claim(case_id))
    return _committed(session, case_detail(session, case))


@router.post("/cases/{case_id}/assign", response_model=CaseDetail)
def assign_case(
    case_id: int, payload: AssignRequest, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).assign(case_id, payload.agent_handle, payload.team_code, payload.reason))
    return _committed(session, case_detail(session, case))


@router.post("/cases/{case_id}/priority", response_model=CaseDetail)
def set_case_priority(
    case_id: int, payload: PriorityUpdate, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).set_priority(case_id, payload.priority, payload.reason))
    return _committed(session, case_detail(session, case))


@router.post("/cases/{case_id}/status", response_model=CaseDetail)
def set_case_status(
    case_id: int, payload: StatusUpdate, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).set_status(case_id, payload.status, payload.note))
    return _committed(session, case_detail(session, case))


@router.post("/cases/{case_id}/notes", response_model=NoteOut, status_code=201)
def add_case_note(
    case_id: int, payload: NoteCreate, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> NoteOut:
    note = _run(lambda: CaseActions(session, agent).add_note(case_id, payload.body))
    session.flush()
    return _committed(session, NoteOut(id=note.id, author=agent.handle, body=note.body, created_at=as_utc(note.created_at)))


@router.post("/cases/{case_id}/reply", response_model=CaseDetail)
def reply_to_user(
    case_id: int, payload: UserReply, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> CaseDetail:
    """Message the user: stored as an audit event and queued as 'You have received an update on your case'."""
    case = _run(lambda: CaseActions(session, agent).reply_to_user(case_id, payload.message))
    return _committed(session, case_detail(session, case))


@router.patch("/cases/{case_id}/incident", response_model=CaseDetail)
def update_case_incident(
    case_id: int, payload: IncidentUpdate, agent: SupportAgent = Depends(current_agent), session: Session = Depends(get_session)
) -> CaseDetail:
    case = _run(lambda: CaseActions(session, agent).update_incident(case_id, payload))
    return _committed(session, case_detail(session, case))


# ---------------------------------------------------------------- intelligence views


@router.get("/observations")
def get_observations(
    category: str | None = Query(default=None, max_length=40),
    industry: Industry | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    agent: SupportAgent = Depends(current_agent),
    session: Session = Depends(get_session),
) -> dict:
    """User-reported observations. Always UNVERIFIED: a report is a lead, never a confirmed scam."""
    q = select(UserObservation)
    if category:
        q = q.where(UserObservation.scam_category == category)
    if industry:
        q = q.where(UserObservation.industry == industry.value)
    total = session.execute(select(func.count()).select_from(q.subquery())).scalar_one()
    rows = session.execute(q.order_by(UserObservation.last_seen.desc(), UserObservation.id.desc()).offset((page - 1) * page_size).limit(page_size)).scalars().all()
    return {
        "items": [
            {
                "id": o.id,
                "verification_status": o.verification_status,
                "verified": False,
                "scam_category": o.scam_category,
                "industry": o.industry,
                "impersonated_entities": list(o.impersonated_entities or []),
                "tactics": list(o.tactics or []),
                "language": o.language,
                "channel": o.channel,
                "submission_count": o.submission_count,
                "distinct_submitters": o.distinct_submitters,
                "first_seen": as_utc(o.first_seen),
                "last_seen": as_utc(o.last_seen),
                "redacted_text": o.redacted_text[:500],
            }
            for o in rows
        ],
        "page": page,
        "page_size": page_size,
        "total": int(total),
        "note": "User reports are unverified leads. They never confirm a scam on their own.",
    }


@router.get("/trends")
def get_trends(
    refresh: bool = False,
    agent: SupportAgent = Depends(current_agent),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    if not refresh:
        snap = latest_snapshot(session)
        if snap is not None:
            return {"stored": True, "snapshot_id": snap.id, **snap.report}
    report = build_report(session, settings)
    snap = save_snapshot(session, report)
    return _committed(session, {"stored": True, "snapshot_id": snap.id, **report})
