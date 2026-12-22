"""IN SIMPLE WORDS:
Saves and loads Agent 3's conversations in the database (PostgreSQL in production). Before each message it
finds the user's conversation (creating it once, never twice), locks it so two messages from the same user
are handled one after the other, and loads the saved state and recent messages. After the reply it saves
both messages and the new state. User ids are stored only as salted hashes, and secrets are redacted.
FLOW: user id -> salted hash -> get-or-create row (no duplicates) -> lock -> load state + history
      -> (agents run) -> save user message + reply + state -> commit
WHAT'S INSIDE (technical, in easy words):
- conversation_identity(settings, user_id, conversation_id, channel) -> (conversation_key, user_ref) | (None, None)
  HMAC-SHA256 with CONVERSATION_HASH_SALT (falls back to OBSERVATION_HASH_SALT, then - development only - a fixed
  app salt + warning; with APP_ENV=production a missing salt raises instead).
- class ConversationStore(db, settings):
  .open(conversation_key, user_ref, channel) -> context manager giving a ConversationHandle. INSERT ... ON CONFLICT
    DO NOTHING (no duplicate conversations), then SELECT ... FOR UPDATE (row lock on PostgreSQL) for the whole turn.
  .ensure_tables(): creates `conversations` / `conversation_messages` (and, Milestone 2, the support-case tables
    that reference them) if missing (idempotent, existing tables untouched).
- class ConversationHandle:
  .state() -> ConversationState, .history(n) -> list[ConversationTurn],
  .duplicate_reply(external_message_id) -> str | None (Kipps retry of an already answered message),
  .save(state, user_text, reply, action, triage, investigation, external_message_id, request_id).
Used by services/agent3_service.py. Tables are defined in db/models.py (Conversation, ConversationMessage)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, Conversation, ConversationMessage
from app.db.session import Database
from app.schemas.agent3 import Action, ConversationState, FieldValue, IncidentField, WorkflowStatus
from app.schemas.triage import ConversationTurn
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

_FALLBACK_SALT = "red-flag-detector-conversation-v1"
_warned_salt = False


def _salt(settings: Settings) -> bytes:
    global _warned_salt
    for secret in (settings.conversation_hash_salt, settings.observation_hash_salt):
        if secret and secret.get_secret_value().strip():
            return secret.get_secret_value().strip().encode()
    if settings.is_production:
        raise RuntimeError("CONVERSATION_HASH_SALT must be set when APP_ENV=production")
    if not _warned_salt:
        logger.warning("conversation_hash_salt_missing: using the built-in salt; set CONVERSATION_HASH_SALT in production")
        _warned_salt = True
    return _FALLBACK_SALT.encode()


def _hmac(settings: Settings, value: str) -> str:
    return hmac.new(_salt(settings), value.encode("utf-8"), hashlib.sha256).hexdigest()


def conversation_identity(
    settings: Settings, user_id: str | None, conversation_id: str | None, channel: str
) -> tuple[str | None, str | None]:
    """Stable, non-reversible keys. A user id (e.g. WhatsApp number) is preferred so an incident survives a new
    Kipps session; a conversation id alone is used when no user id is sent."""
    user = (user_id or "").strip().lower()
    conv = (conversation_id or "").strip()
    channel = (channel or "whatsapp").strip().lower()
    if user:
        return _hmac(settings, f"conv|{channel}|user|{user}"), _hmac(settings, f"user|{user}")
    if conv:
        return _hmac(settings, f"conv|{channel}|conv|{conv}"), None
    return None, None


def kipps_contact_code(settings: Settings, conversation_key: str) -> str:
    """The rfd_contact code of a WhatsApp conversation: the Kipps gateway returns it, Kipps saves it on the
    contact, and n8n finds the contact (and so the phone number) by it to send a notification. Not reversible."""
    return conversation_identity(settings, None, f"kipps-contact|{conversation_key}", "whatsapp")[0][:32]


def _state_from_row(row: Conversation) -> ConversationState:
    collected: dict[str, FieldValue] = {}
    for key, value in (row.collected or {}).items():
        try:
            IncidentField(key)
            collected[key] = FieldValue.model_validate(value)
        except ValueError:
            logger.warning("conversation_bad_collected_field field=%s", key)
    pending = None
    if row.pending_question:
        try:
            pending = IncidentField(row.pending_question)
        except ValueError:
            pending = None
    try:
        status = WorkflowStatus(row.workflow_status or "idle")
    except ValueError:
        status = WorkflowStatus.IDLE
    try:
        action = Action(row.current_action) if row.current_action else None
    except ValueError:
        action = None
    return ConversationState(
        conversation_key=row.conversation_key,
        language=row.language,
        current_action=action,
        workflow="incident_collection" if row.workflow == "incident_collection" else None,
        workflow_status=status,
        collected=collected,
        missing=[IncidentField(m) for m in (row.missing or []) if m in IncidentField._value2member_map_],
        pending_question=pending,
        question_attempts=row.question_attempts or 0,
        last_triage=row.last_triage,
        last_investigation=row.last_investigation,
        complaint_draft=row.complaint_draft,
        closed_workflows=list(row.closed_workflows or []),
        handoff_requested=row.handoff_requested_at is not None,
        message_count=row.message_count or 0,
        facts=dict(row.facts or {}),
        summary=row.summary,
    )


class ConversationHandle:
    """One locked conversation for the duration of one incoming message."""

    def __init__(self, session: Session, row: Conversation) -> None:
        self.session = session
        self.row = row

    def state(self) -> ConversationState:
        return _state_from_row(self.row)

    def history(self, limit: int) -> list[ConversationTurn]:
        if limit <= 0:
            return []
        rows = self.session.execute(
            select(ConversationMessage.role, ConversationMessage.text)
            .where(ConversationMessage.conversation_id == self.row.id)
            .order_by(ConversationMessage.id.desc())
            .limit(limit)
        ).all()
        return [ConversationTurn(role=r.role, text=r.text[:5000]) for r in reversed(rows) if r.role in ("user", "assistant")]

    def duplicate_reply(self, external_message_id: str | None) -> str | None:
        if not external_message_id:
            return None
        user_msg = self.session.execute(
            select(ConversationMessage.id).where(
                ConversationMessage.conversation_id == self.row.id,
                ConversationMessage.external_message_id == external_message_id,
            )
        ).scalar_one_or_none()
        if user_msg is None:
            return None
        reply = self.session.execute(
            select(ConversationMessage.text).where(
                ConversationMessage.conversation_id == self.row.id, ConversationMessage.in_reply_to == user_msg
            )
        ).scalar_one_or_none()
        return reply

    def save(
        self,
        state: ConversationState,
        *,
        user_text: str,
        reply: str,
        action: Action,
        triage: dict | None,
        investigation: dict | None,
        external_message_id: str | None,
        request_id: str,
    ) -> None:
        row = self.row
        user_msg = ConversationMessage(
            conversation_id=row.id,
            role="user",
            text=redact_secrets(user_text)[:20000],
            action=action.value,
            triage=triage,
            investigation=investigation,
            external_message_id=external_message_id,
            request_id=request_id,
        )
        self.session.add(user_msg)
        self.session.flush()
        self.session.add(
            ConversationMessage(
                conversation_id=row.id,
                role="assistant",
                text=reply[:20000],
                action=action.value,
                in_reply_to=user_msg.id,
                request_id=request_id,
            )
        )
        row.language = state.language
        row.current_action = action.value
        row.workflow = state.workflow
        row.workflow_status = state.workflow_status.value
        row.collected = {k: v.model_dump() for k, v in state.collected.items()}
        row.missing = [m.value for m in state.missing]
        row.pending_question = state.pending_question.value if state.pending_question else None
        row.question_attempts = state.question_attempts
        row.last_triage = state.last_triage
        row.last_investigation = state.last_investigation
        row.complaint_draft = state.complaint_draft
        row.closed_workflows = state.closed_workflows
        row.facts = state.facts or None
        row.summary = state.summary
        if state.handoff_requested and row.handoff_requested_at is None:
            row.handoff_requested_at = datetime.now(timezone.utc)
        row.message_count = (row.message_count or 0) + 2
        row.updated_at = datetime.now(timezone.utc)


class ConversationStore:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._tables_ready = False
        self._lock = threading.Lock()

    def ensure_tables(self) -> None:
        """Create the Agent 3 tables (and, Milestone 2, the support-case tables that reference them) if missing.
        checkfirst: never touches existing tables or data. Full migrations stay in Database.init_schema()."""
        if self._tables_ready:
            return
        with self._lock:
            if not self._tables_ready:
                from app.db.models import CaseEvent, CaseNote, SupportAgent, SupportCase, SupportTeam

                tables = [Conversation, ConversationMessage, SupportTeam, SupportAgent, SupportCase, CaseNote, CaseEvent]
                Base.metadata.create_all(self.db.engine, tables=[t.__table__ for t in tables], checkfirst=True)
                self._tables_ready = True

    def _insert_ignore(self, session: Session, conversation_key: str, user_ref: str | None, channel: str) -> None:
        values = {
            "conversation_key": conversation_key,
            "user_ref": user_ref,
            "channel": channel,
            "workflow_status": WorkflowStatus.IDLE.value,
            "collected": {},
            "missing": [],
            "closed_workflows": [],
            "question_attempts": 0,
            "message_count": 0,
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        }
        if self.db.dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        elif self.db.dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:  # pragma: no cover - other databases: plain get-or-create
            if session.execute(select(Conversation.id).where(Conversation.conversation_key == conversation_key)).first():
                return
            session.add(Conversation(**values))
            session.flush()
            return
        stmt = insert(Conversation).values(**values).on_conflict_do_nothing(index_elements=["conversation_key"])
        session.execute(stmt)

    def peek(self, conversation_key: str) -> ConversationState | None:
        self.ensure_tables()
        with self.db.session() as session:
            row = session.execute(select(Conversation).where(Conversation.conversation_key == conversation_key)).scalar_one_or_none()
            return _state_from_row(row) if row is not None else None

    @contextmanager
    def open(self, conversation_key: str, user_ref: str | None, channel: str) -> Iterator[ConversationHandle]:
        self.ensure_tables()
        with self.db.session() as session:
            self._insert_ignore(session, conversation_key, user_ref, channel)
            row = session.execute(
                select(Conversation).where(Conversation.conversation_key == conversation_key).with_for_update()
            ).scalar_one()
            yield ConversationHandle(session, row)
