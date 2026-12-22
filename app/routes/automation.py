"""IN SIMPLE WORDS:
The small API that n8n calls for case notifications and follow-ups, plus test-only endpoints for the temporary
test chat. n8n never stores cases: it asks the backend for pending messages, "delivers" them (simulated today:
no WhatsApp, no Kipps) and reports back, and every few minutes asks the backend to send follow-ups that are due.
The backend decides everything (what is due, what to ask, duplicates); n8n only runs it on a schedule.
FLOW (n8n):  POST /notifications/claim -> deliver each (simulated) -> POST /notifications/{id}/delivered (or /failed)
             POST /followups/run-due  (every ~15 min)
FLOW (test): test chat -> /api/v1/test/... -> same service functions (deliver = what n8n does; simulate = labelled
             SIMULATED and never changes a case)
WHAT'S INSIDE (technical, in easy words):
- /api/v1/automation/*: X-Automation-Key must equal AUTOMATION_API_KEY (503 if not set, 401 if wrong; compared
  with hmac.compare_digest). Endpoints: POST notifications/claim {limit}, POST notifications/{id}/delivered
  {channel}, POST notifications/{id}/failed {error}, POST followups/run-due {}.
- /api/v1/test/*: only when AGENT3_DEBUG_ENDPOINT=true and APP_ENV is not production (404 otherwise). The user is
  found from the raw test user id the same way Agent 3 does (salted hash, channel "web_test" by default).
  GET notifications?user_id=  (the user's cases, follow-up state, notifications)
  GET notifications/preview?user_id=  (all six texts for the latest case, not stored)
  POST notifications/simulate {user_id, event}  (SIMULATED row, case untouched)
  POST notifications/deliver-pending  (exactly what the n8n delivery workflow does, channel "simulated")
  POST followups/run-due {hours_ahead}  (what n8n's schedule does, with the clock moved forward for testing)
Uses services/case_notifications.py. Every write commits before answering."""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import CaseNotification, Conversation, SupportCase
from app.intelligence.runtime import get_runtime
from app.services import case_notifications as N

router = APIRouter(prefix="/api/v1/automation", tags=["automation"], include_in_schema=False)
test_router = APIRouter(prefix="/api/v1/test", tags=["test"], include_in_schema=False)


def _session() -> Iterator[Session]:
    runtime = get_runtime()
    if runtime.db is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    with runtime.db.session() as session:
        yield session


def automation_auth(settings: Settings = Depends(get_settings), x_automation_key: str | None = Header(default=None)) -> None:
    configured = settings.automation_api_key.get_secret_value() if settings.automation_api_key else ""
    if not configured:
        raise HTTPException(status_code=503, detail="AUTOMATION_API_KEY is not configured")
    if not x_automation_key or not hmac.compare_digest(x_automation_key.encode(), configured.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Automation-Key")


def test_only(settings: Settings = Depends(get_settings)) -> None:
    if not settings.agent3_debug_endpoint or settings.is_production:
        raise HTTPException(status_code=404, detail="Not Found")


def _commit(session: Session, response):
    session.flush()
    session.commit()
    return response


class ClaimRequest(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)


class DeliveredRequest(BaseModel):
    channel: str = Field(default="simulated", min_length=1, max_length=32)


class FailedRequest(BaseModel):
    error: str = Field(default="delivery failed", max_length=300)


class RunDueRequest(BaseModel):
    hours_ahead: float = Field(default=0, ge=0, le=24 * 30)  # test endpoint only: pretend this much time passed


class SimulateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=120)
    event: str
    channel: str = "web_test"


class UserRequest(BaseModel):
    user_id: str | None = None
    channel: str = "web_test"


def _row(session: Session, notification_id: int) -> CaseNotification:
    row = session.get(CaseNotification, notification_id)
    if row is None:
        raise HTTPException(status_code=404, detail="notification not found")
    return row


# ---------------------------------------------------------------- n8n


@router.post("/notifications/claim", dependencies=[Depends(automation_auth)])
def claim(payload: ClaimRequest, session: Session = Depends(_session)) -> dict:
    rows = N.claim_pending(session, payload.limit)
    return _commit(session, {"items": [N.notification_out(r) for r in rows]})


