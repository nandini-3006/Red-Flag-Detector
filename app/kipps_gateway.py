"""IN SIMPLE WORDS:
The one door between Kipps (WhatsApp) and our backend. Kipps sends every user message here: normal text, Panic Mode
answers, follow-up answers, any language, and the text of voice notes. The gateway finds the
user's conversation by its session id, hands the message to Agent 3 (the LangGraph flow) and gives the reply back in time.
It is a separate small app, so an ngrok tunnel to it cannot reach the dashboard, support, n8n or debug routes.
FLOW: WhatsApp -> Kipps -> ngrok -> POST /api/v1/kipps -> session id -> voice label -> Agent3Service.handle
      (Agent 1 -> Agent 2 -> Agent 3 -> database) -> {reply, reply_2, remembered, session_id, rfd_contact} -> Kipps -> WhatsApp
WHAT'S INSIDE (technical, in easy words):
- ENDPOINT POST /api/v1/kipps  password optional: with MESSAGE_API_KEY set, the header X-Api-Key must match (else 401)
  body {message, session_id?, user_id?, message_id?}: session_id = the value from our previous answer, user_id = the
  WhatsApp number (if the caller has it), message_id makes retries safe.
  Answers {reply, reply_2, remembered, session_id, rfd_contact}: reply_2 is only filled when the text is over WhatsApp's 4096 characters;
  remembered=false means no usable phone number arrived: send session_id back, or the next message starts a new chat.
- ENDPOINT GET /health -> {"status": "ok"}.
- find_session(...) -> session id. The id is the conversation_id of the existing `conversations` table, which stores only
  its salted hash (conversation_key). A known id continues its conversation. A missing, invalid or unknown id gets a new
  random UUID, never a shared one: an id we did not issue could be a fixed value typed into Kipps for all users.
  A phone number without a session id always gives the same id, so both lead to the same conversation.
- contact_code(settings, conversation_key) -> rfd_contact: a code the flow's Update Contact box saves on the person in
  Kipps, so notifications can find whom to write to. Computed from the stored conversation_key; it is not the session
  id and cannot be used to continue a chat.
- phone_user_id(value): "+91 98000-00001", "919800000001" and "9800000001" are the same person. Names, blanks and
  variables Kipps did not fill in ("{{phone}}") are refused: otherwise several users would share one conversation.
- read_voice(message): removes Kipps' "[Voice note transcript]" label; the reply then starts with what was heard.
- Gemini may use MESSAGE_GEMINI_SECONDS (default here 7.5): Kipps gives up after 10 s.
Run: scripts/start_kipps.ps1. Test: scripts/test_kipps.py."""

from __future__ import annotations

import hmac
import logging
import re
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.main import lifespan, validation_exception_handler
from app.schemas.agent3 import Agent3Input
from app.services.agent3_service import get_agent3_service
from app.services.conversation_store import conversation_identity, kipps_contact_code
from app.services.gemini_service import reply_within
from app.services.triage_reply_adapter import safe_error_reply
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

GEMINI_SECONDS = 7.5  # Kipps waits 10 s; measured worst case 8.7 s at 8 s, so 7.5 keeps ~2 s for network and saving
WHATSAPP_LIMIT = 4096
CHANNEL = "whatsapp"
_VOICE_LABEL = re.compile(r"^\s*\[voice note transcript\]\s*:?\s*", re.I)
_TEXT_ONLY = "Please send your message as text. 🙏\nकृपया अपना संदेश लिखकर भेजें।"


class KippsMessage(BaseModel):
    message: str | None = Field(default=None, max_length=20_000)
    user_id: str | int | None = None
    message_id: str | int | None = None
    session_id: object = None  # any wrong value is treated as missing: the user must still get an answer


class KippsReply(BaseModel):
    reply: str
    reply_2: str = ""
    remembered: bool
    session_id: str
    rfd_contact: str


