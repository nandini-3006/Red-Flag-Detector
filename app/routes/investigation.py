"""IN SIMPLE WORDS:
The Agent 2 URLs for testing: /investigate runs Agent 1 then Agent 2 on a message; /intel/status shows
how much scam intelligence is stored; /intel/explain shows why reports match a message; /observations
saves a scam message a user agreed to share. Each URL is off (404) unless its switch is on.
FLOW: request -> switch on? -> Agent 1 -> Agent 2 (or status / explain / save report) -> JSON answer
WHAT'S INSIDE (technical, in easy words):
- ENDPOINT POST /api/v1/investigate  body {message, context?} -> {triage, investigation}
  Runs Agent 1 (triage) and then Agent 2 (InvestigationService.investigate). Returns verdict
  (SAFE / SUSPICIOUS / KNOWN_SCAM), risk_score 0-100, evidence, matched campaigns, explanation.
  Needs INVESTIGATION_DEBUG_ENDPOINT=true, else 404.
- ENDPOINT GET /api/v1/intel/status -> dict: database counts, per-source runs, history progress (worker.status_report).
- ENDPOINT POST /api/v1/intel/explain  body {message} -> dict: shows WHY a message matches or does not match
  stored intelligence (monitoring.explain_match). Read-only, no Gemini call.
- ENDPOINT POST /api/v1/observations  body {message, consent, consent_version, submitter_id?, channel?, industry?}
  -> ObservationReceipt (verification_status="user_reported", industry, indicators_count)
  Stores a user-reported scam message (only with consent=true, else 400). Needs OBSERVATIONS_ENDPOINT_ENABLED.
- InvestigateResponse / ObservationRequest: the request and response shapes.

Agent 2 HTTP endpoints for manual verification. POST /api/v1/message (Kipps) is NOT changed: Agent 2 is not
wired into the WhatsApp reply yet (that is Agent 3 / orchestration work).

- POST /api/v1/investigate     Agent 1 -> Agent 2, returns both results.     INVESTIGATION_DEBUG_ENDPOINT=true
- GET  /api/v1/intel/status    collector checkpoints, counts, campaigns.      INVESTIGATION_DEBUG_ENDPOINT=true
- POST /api/v1/intel/explain   why stored reports match a message or not.     INVESTIGATION_DEBUG_ENDPOINT=true
- POST /api/v1/observations    consented user submission of a suspicious msg. OBSERVATIONS_ENDPOINT_ENABLED=true
All return 404 when their flag is off. Keep them off on a public tunnel.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.agents.triage_agent import TriageAgent
from app.config import Settings, get_settings
from app.intelligence.observations import CONSENT_VERSION, ConsentRequiredError, ObservationService
from app.intelligence.runtime import get_runtime
from app.intelligence.monitoring import explain_match
from app.intelligence.worker import status_report
from app.routes.message import MessageRequest, _request_id, get_triage_agent
from app.schemas.intelligence import ObservationReceipt
from app.schemas.investigation import InvestigationInput, InvestigationResult
from app.schemas.triage import TriageInput, TriageResult
from app.services.investigation_service import InvestigationService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["investigation"])


class InvestigateResponse(BaseModel):
    triage: TriageResult
    investigation: InvestigationResult


class ObservationRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=5000)
    consent: bool = Field(..., description="Must be true: the user agreed to share this message as a scam report.")
    consent_version: str = Field(default=CONSENT_VERSION, max_length=32)
    submitter_id: str | None = Field(default=None, max_length=64, description="e.g. WhatsApp number; stored only as a salted hash")
    channel: str = Field(default="whatsapp", max_length=32)
    # Optional (Milestone 2). Only stored when supplied; never guessed.
    industry: str | None = Field(default=None, max_length=32)


@lru_cache
def _investigation_service() -> InvestigationService:
    return InvestigationService(get_settings(), get_runtime())


def get_investigation_service() -> InvestigationService:
    return _investigation_service()


@router.post("/investigate", response_model=InvestigateResponse, include_in_schema=False)
def investigate(
    payload: MessageRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    triage_agent: TriageAgent = Depends(get_triage_agent),
    service: InvestigationService = Depends(get_investigation_service),
) -> InvestigateResponse:
    if not settings.investigation_debug_endpoint:
        raise HTTPException(status_code=404, detail="Not Found")
    request_id = _request_id(request)
    context = payload.context or []
    triage = triage_agent.run(TriageInput(message=payload.message, context=context, request_id=request_id))
    result = service.investigate(InvestigationInput(message=payload.message, triage=triage, context=context, request_id=request_id))
    return InvestigateResponse(triage=triage, investigation=result)


@router.get("/intel/status", include_in_schema=False)
def intel_status(settings: Settings = Depends(get_settings)) -> dict:
    if not settings.investigation_debug_endpoint:
        raise HTTPException(status_code=404, detail="Not Found")
    return status_report(get_runtime())


@router.post("/intel/explain", include_in_schema=False)
def intel_explain(payload: MessageRequest, settings: Settings = Depends(get_settings)) -> dict:
    """Read-only retrieval diagnosis (no Gemini call, nothing stored)."""
    if not settings.investigation_debug_endpoint:
        raise HTTPException(status_code=404, detail="Not Found")
    return explain_match(get_runtime(), payload.message)


@router.post("/observations", response_model=ObservationReceipt, include_in_schema=False)
def submit_observation(payload: ObservationRequest, settings: Settings = Depends(get_settings)) -> ObservationReceipt:
    if not settings.observations_endpoint_enabled:
        raise HTTPException(status_code=404, detail="Not Found")
    runtime = get_runtime()
    if runtime.db is None or runtime.tracker is None:
        raise HTTPException(status_code=503, detail="Observation storage is not configured")
    service = ObservationService(runtime.db, settings, runtime.embedder, runtime.tracker)
    try:
        return service.submit(
            message=payload.message,
            consent=payload.consent,
            consent_version=payload.consent_version,
            submitter_id=payload.submitter_id,
            channel=payload.channel,
            industry=payload.industry,
        )
    except ConsentRequiredError:
        raise HTTPException(status_code=400, detail="Consent is required before a message can be stored as a scam report.") from None
    except Exception:
        logger.exception("observation_submit_failed")
        raise HTTPException(status_code=503, detail="Observation storage is temporarily unavailable") from None
