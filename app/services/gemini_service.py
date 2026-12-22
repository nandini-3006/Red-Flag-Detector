"""IN SIMPLE WORDS:
The one place that talks to Google Gemini. Every agent uses it. It sends the prompt, waits with a time
limit, retries on temporary errors, and checks the answer has the required format. It never logs
messages or the API key.
FLOW: prompt + expected format -> call Gemini (timeout, retries) -> check answer -> structured result or error
WHAT'S INSIDE (technical, in easy words):
- class GeminiService(settings): the only place that talks to Google Gemini.
- GeminiService.generate_structured(system_instruction, contents, schema, ...) -> schema instance
  Sends a prompt and forces Gemini to answer in the given Pydantic JSON shape; validates the answer.
  Retries on timeouts / 5xx / rate limits within a total time budget.
- GeminiService.available() -> bool, .model -> model name.
- Errors it raises: GeminiNotConfiguredError (no key), GeminiTimeoutError, GeminiRateLimitError (429),
  GeminiUnavailableError, GeminiInvalidOutputError (bad JSON), GeminiAuthError, GeminiModelNotFoundError.
  Callers catch these and fall back to rules. The API key is never logged.

Reusable Gemini client wrapper (Agents 1, 2 and 3 can share it).

- Uses the official `google-genai` SDK.
- Model id comes from configuration only.
- Timeout, bounded retries with exponential backoff + jitter, overall time budget.
- Structured output validated with Pydantic.
- Never logs prompts, user text, or the API key.
"""

from __future__ import annotations

import logging
import math
import random
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.utils.input_normalizer import mask_sensitive

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

class GeminiError(Exception):
    """Base class. `kind` is a short, log-safe code; `detail` is a masked, truncated API message."""

    kind = "gemini_error"

    def __init__(self, detail: str = "", *, status_code: int | None = None, api_status: str | None = None) -> None:
        super().__init__(detail or self.kind)
        self.detail = detail
        self.status_code = status_code
        self.api_status = api_status


class GeminiNotConfiguredError(GeminiError):
    kind = "gemini_not_configured"


class GeminiTimeoutError(GeminiError):
    kind = "gemini_timeout"


class GeminiRateLimitError(GeminiError):
    """429 RESOURCE_EXHAUSTED. `retry_after` comes from the API's RetryInfo when present.
    `daily_quota` is True when the exhausted quota is per-day: retrying the same day cannot succeed."""

    kind = "gemini_rate_limited"

    def __init__(self, detail: str = "", *, retry_after: float | None = None, daily_quota: bool = False, **kw: Any) -> None:
        super().__init__(detail, **kw)
        self.retry_after = retry_after
        self.daily_quota = daily_quota
        if daily_quota:
            self.kind = "gemini_daily_quota_exhausted"


class GeminiUnavailableError(GeminiError):
    kind = "gemini_unavailable"


class GeminiInvalidOutputError(GeminiError):
    kind = "gemini_invalid_output"


class GeminiRequestError(GeminiError):
    """400 and other non-retryable 4xx: the request or configuration is wrong. Retrying will not help."""

    kind = "gemini_request_error"


class GeminiAuthError(GeminiRequestError):
    """401/403: API key invalid, restricted, or the API is not enabled for the project."""

    kind = "gemini_auth_error"


class GeminiModelNotFoundError(GeminiRequestError):
    """404: GEMINI_MODEL is not a model id available to this key."""

    kind = "gemini_model_not_found"


def _timeout_exception_types() -> tuple[type[BaseException], ...]:
    types_: list[type[BaseException]] = [TimeoutError]
    for mod_name in ("httpx", "httpx2"):
        try:
            mod = __import__(mod_name)
            types_.append(mod.TimeoutException)
        except Exception:  # pragma: no cover - optional transports
            pass
    return tuple(types_)


def _transport_exception_types() -> tuple[type[BaseException], ...]:
    types_: list[type[BaseException]] = [ConnectionError]
    for mod_name in ("httpx", "httpx2"):
        try:
            mod = __import__(mod_name)
            types_.append(mod.TransportError)
        except Exception:  # pragma: no cover
            pass
    return tuple(types_)


_TIMEOUT_EXC = _timeout_exception_types()
_TRANSPORT_EXC = _transport_exception_types()


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s*$")


