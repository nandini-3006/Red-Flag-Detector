"""IN SIMPLE WORDS:
A fast, temporary copy of each conversation's recent messages in Redis, so Agent 3 does not have to read
the database for the chat history on every message. PostgreSQL stays the real (permanent) copy: if Redis
is empty, restarted, out of date or down, the history is simply read from PostgreSQL and the cache is rebuilt.
It also remembers the reply to each WhatsApp message id for a day, so a Kipps retry is answered instantly.
FLOW: read:  conversation:{key}:state.version == DB message_count ? use cached history : read DB + rebuild cache
      write (after the database commit): WATCH state -> version still the old one ? append turns + new version
      : delete the cache (next read rebuilds it)
WHAT'S INSIDE (technical, in easy words):
- Keys (key = salted HMAC conversation key, never a phone number):
    conversation:{key}:history   Redis list of JSON turns {"role","text"} (redacted), newest last, capped at
                                 REDIS_HISTORY_TURNS
    conversation:{key}:state     JSON {version, workflow, workflow_status, pending_question, current_action,
                                 language, case_ref, updated_at}; version = conversations.message_count
                                 (it only grows, so an old writer can never overwrite newer data)
    conversation:{key}:summary   the compact conversation summary
    conversation:{key}:reply:{sha256(message_id)[:32]}   reply text for duplicate webhook deliveries (24 h)
  Every key has a TTL (REDIS_TTL_SECONDS). Collected incident answers are NOT cached (PostgreSQL only).
- class ConversationCache(settings, client=None):
  .enabled -> bool; .history(key, version, limit) -> list[ConversationTurn] | None (None = miss / stale);
  .rebuild(key, turns, meta, summary); .append(key, old_version, turns, meta, summary) (optimistic WATCH/MULTI);
  .get_reply / .set_reply (idempotency fast path); .invalidate(key); .ping() -> bool.
  Redis errors never raise: the cache switches itself off for 30 s (circuit breaker) and PostgreSQL is used.
- get_cache() -> ConversationCache: one shared instance.
Used by services/agent3_service.py and app/graph/nodes.py."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from functools import lru_cache

from app.config import Settings, get_settings
from app.schemas.triage import ConversationTurn
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

_BREAKER_SECONDS = 30.0
_REPLY_TTL = 24 * 3600


class ConversationCache:
    def __init__(self, settings: Settings, client=None) -> None:
        self.settings = settings
        self._client = client
        self._down_until = 0.0
        url = settings.redis_url.get_secret_value().strip() if settings.redis_url else ""
        self._url = url
        self.enabled = bool(client is not None or url)

    # -------------------------------------------------------------- plumbing

    def _redis(self):
        if not self.enabled or time.monotonic() < self._down_until:
            return None
        if self._client is None:
            import redis

            timeout = self.settings.redis_socket_timeout_seconds
            self._client = redis.Redis.from_url(
                self._url, decode_responses=True, socket_timeout=timeout, socket_connect_timeout=timeout,
                health_check_interval=30,
            )
        return self._client

    def _failed(self, op: str, exc: Exception) -> None:
        self._down_until = time.monotonic() + _BREAKER_SECONDS
        logger.warning("redis_unavailable op=%s error=%s (using PostgreSQL for %ss)", op, type(exc).__name__, int(_BREAKER_SECONDS))

    @staticmethod
    def _k(key: str, part: str) -> str:
        return f"conversation:{key}:{part}"

    @staticmethod
    def _mid(message_id: str) -> str:
        return hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:32]

    def ping(self) -> bool:
        r = self._redis()
        if r is None:
            return False
        try:
            return bool(r.ping())
        except Exception as exc:  # noqa: BLE001
            self._failed("ping", exc)
            return False

    # -------------------------------------------------------------- history

    def history(self, key: str, version: int, limit: int) -> list[ConversationTurn] | None:
        """Cached turns if the cache is exactly at `version` (= conversations.message_count); else None."""
        r = self._redis()
        if r is None or limit <= 0 or limit > self.settings.redis_history_turns:
            return None
        try:
            pipe = r.pipeline(transaction=False)
            pipe.get(self._k(key, "state"))
            pipe.lrange(self._k(key, "history"), -limit, -1)
            raw_state, raw_turns = pipe.execute()
        except Exception as exc:  # noqa: BLE001
            self._failed("history", exc)
            return None
        if not raw_state:
            return None
        try:
            meta = json.loads(raw_state)
            if int(meta.get("version", -1)) != int(version):
                logger.info("redis_history_stale cached=%s db=%s", meta.get("version"), version)
                return None
            return [ConversationTurn(**json.loads(t)) for t in raw_turns]
        except Exception:  # noqa: BLE001 - corrupt entry: treat as a miss
            return None

    def _write(self, pipe, key: str, turns: list[ConversationTurn], meta: dict, summary: str | None, *, reset: bool) -> None:
        ttl = self.settings.redis_ttl_seconds
        hist = self._k(key, "history")
        if reset:
            pipe.delete(hist)
        if turns:
            pipe.rpush(hist, *[json.dumps({"role": t.role, "text": redact_secrets(t.text)[:5000]}) for t in turns])
        pipe.ltrim(hist, -self.settings.redis_history_turns, -1)
        meta = {**meta, "updated_at": datetime.now(timezone.utc).isoformat()}
        pipe.set(self._k(key, "state"), json.dumps(meta), ex=ttl)
        if summary:
            pipe.set(self._k(key, "summary"), summary, ex=ttl)
        else:
            pipe.delete(self._k(key, "summary"))
        pipe.expire(hist, ttl)

    def rebuild(self, key: str, turns: list[ConversationTurn], meta: dict, summary: str | None) -> bool:
        """Replace the cache with turns read from PostgreSQL (after a miss)."""
        r = self._redis()
        if r is None:
            return False
        try:
            pipe = r.pipeline(transaction=True)
            self._write(pipe, key, turns[-self.settings.redis_history_turns:], meta, summary, reset=True)
            pipe.execute()
            return True
        except Exception as exc:  # noqa: BLE001
            self._failed("rebuild", exc)
            return False

    def append(self, key: str, old_version: int, turns: list[ConversationTurn], meta: dict, summary: str | None) -> bool:
        """Called after the database commit. Appends only if the cache is still at old_version; otherwise the cache
        is dropped (never overwrites newer data), and the next read rebuilds it from PostgreSQL."""
        r = self._redis()
        if r is None:
            return False
        import redis

        state_key = self._k(key, "state")
        try:
            with r.pipeline(transaction=True) as pipe:
                pipe.watch(state_key)
                raw = pipe.get(state_key)
                current = json.loads(raw).get("version") if raw else None
                if current is None or int(current) != int(old_version):
                    pipe.unwatch()
                    self.invalidate(key)
                    return False
                pipe.multi()
                self._write(pipe, key, turns, meta, summary, reset=False)
                pipe.execute()
                return True
        except redis.WatchError:
            self.invalidate(key)  # someone else wrote meanwhile: drop, rebuild on next read
            return False
        except Exception as exc:  # noqa: BLE001
            self._failed("append", exc)
            return False

    def invalidate(self, key: str) -> None:
        r = self._redis()
        if r is None:
            return
        try:
            r.delete(self._k(key, "history"), self._k(key, "state"), self._k(key, "summary"))
        except Exception as exc:  # noqa: BLE001
            self._failed("invalidate", exc)

    def summary(self, key: str) -> str | None:
        r = self._redis()
        if r is None:
            return None
        try:
            return r.get(self._k(key, "summary"))
        except Exception as exc:  # noqa: BLE001
            self._failed("summary", exc)
            return None

    # -------------------------------------------------------------- idempotency fast path

    def get_reply(self, key: str, message_id: str | None) -> str | None:
        r = self._redis()
        if r is None or not message_id:
            return None
        try:
            return r.get(self._k(key, f"reply:{self._mid(message_id)}"))
        except Exception as exc:  # noqa: BLE001
            self._failed("get_reply", exc)
            return None

    def set_reply(self, key: str, message_id: str | None, reply: str) -> None:
        r = self._redis()
        if r is None or not message_id:
            return
        try:
            r.set(self._k(key, f"reply:{self._mid(message_id)}"), reply[:20000], ex=_REPLY_TTL)
        except Exception as exc:  # noqa: BLE001
            self._failed("set_reply", exc)


def state_meta(state, version: int, case_ref: str | None = None) -> dict:
    """Small routing metadata stored in conversation:{key}:state (no incident answers)."""
    return {
        "version": version,
        "workflow": state.workflow,
        "workflow_status": state.workflow_status.value,
        "pending_question": state.pending_question.value if state.pending_question else None,
        "current_action": state.current_action.value if state.current_action else None,
        "language": state.language,
        "case_ref": case_ref,
    }


@lru_cache
def get_cache() -> ConversationCache:
    return ConversationCache(get_settings())
