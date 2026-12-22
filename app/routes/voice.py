"""IN SIMPLE WORDS:
Voice notes for the same chat. Audio becomes text in the local speech service (speech/service.py), and that text goes
through exactly the same pipeline as a typed message. Off by default (VOICE_ENABLED=false answers 404); if the speech
service is not running, only these URLs answer 503 and typing keeps working.
FLOW: audio -> check type/size -> speech service -> transcript -> clear and harmless? -> Agent3Service.handle -> reply
      unclear, or it contains money / numbers / a bank, or Panic Mode is collecting details -> the transcript is
      returned with needs_confirmation=true, nothing is saved, and the user sends the checked text as a normal message
WHAT'S INSIDE (technical, in easy words):
- ENDPOINT POST /api/v1/voice/transcribe  body: audio -> Transcript. Never touches the conversation.
- ENDPOINT POST /api/v1/voice/message  body: audio -> Transcript + text reply. Same
  message_id dedupe, language rules, Panic Mode and secret redaction as POST /api/v1/message.
- ENDPOINT GET /api/v1/voice/health -> is the speech service reachable, is its model present.
- User id, message id, channel and language are sent as headers (X-User-Id, ...), not in the URL: URLs end up in
  access logs. Audio stays in memory and is dropped after the request; transcripts are never logged.
- confirmation_reasons(): when the user must check the transcript first.

HTTP routes for voice input (replies are always text)."""

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.agents.incident_collector import mentions_money_or_bank
from app.config import Settings, get_settings
from app.schemas.agent3 import Agent3Input, LanguageChoice
from app.services import agent3_messages as M
from app.services.agent3_service import get_agent3_service
from app.services.language_policy import parse_language
from app.utils.input_normalizer import canonical_text

logger = logging.getLogger(__name__)

# What browsers and WhatsApp send. The speech service checks the real content again (first bytes of the file).
_AUDIO_TYPES = {
    "audio/webm", "video/webm", "audio/ogg", "audio/opus", "audio/wav", "audio/x-wav", "audio/wave",
    "audio/mpeg", "audio/mp3", "audio/mp4", "audio/m4a", "audio/x-m4a",
}
_ERRORS = {
    "unsupported_format": (415, "voice_unsupported"), "too_large": (413, "voice_too_long"),
    "too_long": (413, "voice_too_long"), "empty_audio": (422, "voice_unclear"), "no_speech": (422, "voice_unclear"),
    "unreadable_audio": (422, "voice_unsupported"),
}


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.voice_enabled:
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix="/api/v1/voice", tags=["voice"], dependencies=[Depends(_enabled)])


class Transcript(BaseModel):
    transcript: str
    detected_language: str
    confidence: float
    duration_seconds: float
    needs_confirmation: bool
    confirmation_reasons: list[Literal["low_confidence", "important_details", "incident_details"]]


class VoiceReply(Transcript):
    reply: str  # the bot's reply, or the request to check the transcript
    processed: bool  # False: nothing was saved; send the checked text to /api/v1/message
    preferred_language: str | None = None


def _problem(code: str, language: str | None) -> HTTPException:
    status, key = _ERRORS.get(code, (503, "voice_unavailable"))
    return HTTPException(status, {"code": code, "message": M.text(key, language if language in M.LANGS else "en")})


def _call(settings: Settings, path: str, body: bytes, content_type: str, language: str | None) -> bytes:
    req = urllib.request.Request(
        settings.speech_service_url.rstrip("/") + path, data=body or None, headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=settings.speech_timeout_seconds) as resp:  # noqa: S310 - fixed local URL
            return resp.read()
    except urllib.error.HTTPError as exc:
        try:
            code = str(json.loads(exc.read()).get("detail"))
        except (ValueError, AttributeError):
            code = "speech_error"
        logger.info("speech_rejected path=%s status=%d", path.split("?")[0], exc.code)
        raise _problem(code, language) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("speech_unavailable error=%s", type(exc).__name__)
        raise _problem("speech_unavailable", language) from None


async def _audio(request: Request, settings: Settings, language: str | None) -> bytes:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() not in _AUDIO_TYPES:
        raise _problem("unsupported_format", language)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > settings.voice_max_audio_bytes:
            raise _problem("too_large", language)
    if not data:
        raise _problem("empty_audio", language)
    return bytes(data)