@router.post("/notifications/{notification_id}/delivered", dependencies=[Depends(automation_auth)])
def delivered(notification_id: int, payload: DeliveredRequest, session: Session = Depends(_session)) -> dict:
    row = N.mark_delivered(session, _row(session, notification_id), payload.channel)
    return _commit(session, N.notification_out(row))


@router.post("/notifications/{notification_id}/failed", dependencies=[Depends(automation_auth)])
def failed(notification_id: int, payload: FailedRequest, session: Session = Depends(_session)) -> dict:
    row = N.mark_failed(session, _row(session, notification_id), payload.error)
    return _commit(session, N.notification_out(row))


@router.post("/followups/run-due", dependencies=[Depends(automation_auth)])
def run_due(session: Session = Depends(_session), settings: Settings = Depends(get_settings)) -> dict:
    return _commit(session, N.run_due(session, settings))


# ---------------------------------------------------------------- test interface


def _user_cases(session: Session, settings: Settings, user_id: str | None, channel: str) -> list[SupportCase]:
    from app.services.conversation_store import conversation_identity

    if not user_id:
        raise HTTPException(status_code=422, detail="user_id is required")
    key = conversation_identity(settings, user_id, None, channel)[0]
    conv = session.execute(select(Conversation).where(Conversation.conversation_key == key)).scalar_one_or_none()
    if conv is None:
        return []
    return list(session.execute(select(SupportCase).where(SupportCase.conversation_id == conv.id).order_by(SupportCase.id)).scalars())


def _latest_case(session: Session, settings: Settings, user_id: str | None, channel: str) -> SupportCase:
    cases = _user_cases(session, settings, user_id, channel)
    if not cases:
        raise HTTPException(status_code=404, detail="this test user has no support case yet")
    return cases[-1]


@test_router.get("/notifications", dependencies=[Depends(test_only)])
def list_for_user(
    user_id: str = Query(..., max_length=120), channel: str = "web_test",
    session: Session = Depends(_session), settings: Settings = Depends(get_settings),
) -> dict:
    cases = _user_cases(session, settings, user_id, channel)
    ids = [c.id for c in cases]
    rows = session.execute(select(CaseNotification).where(CaseNotification.case_id.in_(ids)).order_by(CaseNotification.id)).scalars().all() if ids else []
    return {
        "cases": [{
            "id": c.id, "case_ref": f"RFD-{c.id:06d}", "status": c.status, "priority": c.priority,
            "scam_category": c.scam_category, "industry": c.industry, "money_lost": N.money_lost(c),
            "follow_up": c.follow_up, "follow_up_question": N.choose_question(c),
        } for c in cases],
        "notifications": [N.notification_out(r) for r in rows],
    }


@test_router.get("/notifications/preview", dependencies=[Depends(test_only)])
def preview_for_user(
    user_id: str = Query(..., max_length=120), channel: str = "web_test",
    session: Session = Depends(_session), settings: Settings = Depends(get_settings),
) -> dict:
    case = _latest_case(session, settings, user_id, channel)
    return {"case_ref": f"RFD-{case.id:06d}", "question": N.choose_question(case), "items": N.preview(case)}


@test_router.post("/notifications/simulate", dependencies=[Depends(test_only)])
def simulate(payload: SimulateRequest, session: Session = Depends(_session), settings: Settings = Depends(get_settings)) -> dict:
    if payload.event not in N.EVENTS:
        raise HTTPException(status_code=422, detail=f"event must be one of {', '.join(N.EVENTS)}")
    case = _latest_case(session, settings, payload.user_id, payload.channel)
    row = N.simulate(session, case, payload.event)
    return _commit(session, N.notification_out(row) if row else {"duplicate": True})


@test_router.post("/notifications/deliver-pending", dependencies=[Depends(test_only)])
def deliver_pending(session: Session = Depends(_session)) -> dict:
    """Exactly what the n8n delivery workflow does: claim pending -> (simulated delivery) -> delivered."""
    rows = N.claim_pending(session, 100)
    for row in rows:
        N.mark_delivered(session, row, "simulated")
    return _commit(session, {"delivered": len(rows)})


@test_router.post("/followups/run-due", dependencies=[Depends(test_only)])
def run_due_test(payload: RunDueRequest, session: Session = Depends(_session), settings: Settings = Depends(get_settings)) -> dict:
    now = datetime.now(timezone.utc) + timedelta(hours=payload.hours_ahead)
    out = N.run_due(session, settings, now)
    return _commit(session, {**out, "clock": now.isoformat()})