def phone_user_id(value: str | int | None) -> str | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"\+?[\d\s().-]+", text):
        return None
    digits = re.sub(r"\D", "", text).lstrip("0")
    if len(digits) == 10 and digits[0] in "6789":  # Indian mobile number without the country code
        digits = "91" + digits
    return f"+{digits}" if 11 <= len(digits) <= 15 else None


def find_session(settings: Settings, value: object, phone: str | None) -> str:
    try:
        given = uuid.UUID(value.strip()) if isinstance(value, str) else None
    except ValueError:
        given = None
    if given is not None and given.version == 4:
        try:
            if get_agent3_service().peek(None, str(given), CHANNEL) is not None:
                return str(given)
        except Exception as exc:  # database problem: keep the id, so the conversation is not lost
            logger.warning("kipps_session_check_failed error=%s", type(exc).__name__)
            return str(given)
    if phone:
        digest = conversation_identity(settings, None, f"phone-session|{phone}", CHANNEL)[0]
        return str(uuid.UUID(hex=digest[:32], version=4))
    return str(uuid.uuid4())


def contact_code(settings: Settings, conversation_key: str) -> str:
    return kipps_contact_code(settings, conversation_key)


def read_voice(message: str) -> tuple[str, bool]:
    text = _VOICE_LABEL.sub("", message, count=1)
    return text.strip(), text != message


def split_reply(text: str) -> tuple[str, str]:
    if len(text) <= WHATSAPP_LIMIT:
        return text, ""
    cut = max(text.rfind("\n", 0, WHATSAPP_LIMIT), text.rfind(" ", 0, WHATSAPP_LIMIT))
    cut = cut if cut > 0 else WHATSAPP_LIMIT
    return text[:cut].rstrip(), text[cut:].strip()[:WHATSAPP_LIMIT]


def gateway_auth(settings: Settings = Depends(get_settings), x_api_key: str | None = Header(default=None)) -> None:
    key = settings.message_api_key.get_secret_value().strip() if settings.message_api_key else ""
    if key and not hmac.compare_digest((x_api_key or "").strip().encode(), key.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Api-Key")


app = FastAPI(title="Red Flag Detector - Kipps gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_exception_handler(RequestValidationError, validation_exception_handler)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/api/v1/kipps", response_model=KippsReply, dependencies=[Depends(gateway_auth)])
def kipps_message(payload: KippsMessage, settings: Settings = Depends(get_settings)) -> KippsReply:
    phone = phone_user_id(payload.user_id)
    session_id = find_session(settings, payload.session_id, phone)
    code = contact_code(settings, conversation_identity(settings, None, session_id, CHANNEL)[0])
    message, is_voice = read_voice(payload.message or "")
    if not message or re.fullmatch(r"\{\{.*\}\}", message):  # photo, sticker, or a variable Kipps did not fill in
        return KippsReply(reply=_TEXT_ONLY, remembered=phone is not None, session_id=session_id, rfd_contact=code)
    message_id = str(payload.message_id or "").strip()
    if "{{" in message_id or len(message_id) > 128:
        message_id = ""
    request_id = uuid.uuid4().hex[:16]
    try:
        with reply_within(settings.message_gemini_seconds or GEMINI_SECONDS):
            result = get_agent3_service().handle(Agent3Input(
                message=message, conversation_id=session_id, message_id=message_id or None, channel=CHANNEL,
                request_id=request_id,
            ))
        reply = result.reply
    except Exception:  # the user must always get an answer telling them to call their bank
        logger.exception("kipps_message_failed request_id=%s", request_id)
        reply = safe_error_reply(message)
    if is_voice:
        heard = redact_secrets(message)
        reply = f"🎤 “{heard[:300]}{'…' if len(heard) > 300 else ''}”\n\n{reply}"
    first, second = split_reply(reply)
    return KippsReply(reply=first, reply_2=second, remembered=phone is not None, session_id=session_id, rfd_contact=code)