# Whisper's confidence stays high for these two although it misspells many words (measured, see README "Voice").
_ALWAYS_CHECK = {"mr", "bn"}
_READ_OUT = re.compile(r"(?<![\d,.])\d(?:[ ,-]{1,2}\d(?!\d)){3,}")
_SURE_LANGUAGE = 0.8  # same value as SURE_LANGUAGE in speech/service.py


def confirmation_reasons(heard: dict, text: str, *, collecting: bool, min_confidence: float) -> list[str]:
    reasons = []
    if heard["confidence"] < min_confidence or heard["language_probability"] < _SURE_LANGUAGE or heard["language"] in _ALWAYS_CHECK:
        reasons.append("low_confidence")
    if re.search(r"\d|[@₹]", text) or mentions_money_or_bank(text):
        reasons.append("important_details")
    if collecting:
        reasons.append("incident_details")  # every answer now goes into the complaint
    return reasons


def _speech_code(language: str | None) -> str | None:
    """Hinglish is spoken Hindi; "auto" / unknown -> None."""
    return "hi" if language == "hinglish" else language if language in M.LANGS else None


def _transcribe(settings: Settings, audio: bytes, content_type: str, inp: dict) -> Transcript:
    state = get_agent3_service().peek(inp["user_id"], inp["conversation_id"], inp["channel"])
    saved = M.lang_key(state.language) if state and state.language else None
    chosen = inp["language"] or (saved if state and state.facts.get("language_explicit") else None)
    params = {"language": _speech_code(chosen), "hint": _speech_code(saved)}
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v})
    heard = json.loads(_call(settings, "/transcribe?" + query, audio, content_type, chosen))
    # A number read out digit by digit arrives as "1, 2, 3, 4": written together, as in a typed message.
    text = _READ_OUT.sub(lambda m: re.sub(r"\D", "", m.group(0)), canonical_text(heard["text"]))[:5000]
    reasons = confirmation_reasons(
        heard, text, collecting=bool(state and state.workflow_active), min_confidence=settings.voice_min_confidence)
    return Transcript(
        transcript=text, detected_language=parse_language(heard["language"]).value, confidence=heard["confidence"],
        duration_seconds=heard["duration_seconds"], needs_confirmation=bool(reasons), confirmation_reasons=reasons)


def _identity(
    x_user_id: Annotated[str | None, Header(max_length=128)] = None,
    x_conversation_id: Annotated[str | None, Header(max_length=128)] = None,
    x_message_id: Annotated[str | None, Header(max_length=128)] = None,
    x_channel: Annotated[str, Header(max_length=32)] = "whatsapp",
    x_language: Annotated[LanguageChoice | None, Header()] = None,
) -> dict:
    return {"user_id": x_user_id, "conversation_id": x_conversation_id, "message_id": x_message_id,
            "channel": x_channel, "language": x_language}


@router.get("/health")
def voice_health(settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    try:
        return json.loads(_call(settings, "/health", b"", "application/json", None))
    except HTTPException:
        return {"status": "unavailable"}


@router.post("/transcribe")
async def transcribe(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    inp: Annotated[dict, Depends(_identity)],
) -> Transcript:
    audio = await _audio(request, settings, inp["language"])
    return await run_in_threadpool(_transcribe, settings, audio, request.headers["content-type"], inp)


@router.post("/message")
async def voice_message(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    inp: Annotated[dict, Depends(_identity)],
) -> VoiceReply:
    if not (settings.triage_enabled and settings.agent3_enabled):
        raise _problem("speech_unavailable", inp["language"])
    audio = await _audio(request, settings, inp["language"])
    return await run_in_threadpool(_voice_message, settings, audio, request.headers["content-type"], inp)


def _voice_message(settings: Settings, audio: bytes, content_type: str, inp: dict) -> VoiceReply:
    heard = _transcribe(settings, audio, content_type, inp)
    lang = inp["language"] if inp["language"] in M.LANGS else M.lang_key(heard.detected_language)
    if heard.needs_confirmation:
        return VoiceReply(**heard.model_dump(), reply=M.text("voice_confirm", lang, transcript=heard.transcript), processed=False)
    result = get_agent3_service().handle(Agent3Input(**inp, message=heard.transcript, request_id=uuid.uuid4().hex[:16]))
    return VoiceReply(**heard.model_dump(), reply=result.reply, processed=True,
                      preferred_language=result.preferred_language)
