"""IN SIMPLE WORDS:
The front door of Agent 3 for every incoming chat message (WhatsApp / Kipps or the test chat client). It finds
the user's conversation, locks it so two messages from the same person never mix, and runs the ONE Agent 3
LangGraph: Agent 3's controller first, then Agent 1 / Agent 2 only when needed, then normal answer / Panic Mode
/ human handoff, support case, save. After the database commit it refreshes the Redis cache and queues
background work (Celery). It always returns a reply, even if Gemini, Redis or the database is down.
FLOW: message -> hashed user id -> (Redis: same message_id answered before? -> stored reply)
      -> lock + load conversation (PostgreSQL) -> duplicate message_id? -> LangGraph (app/graph) -> commit
      -> Redis history/state/summary + reply cache -> Celery notification for new / critical cases -> reply
WHAT'S INSIDE (technical, in easy words):
- class Agent3Service(settings, triage_agent, investigation_service, store, gemini, use_database, cache):
  holds Agent 1 (triage_agent), Agent 2 (_investigation_service()), the ResponseAgent and IncidentCollector that
  the graph nodes use.
  .handle(Agent3Input) -> Agent3Result: the flow above. With no user_id / conversation_id it runs the graph
    stateless (no memory, no support case, no checkpoint); if the database fails it still answers
    (persisted=False). Agent3Result.graph_path / controller / cache show what happened in this turn.
  ._run_graph(ctx, thread_id): graph.invoke(state, {"thread_id": hashed key}, context=ctx, durability="exit"):
    one LangGraph checkpoint per turn; the raw message only travels in `context` (never checkpointed).
  ._after_commit(): Redis append (version-checked) + reply cache; enqueue app.tasks.jobs.notify_support_case.
- summarize_investigation(InvestigationResult) -> dict: compact Agent 2 result (verdict, risk, warning signs,
  matched official reports, actions) that is stored and given to the Response Agent and complaint draft.
- get_agent3_service() -> Agent3Service: one shared instance (reuses Agent 1 and Agent 2 from the routes).
Used by routes/message.py (POST /api/v1/message and the POST /api/v1/agent3 debug endpoint) and the demo seed."""

from __future__ import annotations

import logging
import time
from functools import lru_cache

from app.agents.incident_collector import IncidentCollector
from app.agents.response_agent import ResponseAgent
from app.agents.triage_agent import TriageAgent
from app.config import Settings, get_settings
from app.schemas.agent3 import Action, ActionDecision, Agent3Input, Agent3Result, ComplaintDraft, ConversationState
from app.schemas.investigation import InvestigationResult
from app.schemas.triage import ConversationTurn
from app.graph.state import GraphContext
from app.services.conversation_cache import ConversationCache
from app.services.conversation_store import ConversationStore, conversation_identity
from app.utils.input_normalizer import canonical_text
from app.utils.secret_redaction import redact_secrets
from app.services.gemini_service import GeminiService
from app.services.investigation_service import InvestigationService

logger = logging.getLogger(__name__)


def summarize_investigation(result: InvestigationResult) -> dict:
    return {
        "verdict": result.verdict.value,
        "risk_score": result.risk_score,
        "risk_level": result.risk_level.value,
        "confidence": round(result.confidence, 2),
        "scam_category": result.scam_category.value,
        "warning_signs": [w.label for w in result.warning_signs][:8],
        "matched_reports": [r.model_dump(mode="json") for r in result.matched_reports][:8],
        "matched_campaigns": [
            {"campaign_id": c.campaign_id, "label": c.label, "status": c.status} for c in result.matched_campaigns
        ][:5],
        "recommended_actions": list(result.recommended_actions)[:6],
        "escalation_level": result.escalation.level.value,
        "evidence_count": len(result.evidence),
        "analysis_method": result.analysis_method,
        "explanation": result.explanation[:600],
    }


