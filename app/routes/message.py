"""IN SIMPLE WORDS:
The chat URL for our own tools (test page, scripts): POST /api/v1/message. WhatsApp uses kipps_gateway.py. It takes the user's message and returns one
reply. With Agent 3 on, the full pipeline runs: Agent 1 (triage) -> Agent 2 (scam check, when needed) ->
Agent 3 (normal answer / Panic Mode / human handoff), and the conversation is saved so the next message
continues where it stopped. Also has two test-only endpoints.
FLOW: WhatsApp message -> check request -> Agent3Service.handle (Agent 1 -> Agent 2 -> Agent 3 -> database)
      -> {reply}   (TRIAGE_ENABLED=false: Day-1 reply; AGENT3_ENABLED=false: Agent 1-only reply)
WHAT'S INSIDE (technical, in easy words):
- ENDPOINT POST /api/v1/message  body {message, context?, user_id?, conversation_id?, message_id?, channel?, language?} -> {reply}
  The public chat endpoint (response shape unchanged). user_id (e.g. the WhatsApp number) or conversation_id
  lets Agent 3 remember the conversation; both are stored only as salted hashes. message_id makes Kipps
  retries safe (the stored reply is returned instead of processing twice). Without them it answers statelessly.
  On any crash it still answers with SAFE_ERROR_REPLY (which tells the user to call their bank).
- ENDPOINT POST /api/v1/triage  body as above -> TriageResult. Debug only (TRIAGE_DEBUG_ENDPOINT=true, else 404).
- ENDPOINT POST /api/v1/agent3  body as above -> Agent3Result (reply, action, decision reasons, triage, Agent 2
  summary, workflow status, pending question, collected details, complaint draft). Debug only
  (AGENT3_DEBUG_ENDPOINT=true, else 404). It runs the same pipeline and saves state like /message.
- MessageRequest / MessageResponse: the request and response shapes.
- get_triage_agent() -> TriageAgent: builds Agent 1 once and shares it (also used by Agent 3 and /investigate).

HTTP route for the message endpoint."""

import logging
import re
import uuid
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.agents.triage_agent import TriageAgent
from app.config import Settings, get_settings
from app.schemas.agent3 import Agent3Input, Agent3Result, LanguageChoice
from app.schemas.triage import ConversationTurn, TriageInput, TriageResult
from app.services.message_service import generate_reply
from app.services.triage_reply_adapter import build_reply, safe_error_reply

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["message"])

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class MessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=5000)
    # Optional, backwards-compatible: Kipps does not send this today.
    context: list[ConversationTurn] | None = Field(default=None, max_length=50)
    # Optional, backwards-compatible (Agent 3). Map them from Kipps variables to enable conversation memory.
    user_id: str | None = Field(default=None, max_length=128)  # e.g. the WhatsApp number; stored only as a hash
    conversation_id: str | None = Field(default=None, max_length=128)
    message_id: str | None = Field(default=None, max_length=128)  # dedupes webhook retries
    channel: str = Field(default="whatsapp", max_length=32)
    # Optional language picker. Users can also just write "reply in Tamil"; "auto" = follow the messages again.
    language: LanguageChoice | None = None


class MessageResponse(BaseModel):
    reply: str


@lru_cache
def _build_agent() -> TriageAgent:
    return TriageAgent(get_settings())


def get_triage_agent() -> TriageAgent:
    return _build_agent()


def _request_id(request: Request) -> str:
    incoming = request.headers.get("x-request-id", "")
    return incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex[:16]


def _agent3_input(payload: MessageRequest, request_id: str) -> Agent3Input:
    return Agent3Input(
        message=payload.message,
        context=payload.context or [],
        user_id=payload.user_id,
        conversation_id=payload.conversation_id,
        message_id=payload.message_id,
        channel=payload.channel,
        language=payload.language,
        request_id=request_id,
    )


@router.post("/message", response_model=MessageResponse)
def handle_message(
    payload: MessageRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    agent: TriageAgent = Depends(get_triage_agent),
) -> MessageResponse:
    if not settings.triage_enabled:
        # Day 1 behaviour, unchanged.
        try:
            return MessageResponse(reply=generate_reply(payload.message))
        except Exception:
            logger.exception("Failed to process message")
            raise HTTPException(status_code=500, detail="Internal server error")

    request_id = _request_id(request)
    try:
        if settings.agent3_enabled:
            from app.services.agent3_service import get_agent3_service

            return MessageResponse(reply=get_agent3_service().handle(_agent3_input(payload, request_id)).reply)
        result = agent.run(TriageInput(message=payload.message, context=payload.context or [], request_id=request_id))
        return MessageResponse(reply=build_reply(result))
    except Exception:
        # Keep Kipps working: always return a `reply`, including the emergency helpline.
        logger.exception("triage_failed request_id=%s", request_id)
        return MessageResponse(reply=safe_error_reply(payload.message))


@router.post("/triage", response_model=TriageResult, include_in_schema=False)
def triage_debug(
    payload: MessageRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    agent: TriageAgent = Depends(get_triage_agent),
) -> TriageResult:
    """Testing only: returns Agent 1's validated classification. Disabled unless TRIAGE_DEBUG_ENDPOINT=true."""
    if not settings.triage_debug_endpoint:
        raise HTTPException(status_code=404, detail="Not Found")
    return agent.run(TriageInput(message=payload.message, context=payload.context or [], request_id=_request_id(request)))


@router.post("/agent3", response_model=Agent3Result, include_in_schema=False)
def agent3_debug(
    payload: MessageRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Agent3Result:
    """Testing only: the full Agent 3 result for one message. Disabled unless AGENT3_DEBUG_ENDPOINT=true."""
    if not settings.agent3_debug_endpoint:
        raise HTTPException(status_code=404, detail="Not Found")
    from app.services.agent3_service import get_agent3_service

    return get_agent3_service().handle(_agent3_input(payload, _request_id(request)))
