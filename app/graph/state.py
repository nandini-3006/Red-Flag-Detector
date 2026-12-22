"""IN SIMPLE WORDS:
The two "bags" of data the Agent 3 LangGraph passes between its nodes for one message:
- GraphState: small, JSON-only, REDACTED facts about the turn (which route, which agents ran, action, reply...).
  This is what the LangGraph checkpointer saves (one checkpoint per turn, thread_id = hashed conversation key).
- GraphContext: everything else the nodes need but that must NOT be saved in a checkpoint: the raw message
  (may contain an OTP), the services (Agents 1-3), the locked database handle and the in-memory conversation state.
  It is passed with LangGraph's runtime `context`, which is never persisted.
FLOW: Agent3Service.handle -> GraphContext(...) + initial GraphState -> graph.invoke(state, context=ctx)
      -> nodes read/modify ctx and return small GraphState updates -> checkpoint saved at the end of the turn
WHAT'S INSIDE (technical, in easy words):
- GraphState (TypedDict): turn, message_redacted, controller, triage_ran, triage, investigation_ran,
  investigation, investigate_next, reused, has_open_case, next_action, decision, action, reply, response_source, workflow_status, pending_question,
  support_case, summary, path, notes. `path` is reset at the start of every turn (no reducer), so each
  checkpoint shows exactly the nodes of that turn.
- GraphContext (dataclass): settings, service (Agent3Service), inp (Agent3Input), handle (locked
  ConversationHandle | None), cache (ConversationCache | None), key, stateful, conv (ConversationState),
  history, cache_status, controller decision, triage objects, decision, investigation, language, reply,
  notes, path, support case info, has_open_case, evidence_checked, version_before.
Used by app/graph/nodes.py and app/graph/builder.py."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypedDict

from app.schemas.agent3 import ActionDecision, Agent3Input, ConversationState
from app.schemas.triage import ConversationTurn, TriageResult


class GraphState(TypedDict, total=False):
    turn: int
    message_redacted: str
    controller: dict
    triage_ran: bool
    triage: dict | None
    investigation_ran: bool
    investigation: dict | None
    investigate_next: bool
    reused: dict | None
    has_open_case: bool
    next_action: str
    decision: dict
    action: str
    reply: str
    response_source: str
    workflow_status: str
    pending_question: str | None
    support_case: dict | None
    summary: str | None
    path: list[str]
    notes: list[str]


@dataclass
class GraphContext:
    settings: Any
    service: Any  # services.agent3_service.Agent3Service (agents + helpers)
    inp: Agent3Input
    handle: Any = None  # services.conversation_store.ConversationHandle (row locked for this turn)
    cache: Any = None  # services.conversation_cache.ConversationCache
    key: str | None = None
    stateful: bool = False
    conv: ConversationState = field(default_factory=ConversationState)
    history: list[ConversationTurn] = field(default_factory=list)
    cache_status: str = "stateless"
    controller: Any = None  # services.conversation_controller.ControllerDecision
    asked_before: str | None = None  # what the bot's previous reply asked about
    triage: TriageResult | None = None  # Agent 1 result, only if Agent 1 ran this turn
    triage_eff: TriageResult | None = None  # what the selector / responder used (Agent 1 or a neutral triage)
    decision: ActionDecision | None = None
    investigation: dict | None = None  # Agent 2 summary, only if Agent 2 ran this turn
    investigation_detail: dict | None = None  # full Agent 2 result (debug endpoint only, never saved)
    lang: str = "en"
    lang_name: str = "English"
    detected_language: str | None = None  # language of this message (the reply language is conv.language)
    reply: str = ""
    source: str = "template"
    notes: list[str] = field(default_factory=list)
    path: list[str] = field(default_factory=list)
    support_case: dict | None = None
    has_open_case: bool = False  # the conversation already had an open support case when this message arrived
    open_follow_up: dict | None = None  # that case's follow-up state (services/case_notifications.py)
    follow_up_outcome: str | None = None  # this message answered the follow-up: ok | help | opt_out
    evidence_checked: bool = False  # Agent 2 ran in this message (the evidence loop runs at most once)
    findings_updated: bool = False  # the conversation's saved Agent 2 findings changed in this message
    case_created: bool = False
    # Why the dashboard case link goes in this reply: "draft" (the complaint draft is displayed) or "request" (the
    # user asked for the case / dashboard link). None = no link (case creation, questions, handoff, confirmation).
    case_link_reason: str | None = None
    reply_tail: str = ""  # text that follows the case link (the pending Panic Mode question after a link request)
    case_became_critical: bool = False
    version_before: int = 0