class Agent3Service:
    """Holds the agents (Agent 1, Agent 2, Response Agent, Incident Collector) and runs the Agent 3 LangGraph."""

    def __init__(
        self,
        settings: Settings,
        *,
        triage_agent: TriageAgent,
        investigation_service: InvestigationService | None = None,
        store: ConversationStore | None = None,
        gemini: GeminiService | None = None,
        use_database: bool = True,
        cache: ConversationCache | None = None,
    ) -> None:
        self.settings = settings
        self.triage_agent = triage_agent
        self._investigation = investigation_service
        self._store = store
        self._use_database = use_database
        self._cache = cache
        self.responder = ResponseAgent(settings, gemini)
        self.collector = IncidentCollector()
        self._seeded = False

    # -------------------------------------------------------------- dependencies (lazy)

    def _investigation_service(self) -> InvestigationService:
        if self._investigation is None:
            from app.routes.investigation import get_investigation_service

            self._investigation = get_investigation_service()
        return self._investigation

    def _conversation_store(self) -> ConversationStore | None:
        if self._store is not None or not self._use_database:
            return self._store
        try:
            from app.intelligence.runtime import get_runtime

            runtime = get_runtime()
            if runtime.db is not None:
                self._store = ConversationStore(runtime.db, self.settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("agent3_store_unavailable error=%s", type(exc).__name__)
        return self._store

    def peek(self, user_id: str | None, conversation_id: str | None, channel: str) -> ConversationState | None:
        """The saved conversation, read only (voice notes: language, and is Panic Mode collecting answers?)."""
        key, _ = conversation_identity(self.settings, user_id, conversation_id, channel)
        store = self._conversation_store() if key else None
        return store.peek(key) if store is not None else None

    def _conversation_cache(self) -> ConversationCache | None:
        if self._cache is None:
            from app.services.conversation_cache import get_cache

            self._cache = get_cache()
        return self._cache if self._cache.enabled else None

    # -------------------------------------------------------------- pipeline

    def handle(self, inp: Agent3Input) -> Agent3Result:
        started = time.monotonic()
        inp = inp.model_copy(update={"message": canonical_text(inp.message)})
        key, user_ref = conversation_identity(self.settings, inp.user_id, inp.conversation_id, inp.channel)
        store = self._conversation_store() if key else None
        cache = self._conversation_cache() if key else None
        result: Agent3Result | None = None
        ctx: GraphContext | None = None

        if key and cache is not None and inp.message_id:
            cached = cache.get_reply(key, inp.message_id)  # Kipps retry: answered without locking or re-running
            if cached is not None:
                return self._duplicate(cached, key, source="redis")

        if key and store is not None:
            try:
                with store.open(key, user_ref, inp.channel) as handle:
                    duplicate = handle.duplicate_reply(inp.message_id)
                    if duplicate is not None:
                        if cache is not None:
                            cache.set_reply(key, inp.message_id, duplicate)
                        return self._duplicate(duplicate, key, source="database", state=handle.state())
                    ctx = GraphContext(
                        settings=self.settings, service=self, inp=inp, handle=handle, cache=cache, key=key, stateful=True,
                    )
                    self._run_graph(ctx, thread_id=key)
                    result = self._result(ctx)
                # committed: refresh the cache and queue background work (never before the commit)
                result.persisted = True
                result.conversation_ref = key[:16]
                self._after_commit(ctx, key, inp)
            except Exception as exc:  # noqa: BLE001 - never lose the reply because of the database
                logger.exception("agent3_state_failed request_id=%s error=%s", inp.request_id, type(exc).__name__)
                if cache is not None:
                    cache.invalidate(key)
                if ctx is not None and ctx.decision is not None and ctx.reply:
                    result = self._result(ctx)
                    result.persisted = False
                    result.notes.append("conversation state could not be saved")
                else:
                    result = None
        if result is None:
            ctx = GraphContext(settings=self.settings, service=self, inp=inp, stateful=False)
            self._run_graph(ctx, thread_id=None)
            result = self._result(ctx)
            if not key:
                result.notes.append("no user_id or conversation_id: stateless reply")
        logger.info(
            "agent3_done request_id=%s route=%s path=%s action=%s workflow=%s pending=%s source=%s persisted=%s "
            "cache=%s duration_ms=%d",
            inp.request_id, (result.controller or {}).get("route"), ">".join(result.graph_path), result.action.value,
            result.workflow_status.value, result.pending_question.value if result.pending_question else None,
            result.response_source, result.persisted, result.cache, int((time.monotonic() - started) * 1000),
        )
        return result

    def _run_graph(self, ctx: GraphContext, *, thread_id: str | None) -> None:
        from app.graph.builder import get_graph

        graph = get_graph(stateful=thread_id is not None)
        initial = {"message_redacted": redact_secrets(ctx.inp.message)[:2000], "path": [], "notes": []}
        config = {"configurable": {"thread_id": thread_id}} if thread_id else {}
        try:
            graph.invoke(initial, config, context=ctx, durability="exit")
        except Exception as exc:
            # A checkpoint write failure must not lose the turn: the conversation itself is saved by
            # save_state in the locked transaction; the checkpoint is only the run record.
            if ctx.path and ctx.path[-1] == "save_state":
                logger.warning("langgraph_checkpoint_write_failed error=%s", type(exc).__name__)
                ctx.notes.append("graph checkpoint could not be saved")
                return
            raise

    def _result(self, ctx: GraphContext) -> Agent3Result:
        st = ctx.conv
        complaint = ComplaintDraft.model_validate(st.complaint_draft) if st.complaint_draft else None
        return Agent3Result(
            reply=ctx.reply,
            action=ctx.decision.action,
            decision=ctx.decision,
            triage=ctx.triage,
            investigation=ctx.investigation,
            workflow_status=st.workflow_status,
            pending_question=st.pending_question,
            collected=dict(st.collected),
            missing=list(st.missing),
            complaint=complaint,
            response_source=ctx.source,  # type: ignore[arg-type]
            support_case=ctx.support_case,
            notes=list(ctx.notes),
            detected_language=ctx.detected_language,
            preferred_language=st.language,
            graph_path=list(ctx.path),
            controller=ctx.controller.as_dict() if ctx.controller else None,
            cache=ctx.cache_status,
            investigation_detail=ctx.investigation_detail,
            saved_findings=st.last_investigation,
        )

    @staticmethod
    def _duplicate(reply: str, key: str, *, source: str, state: ConversationState | None = None) -> Agent3Result:
        state = state or ConversationState()
        action = state.current_action or Action.NORMAL_RESPONSE
        return Agent3Result(
            reply=reply,
            action=action,
            decision=ActionDecision(action=action, reasons=[f"duplicate message_id: stored reply returned ({source})"]),
            workflow_status=state.workflow_status,
            preferred_language=state.language,
            response_source="duplicate",
            persisted=True,
            conversation_ref=key[:16],
            graph_path=[],
            cache="redis_hit" if source == "redis" else "database",
        )

    def _after_commit(self, ctx: GraphContext, key: str, inp: Agent3Input) -> None:
        cache = ctx.cache
        if cache is not None:
            from app.services.conversation_cache import state_meta

            new_version = ctx.version_before + 2
            turns = [ConversationTurn(role="user", text=redact_secrets(inp.message)), ConversationTurn(role="assistant", text=ctx.reply)]
            meta = state_meta(ctx.conv, new_version, (ctx.support_case or {}).get("case_ref"))
            if not cache.append(key, ctx.version_before, turns, meta, ctx.conv.summary):
                # Cache was empty/stale: the next message rebuilds it from PostgreSQL.
                pass
            cache.set_reply(key, inp.message_id, ctx.reply)
        if ctx.support_case and (ctx.case_created or ctx.case_became_critical):
            from app.tasks import enqueue

            enqueue(
                "app.tasks.jobs.notify_support_case",
                ctx.support_case["id"], "created" if ctx.case_created else "became_critical",
            )


@lru_cache
def get_agent3_service() -> Agent3Service:
    from app.routes.message import get_triage_agent

    return Agent3Service(get_settings(), triage_agent=get_triage_agent())