def _error_body(exc: BaseException) -> dict[str, Any]:
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        return details.get("error", details) if isinstance(details.get("error", details), dict) else {}
    return {}


def _retry_after_seconds(body: dict[str, Any]) -> float | None:
    """Read google.rpc.RetryInfo.retryDelay (e.g. "37s") from an error body."""
    for item in body.get("details") or []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("google.rpc.RetryInfo"):
            match = _DURATION_RE.match(str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    return None


def _is_daily_quota(body: dict[str, Any]) -> bool:
    """True if a google.rpc.QuotaFailure violation names a per-day quota."""
    for item in body.get("details") or []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("google.rpc.QuotaFailure"):
            for violation in item.get("violations") or []:
                quota = f"{violation.get('quotaId', '')} {violation.get('quotaMetric', '')}".lower()
                if "perday" in quota or "per_day" in quota or "daily" in quota:
                    return True
    return False


def _safe_detail(exc: BaseException) -> str:
    """The API's own error message (e.g. "Minimum allowed deadline is 10s"), masked and truncated.
    Google error messages describe the request/config, not the prompt, but are masked anyway."""
    message = getattr(exc, "message", None) or _error_body(exc).get("message") or ""
    return mask_sensitive(str(message))[:300]


def _classify(exc: BaseException) -> GeminiError:
    """Map SDK/transport exceptions to our error types, keeping only log-safe diagnostics."""
    if isinstance(exc, GeminiError):
        return exc
    if isinstance(exc, _TIMEOUT_EXC):
        return GeminiTimeoutError("client timeout")
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        kw: dict[str, Any] = {"status_code": code, "api_status": getattr(exc, "status", None)}
        detail = _safe_detail(exc)
        if code == 429:
            body = _error_body(exc)
            return GeminiRateLimitError(
                detail, retry_after=_retry_after_seconds(body), daily_quota=_is_daily_quota(body), **kw
            )
        if code in (408, 504):
            return GeminiTimeoutError(detail, **kw)
        if code >= 500:
            return GeminiUnavailableError(detail, **kw)
        if code in (401, 403):
            return GeminiAuthError(detail, **kw)
        if code == 404:
            return GeminiModelNotFoundError(detail, **kw)
        return GeminiRequestError(detail, **kw)
    if isinstance(exc, _TRANSPORT_EXC):
        return GeminiUnavailableError(type(exc).__name__)
    return GeminiRequestError(type(exc).__name__)


def _is_retryable(err: GeminiError) -> bool:
    if isinstance(err, GeminiRateLimitError):
        return not err.daily_quota  # a per-day quota will not recover within this request
    return isinstance(err, (GeminiTimeoutError, GeminiUnavailableError, GeminiInvalidOutputError))


def _finish_reason(response: Any) -> str:
    try:
        return str(response.candidates[0].finish_reason)
    except Exception:  # noqa: BLE001
        return "unknown"


def _block_reason(response: Any) -> str:
    feedback = getattr(response, "prompt_feedback", None)
    return str(getattr(feedback, "block_reason", None))


# Time limit shared by all Gemini calls of one message (Kipps stops waiting after 10 s). None = no limit.
_reply_deadline: ContextVar[float | None] = ContextVar("reply_deadline", default=None)
_calls = ThreadPoolExecutor(max_workers=8, thread_name_prefix="gemini")
# Inside a time limit, a call or retry is only started with at least this much time left: measured Gemini calls take
# 1.2-5 s, so a later start cannot finish; it would only use quota while the user already gets the fallback text.
MIN_USEFUL_SECONDS = 2.0


@contextmanager
def reply_within(seconds: float) -> Iterator[None]:
    """Inside this block Gemini gets at most `seconds` in total; after that callers use their rule-based fallback.
    0 = no limit. Needed because Google refuses request timeouts below 10 s."""
    token = _reply_deadline.set(time.monotonic() + seconds if seconds > 0 else None)
    try:
        yield
    finally:
        _reply_deadline.reset(token)


def _time_left() -> float:
    deadline = _reply_deadline.get()
    return math.inf if deadline is None else deadline - time.monotonic()


def _call_in_time(call: Callable[[], Any]) -> Any:
    left = _time_left()
    if left == math.inf:
        return call()
    if left < MIN_USEFUL_SECONDS:
        raise GeminiTimeoutError("no time left for this reply")
    try:
        return _calls.submit(call).result(timeout=left)
    except FutureTimeout:
        raise GeminiTimeoutError("reply time limit") from None


class GeminiService:
    def __init__(
        self,
        settings: Settings,
        *,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._client = client
        self._sleep = sleep
        self._clock = clock

    @property
    def available(self) -> bool:
        return self._client is not None or self._settings.gemini_configured

    @property
    def model(self) -> str | None:
        return self._settings.gemini_model

    def _get_client(self) -> Any:
        if self._client is None:
            if not self._settings.gemini_configured:
                raise GeminiNotConfiguredError()
            from google import genai
            from google.genai import types

            self._client = genai.Client(
                api_key=self._settings.gemini_api_key.get_secret_value(),  # type: ignore[union-attr]
                http_options=types.HttpOptions(timeout=int(self._settings.gemini_timeout_seconds * 1000)),
            )
        return self._client

    def _build_config(self, system_instruction: str, schema: type[BaseModel], max_output_tokens: int = 512) -> Any:
        try:
            from google.genai import types

            return types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.0,
                max_output_tokens=max_output_tokens,
            )
        except ImportError:  # pragma: no cover - only when the SDK is absent and a fake client is used
            return {
                "system_instruction": system_instruction,
                "response_mime_type": "application/json",
                "response_schema": schema,
                "temperature": 0.0,
            }

    def generate_structured(
        self,
        *,
        system_instruction: str,
        contents: str,
        schema: type[T],
        request_id: str = "-",
        max_output_tokens: int = 512,
    ) -> T:
        """Call Gemini and return a validated `schema` instance, or raise a GeminiError subclass.
        `max_output_tokens` defaults to Agent 1's value; larger extraction schemas pass more."""
        client = self._get_client()
        config = self._build_config(system_instruction, schema, max_output_tokens)
        max_attempts = 1 + self._settings.gemini_max_retries
        deadline = self._clock() + self._settings.gemini_total_budget_seconds
        last_error: GeminiError = GeminiUnavailableError()

        for attempt in range(1, max_attempts + 1):
            started = self._clock()
            try:
                response = _call_in_time(
                    lambda: client.models.generate_content(model=self.model, contents=contents, config=config))
                text = getattr(response, "text", None)
                finish = _finish_reason(response)
                if not text:
                    raise GeminiInvalidOutputError(f"empty response (finish_reason={finish}, block={_block_reason(response)})")
                try:
                    result = schema.model_validate_json(text)
                except ValidationError as exc:
                    raise GeminiInvalidOutputError(f"schema validation failed (finish_reason={finish})") from exc
                logger.info(
                    "gemini_ok request_id=%s attempt=%d latency_ms=%d",
                    request_id, attempt, int((self._clock() - started) * 1000),
                )
                return result
            except Exception as exc:  # noqa: BLE001 - classified below, never re-raised raw
                err = _classify(exc)
                last_error = err
                logger.warning(
                    "gemini_error request_id=%s attempt=%d kind=%s status_code=%s api_status=%s detail=%r latency_ms=%d",
                    request_id,
                    attempt,
                    err.kind,
                    err.status_code,
                    err.api_status,
                    err.detail,
                    int((self._clock() - started) * 1000),
                )
                if not _is_retryable(err) or attempt >= max_attempts:
                    break
                # Invalid output is retried at most once: it rarely improves on repetition.
                if isinstance(err, GeminiInvalidOutputError) and attempt >= 2:
                    break
                backoff = min(4.0, 0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.25)
                if isinstance(err, GeminiRateLimitError):
                    # Honour the server's RetryInfo; a 1-2s guess cannot clear a per-minute quota.
                    backoff = max(backoff, err.retry_after if err.retry_after is not None else 1.0)
                # Only start another attempt if a full attempt still fits in the overall budget.
                if self._clock() + backoff + self._settings.gemini_timeout_seconds > deadline:
                    logger.warning(
                        "gemini_budget_exhausted request_id=%s kind=%s needed_wait_s=%.1f", request_id, err.kind, backoff
                    )
                    break
                if backoff + MIN_USEFUL_SECONDS > _time_left():
                    break
                self._sleep(backoff)

        raise last_error
