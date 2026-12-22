"""IN SIMPLE WORDS:
The steps (nodes) of the Agent 3 LangGraph, laid out like the team's architecture diagram. Agent 3's Conversation
Manager reads every message first. If Agents 1 & 2 must look at it (new story, emergency, new message) Agent 1
runs, then Agent 2, and their findings are saved in the conversation; otherwise the saved findings are reused.
Agent 3 then decides the next action: new suspicious evidence goes to Agent 2 first (once), then one branch runs:
Respond, Incident Collector (Panic Mode) or Create / Update Support Case (human handoff), and the state is saved.
FLOW: load_conversation -> conversation_manager --(Agents 1&2 already ran? no)--> run_triage -> run_investigation
        -> save_findings -> decide_action
      conversation_manager --(yes)--> reuse_findings -> decide_action
      decide_action --(new suspicious evidence)--> run_investigation -> save_findings -> decide_action (once)
                    --(normal response)--> respond -> [support_case if a case is open] -> save_state
                    --(Panic Mode)--> incident_collector -> support_case -> save_state
                    --(human handoff)--> support_case -> save_state
WHAT'S INSIDE (technical, in easy words):
- load_conversation (Incoming Message): state from the locked `conversations` row (or empty when stateless);
  history from Redis when the cached version equals the row's message_count, else from PostgreSQL (cache rebuilt).
- conversation_manager: services/conversation_controller.decide() (route + whether Agent 1 must run: it reruns for
  any new story or emergency words, never for small talk / follow-ups / Panic Mode answers); facts + summary;
  notes whether the conversation already has an open support case.
- run_triage: Agent 1 on the message (or the controller's restatement for a "yes" to a harm question).
- run_investigation: Agent 2 (InvestigationService). Runs after every Agent 1 run, and for new evidence.
  Failure -> note + safe fallback (never raises).
- save_findings: this turn's Agent 1 / Agent 2 results become the conversation's saved findings (merge_findings):
  a check that found nothing never erases earlier evidence, the SAME scam category is merged (stronger verdict +
  combined official reports), a different, at-least-as-strong scam replaces it; evidence checked during Panic Mode is kept in facts["evidence_checks"] and
  never replaces the incident's investigation.
- reuse_findings: Agent 1 skipped; a neutral triage that carries only the saved intent (never old emergency
  signals, so a finished incident cannot restart Panic Mode). The saved findings stay in the summary / case.
- decide_action: new suspicious evidence not yet checked in this message -> Agent 2 (once per message);
  else the existing deterministic select_action() -> normal_response | panic_mode | human_handoff.
- respond / incident_collector: ResponseAgent (Agent 2's verdict line only for messages that are something to
  check) and IncidentCollector (start / advance / add_evidence / resume).
- support_case: handoff reply (for a handoff) + support_case_service.sync_from_conversation in a SAVEPOINT;
  notes whether a case was created or became critical (for the Celery notification task).
- save_state: facts (+ what the bot asked), rolling summary, then ConversationHandle.save() (redacted).
- route_after_manager / route_after_triage / route_next_action / route_after_respond: the conditional edges.
Every node returns a small JSON update for the checkpoint; heavy objects stay in GraphContext (not persisted)."""

from __future__ import annotations

import logging
import re

from langgraph.runtime import Runtime

from app.agents.action_selector import PANIC_SIGNALS, select_action
from app.agents.incident_collector import IncidentCollector, _SHOW_DRAFT_RE, is_continue
from app.agents.response_agent import fallback_body, verdict_header
from app.graph.state import GraphContext, GraphState
from app.schemas.agent3 import Action, ComplaintDraft, WorkflowStatus
from app.schemas.investigation import InvestigationInput
from app.schemas.triage import Intent, Route, TriageInput, TriageResult
from app.services import agent3_messages as M
from app.services import conversation_controller as C
from app.services import language_policy as L
from app.services.complaint_generator import render_complaint
from app.services.conversation_cache import state_meta

logger = logging.getLogger(__name__)


def _step(ctx: GraphContext, name: str) -> dict:
    ctx.path.append(name)
    return {"path": list(ctx.path)}


def _apply_language_choice(ctx: GraphContext) -> None:
    """The user's own choice, from the picker or from the message ("reply in Tamil"; the message wins). It is kept
    until the next choice. Nothing else in the conversation changes."""
    facts = dict(ctx.conv.facts or {})
    if ctx.inp.language == "auto":
        facts.pop("language_explicit", None)
    chosen = L.switch_request(ctx.inp.message)[0] or L.parse_language(ctx.inp.language)
    if chosen:
        ctx.conv.language = chosen.value
        facts["language_explicit"] = True
    ctx.conv.facts = facts


def _set_language(ctx: GraphContext) -> None:
    # A "yes" is given to Agent 1 as an English sentence (triage_message): its language is not the user's.
    by_agent1 = ctx.triage.language if ctx.triage and not ctx.controller.triage_message else None
    detected = L.detected_language(ctx.inp.message, by_agent1)
    ctx.detected_language = detected.value
    ctx.lang_name = ctx.conv.language = L.next_language(ctx.conv, ctx.inp.message, detected)
    ctx.lang = M.lang_key(ctx.lang_name)


# ---------------------------------------------------------------- nodes


def load_conversation(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    ctx = runtime.context
    limit = ctx.settings.agent3_history_turns
    if ctx.handle is not None:
        ctx.conv = ctx.handle.state()
        ctx.version_before = ctx.conv.message_count
        if ctx.inp.context:
            ctx.history, ctx.cache_status = list(ctx.inp.context)[-limit:] if limit else [], "caller_context"
        else:
            cached = ctx.cache.history(ctx.key, ctx.version_before, limit) if ctx.cache and ctx.cache.enabled else None
            if cached is not None:
                ctx.history, ctx.cache_status = cached, "redis_hit"
            else:
                ctx.history = ctx.handle.history(limit)
                ctx.cache_status = "database"
                if ctx.cache and ctx.cache.enabled:
                    # Rebuild from PostgreSQL (the source of truth). A larger window is cached for later turns.
                    full = ctx.handle.history(ctx.settings.redis_history_turns)
                    if ctx.cache.rebuild(ctx.key, full, state_meta(ctx.conv, ctx.version_before), ctx.conv.summary):
                        ctx.cache_status = "rebuilt"
    else:
        ctx.history = list(ctx.inp.context)[-limit:] if limit else []
        ctx.cache_status = "stateless"
    ctx.asked_before = (ctx.conv.facts or {}).get("asked_about")
    out = _step(ctx, "load_conversation")
    out.update(turn=ctx.conv.message_count // 2 + 1, notes=[])
    return out


def _has_open_case(ctx: GraphContext) -> bool:
    if ctx.handle is None or not ctx.settings.support_cases_enabled:
        return False
    try:
        from sqlalchemy import select

        from app.db.models import SupportCase

        row = ctx.handle.session.execute(
            select(SupportCase.id, SupportCase.follow_up).where(SupportCase.open_key == ctx.handle.row.id)
        ).first()
        ctx.open_follow_up = row.follow_up if row is not None else None
        return row is not None
    except Exception:  # noqa: BLE001 - only decides whether an existing case gets this turn's update
        return False


def conversation_manager(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Agent 3: Conversation Manager. Understands the message in the context of the conversation and decides
    whether fresh findings are needed (Agent 1, then Agent 2) or the saved findings can be reused."""
    ctx = runtime.context
    last_assistant = next((t.text for t in reversed(ctx.history) if t.role == "assistant"), None)
    _apply_language_choice(ctx)
    decision = C.decide(ctx.inp.message, ctx.conv, last_assistant=last_assistant)
    if not ctx.settings.agent3_run_investigation:
        decision.run_investigation = False
    ctx.controller = decision
    ctx.conv.facts = C.observe_user_message(ctx.conv.facts, ctx.inp.message, decision, asked=ctx.asked_before)
    ctx.conv.summary = C.build_summary(ctx.conv, ctx.settings.conversation_summary_max_chars)
    ctx.has_open_case = _has_open_case(ctx)
    out = _step(ctx, "conversation_manager")
    out["controller"] = decision.as_dict()
    out["has_open_case"] = ctx.has_open_case
    return out


def run_triage(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Agent 1: Triage. Always followed by Agent 2 (unless investigation is switched off in settings)."""
    ctx = runtime.context
    text = ctx.controller.triage_message or ctx.inp.message
    ctx.triage = ctx.service.triage_agent.run(TriageInput(message=text, context=ctx.history, request_id=ctx.inp.request_id))
    ctx.triage_eff = ctx.triage
    _set_language(ctx)
    out = _step(ctx, "run_triage")
    out.update(
        triage_ran=True,
        triage={k: ctx.triage.model_dump(mode="json").get(k) for k in ("intent", "language", "urgency", "signals", "route", "classifier")},
        investigate_next=bool(ctx.settings.agent3_run_investigation),
    )
    return out


def _triage_for_investigation(ctx: GraphContext) -> TriageResult:
    if ctx.triage is not None:
        return ctx.triage
    if ctx.conv.last_triage:
        try:
            return TriageResult.model_validate(ctx.conv.last_triage)
        except Exception:  # noqa: BLE001
            pass
    return C.neutral_triage(ctx.conv, intent=Intent.VERIFY, route=Route.AGENT_2_INVESTIGATION, reason="evidence check")


def run_investigation(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Agent 2: Investigation against the stored scam intelligence. Failure -> note, never raises."""
    ctx = runtime.context
    from app.services.agent3_service import summarize_investigation

    ctx.evidence_checked = True  # the evidence loop runs at most once per message
    try:
        inv = ctx.service._investigation_service().investigate(
            InvestigationInput(
                message=ctx.inp.message, triage=_triage_for_investigation(ctx), context=ctx.history,
                request_id=ctx.inp.request_id,
            )
        )
        ctx.investigation = summarize_investigation(inv)
        ctx.investigation_detail = inv.model_dump(mode="json")
    except Exception:  # noqa: BLE001
        logger.exception("agent3_investigation_failed request_id=%s", ctx.inp.request_id)
        ctx.notes.append("Agent 2 failed: reply uses the safe fallback")
    out = _step(ctx, "run_investigation")
    out.update(
        investigation_ran=ctx.investigation is not None,
        investigation={k: (ctx.investigation or {}).get(k) for k in ("verdict", "risk_score", "scam_category")} if ctx.investigation else None,
    )
    return out


_VERDICT_RANK = {"KNOWN_SCAM": 3, "SUSPICIOUS": 2, "INSUFFICIENT_EVIDENCE": 1, "UNKNOWN": 1, "SAFE": 0}


def _report_key(r: dict) -> str:
    return str(r.get("record_id") or r.get("url") or r.get("title") or "")


def _rank(f: dict) -> tuple[int, int]:
    return _VERDICT_RANK.get(f.get("verdict"), 1), f.get("risk_score") or 0


def merge_findings(saved: dict | None, new: dict) -> dict:
    """The conversation's saved Agent 2 findings, updated with a new check:
    - nothing saved yet -> the new check;
    - the new check found no scam of its own (SAFE / unknown category, e.g. "can you send me the case link?")
      -> the saved findings stay: a message with nothing suspicious in it never erases earlier evidence;
    - SAME scam category (the story, then "I lost money") -> stronger verdict kept + official reports combined;
    - a DIFFERENT scam category -> replaces the saved findings only when it is at least as strong (a new,
      clearly suspicious scam); reports of another scam are never mixed into this one."""
    if not saved:
        return new
    if new.get("scam_category") in (None, "unknown") or new.get("verdict") == "SAFE":
        return saved if _rank(saved) >= _rank(new) else new
    if saved.get("scam_category") != new.get("scam_category"):
        return new if _rank(new) >= _rank(saved) else saved
    base, other = (new, saved) if _rank(new) >= _rank(saved) else (saved, new)
    reports, seen = [], set()
    for r in (base.get("matched_reports") or []) + (other.get("matched_reports") or []):
        k = _report_key(r)
        if k and k not in seen:
            seen.add(k)
            reports.append(r)
    reports.sort(key=lambda r: r.get("match_type") == "category")  # real matches first, category-only last
    signs = list(dict.fromkeys((base.get("warning_signs") or []) + (other.get("warning_signs") or [])))
    return {**base, "matched_reports": reports[:8], "warning_signs": signs[:8]}


def save_findings(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Save Findings in Conversation State: this turn's Agent 1 / Agent 2 results become the conversation's
    saved findings (reused by later messages). Evidence checked during Panic Mode is kept beside the incident's
    own investigation, never replacing it (the complaint draft cites the incident's investigation)."""
    ctx = runtime.context
    if ctx.triage is not None:
        ctx.conv.last_triage = ctx.triage.model_dump(mode="json")
    if ctx.investigation is not None:
        if ctx.conv.workflow_active and ctx.controller.new_indicators:
            checks = list(ctx.conv.facts.get("evidence_checks") or [])
            checks.append({"indicators": ctx.controller.new_indicators[:5], "verdict": ctx.investigation.get("verdict"),
                           "risk_score": ctx.investigation.get("risk_score")})
            ctx.conv.facts = {**ctx.conv.facts, "evidence_checks": checks[-10:]}
        else:
            merged = merge_findings(ctx.conv.last_investigation, ctx.investigation)
            ctx.findings_updated = merged is not ctx.conv.last_investigation
            ctx.conv.last_investigation = merged
    ctx.conv.summary = C.build_summary(ctx.conv, ctx.settings.conversation_summary_max_chars)
    return _step(ctx, "save_findings")


def reuse_findings(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Reuse Saved Findings: Agents 1 & 2 already looked at this conversation and the message brings no new
    story or emergency. The saved findings stay the reference (summary, support case); for the decision only
    the saved intent is carried, never old emergency signals, so a finished incident cannot restart itself."""
    ctx = runtime.context
    ctx.triage_eff = _neutral_for_route(ctx)
    _set_language(ctx)
    out = _step(ctx, "reuse_findings")
    saved = ctx.conv.last_investigation or {}
    out["reused"] = {
        "triage_intent": (ctx.conv.last_triage or {}).get("intent"),
        "investigation": {k: saved.get(k) for k in ("verdict", "risk_score", "scam_category")} if saved else None,
    }
    return out


def _neutral_for_route(ctx: GraphContext) -> TriageResult:
    route = ctx.controller.route
    if route == C.SMALLTALK:
        return C.neutral_triage(ctx.conv, intent=Intent.CHITCHAT, route=Route.CHITCHAT_RESPONSE, reason="small talk (Agent 1 skipped)")
    if route == C.FOLLOW_UP:
        intent = Intent.LEARN
        try:
            intent = Intent((ctx.conv.last_triage or {}).get("intent") or "learn")
        except ValueError:
            pass
        if intent in (Intent.RECOVER, Intent.VERIFY):
            intent = Intent.LEARN  # a follow-up never re-triggers a check or an emergency by itself
        return C.neutral_triage(ctx.conv, intent=intent, route=Route.INFO_RESPONSE, reason="follow-up (Agent 1 skipped)")
    return C.neutral_triage(ctx.conv, intent=Intent.UNCLEAR, route=Route.CLARIFICATION, reason=f"{route} (Agent 1 skipped)")


def decide_action(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Agent 3: Decide Action -> Next Action. New suspicious evidence that Agent 2 has not checked in this
    message goes to Agent 2 first (once per message), then this step runs again. Otherwise the deterministic
    Action Selector picks Normal response / Panic Mode / Human handoff."""
    ctx = runtime.context
    if ctx.triage_eff is None:  # defensive: every path sets it before this step
        ctx.triage_eff = _neutral_for_route(ctx)
        _set_language(ctx)
    if (
        ctx.controller.new_indicators
        and not ctx.evidence_checked
        and ctx.settings.agent3_run_investigation
    ):
        out = _step(ctx, "decide_action")
        out["next_action"] = "new_evidence"
        return out
    ctx.decision = select_action(ctx.triage_eff, ctx.conv, ctx.inp.message, ctx.investigation)
    if ctx.controller.route in (C.HUMAN_REQUEST,) and ctx.decision.action != Action.HUMAN_HANDOFF:
        ctx.notes.append("controller saw a human request but the selector disagreed")  # should not happen
    out = _step(ctx, "decide_action")
    action = ctx.decision.action
    out.update(
        decision=ctx.decision.model_dump(mode="json"), action=action.value,
        next_action={Action.PANIC_MODE: "panic_mode", Action.HUMAN_HANDOFF: "human_handoff"}.get(action, "normal_response"),
    )
    return out


def _show_verdict(ctx: GraphContext) -> bool:
    """Agent 2 runs after every Agent 1 run, but its verdict line ("looks suspicious" / "no warning signs") is only
    shown when the message is something to check: a scam to verify, new evidence, or a link/number/ID in it."""
    t = ctx.triage_eff
    return bool(
        ctx.controller.new_indicators
        or ctx.controller.route == C.NEW_EVIDENCE
        or (t is not None and (t.requires_investigation or t.route == Route.AGENT_2_INVESTIGATION or t.intent == Intent.VERIFY))
    )


# An explicit request for the case / dashboard link: "give me the link of my complaint", "case ka link bhejo",
# "dashboard link", "where can I see my case on the dashboard". The word link / url / dashboard is required, so
# ordinary answers ("the complaint number from the bank is ...") never trigger it.
_CASE_LINK_RE = re.compile(
    r"\b(link|url|dashboard)\b.{0,40}\b(case|complain\w*|complaint|shikayat|dashboard)\b"
    r"|\b(case|complain\w*|complaint|shikayat|dashboard)\b.{0,40}\b(link|url|dashboard)\b"
    r"|^\W*(dashboard|(case|complaint) link|link)\W*$|(केस|शिकायत|तक्रार|கேஸ்|புகார்|কেস|অভিযোগ).{0,20}(लिंक|லிங்க்|লিঙ্ক|লিংক|link)"
    r"|(लिंक|லிங்க்|লিঙ্ক|লিংক).{0,20}(केस|शिकायत|तक्रार|கேஸ்|புகார்|কেস|অভিযোগ)",
    re.IGNORECASE,
)


def is_case_link_request(message: str) -> bool:
    return bool(_CASE_LINK_RE.search(message or ""))


_FOLLOW_UP_MAX_WORDS = 15  # a longer message is a new story: normal reply (a "still need help" is still recorded)


def _follow_up_answer(ctx: GraphContext) -> str | None:
    """Is this message the answer to the open case's follow-up question? 'ok' | 'help' | 'opt_out' | None."""
    from app.services import case_notifications as CN

    from app.agents.incident_collector import is_cancel

    fu = ctx.open_follow_up
    msg = ctx.inp.message
    if not fu or fu.get("opted_out"):
        return None
    if fu.get("status") == "awaiting_reply":
        # The follow-up is the last thing we asked, so its answer wins over an unfinished Panic Mode question.
        if CN.is_opt_out(msg):
            return "opt_out"
        if len(msg.split()) > _FOLLOW_UP_MAX_WORDS:
            return None
        return CN.classify_reply(msg, (CN.awaiting_question(fu) or {}).get("yes_means", "help"))
    if fu.get("status") == "scheduled" and CN.is_opt_out(msg) and not (ctx.conv.workflow_active and is_cancel(msg)):
        return "opt_out"  # "stop follow ups" before the first one; a bare "stop" in Panic Mode still cancels it
    return None


def _language_switched(ctx: GraphContext) -> str:
    """Confirm the new language, then repeat in it what the user was looking at: the open question or the last
    scam check. In Panic Mode the incident collector repeats the pending question or the draft instead."""
    from app.services import case_notifications as CN

    parts = [M.text("language_switched", ctx.lang)]
    last_reply = next((t.text for t in reversed(ctx.history) if t.role == "assistant"), "")
    follow_up = CN.awaiting_question(ctx.open_follow_up)
    if follow_up:
        parts.append(follow_up["text"][ctx.lang])
    elif M.has_text(f"ask_done_{ctx.asked_before}"):
        parts.append(M.text(f"ask_done_{ctx.asked_before}", ctx.lang))
    elif ctx.conv.last_investigation and "/100)" in last_reply:
        parts += [verdict_header(ctx.conv.last_investigation, ctx.lang), fallback_body(ctx.conv.last_investigation, ctx.triage_eff, ctx.lang)]
    return "\n\n".join(p for p in parts if p)


def respond(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Respond (Normal response branch): Gemini reply checked by Python, or fixed text."""
    ctx = runtime.context
    st, lang = ctx.conv, ctx.lang
    if ctx.controller.route == C.LANGUAGE_SWITCH:
        ctx.reply, ctx.source = _language_switched(ctx), "template"
    elif ctx.decision.workflow_command == "cancel":
        st.closed_workflows = (st.closed_workflows + [IncidentCollector._archive(st)])[-5:]
        st.workflow_status = WorkflowStatus.CANCELLED
        st.pending_question = None
        ctx.reply, ctx.source = M.text("cancelled", lang), "template"
    elif (
        st.complaint_draft and st.workflow_status == WorkflowStatus.CONFIRMED and _SHOW_DRAFT_RE.search(ctx.inp.message)
        and ctx.triage_eff.intent != Intent.VERIFY
    ):
        ctx.reply, ctx.source = render_complaint(ComplaintDraft.model_validate(st.complaint_draft), lang), "template"
        ctx.case_link_reason = "draft"
    elif ctx.has_open_case and is_case_link_request(ctx.inp.message) and ctx.triage_eff.intent != Intent.VERIFY:
        # "give me the link of my complaint" -> support_case adds the reference and the dashboard link
        ctx.reply, ctx.source = M.text("case_status", lang), "template"
        ctx.case_link_reason = "request"
    elif (fu_outcome := _follow_up_answer(ctx)) is not None:
        # The answer to the case follow-up ("yes, got my money back", "still getting calls", "stop"):
        # support_case records it on the case; "help" goes to the case's team.
        ctx.follow_up_outcome = fu_outcome
        ctx.reply, ctx.source = M.text(f"followup_{fu_outcome}", lang), "template"
    else:
        fallback = None
        facts = st.facts or {}
        answered = set(facts.get("user_denied") or []) | set(facts.get("user_confirmed") or [])
        open_requests = [k for k in C.requested_kinds(ctx.inp.message) if k not in answered]
        if not _show_verdict(ctx) and open_requests and ctx.controller.route in (C.FOLLOW_UP, C.NEW_MESSAGE):
            # "They asked for my OTP" -> warn and ask whether it already happened (the next "no"/"yes" is understood).
            fallback = M.text(f"ask_done_{open_requests[0]}", lang)
        elif ctx.controller.route == C.FOLLOW_UP and not _show_verdict(ctx):
            denied_now = "NO to the bot's question" in " ".join(ctx.controller.reasons)
            fallback = M.text("followup_denied" if denied_now else "followup_generic", lang)
        shown = ctx.investigation if _show_verdict(ctx) else None
        ctx.reply, ctx.source = ctx.service.responder.respond(
            message=ctx.inp.message, triage=ctx.triage_eff, investigation=shown, decision=ctx.decision,
            history=ctx.history, lang=lang, lang_name=ctx.lang_name, request_id=ctx.inp.request_id,
            conversation_summary=st.summary, fallback_text=fallback,
        )
    st.current_action = ctx.decision.action
    out = _step(ctx, "respond")
    out["response_source"] = ctx.source
    return out


def incident_collector(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Incident Collector (Panic Mode branch): emergency steps, one question at a time, new evidence merged."""
    ctx = runtime.context
    st, lang, collector = ctx.conv, ctx.lang, ctx.service.collector
    draft_before = st.complaint_draft
    status_before = st.workflow_status
    if ctx.controller.route == C.LANGUAGE_SWITCH:
        # Same question (or draft) again in the new language; the message is not an answer, nothing is saved.
        ctx.reply = M.text("language_switched", lang) + "\n\n" + collector.resume_prompt(st, lang)
    elif ctx.decision.workflow_command != "start" and ctx.has_open_case and is_case_link_request(ctx.inp.message):
        # "send me my case link" in the middle of Panic Mode: answer it (support_case adds the reference + link),
        # then repeat the question we are waiting for. Nothing is saved as an answer.
        ctx.reply, ctx.reply_tail = M.text("case_status", lang), collector.resume_prompt(st, lang)
        ctx.case_link_reason = "request"
    elif ctx.decision.workflow_command != "start" and (fu_outcome := _follow_up_answer(ctx)) is not None:
        # The answer to the case follow-up while Panic Mode is unfinished: record it (support_case), thank the
        # user, then repeat the Panic Mode question we were waiting for. Nothing is saved as an incident answer.
        ctx.follow_up_outcome = fu_outcome
        ctx.reply = M.text(f"followup_{fu_outcome}", lang)
        ctx.reply_tail = collector.resume_prompt(st, lang) if st.workflow_active else ""
    elif ctx.decision.workflow_command == "start":
        signals = set(ctx.triage_eff.signals) & PANIC_SIGNALS
        ctx.reply = collector.start(st, ctx.inp.message, signals, lang, stateful=ctx.stateful)
    elif ctx.controller.route == C.WORKFLOW_EVIDENCE and ctx.controller.new_indicators:
        ctx.reply = collector.add_evidence(
            st, ctx.inp.message, ctx.controller.new_indicators, lang, verdict_line=verdict_header(ctx.investigation, lang)
        )
    elif is_continue(ctx.inp.message):
        ctx.reply = collector.resume_prompt(st, lang)
    else:
        ctx.reply = collector.advance(st, ctx.inp.message, lang)
    if ctx.case_link_reason is None and st.workflow_status == WorkflowStatus.AWAITING_REVIEW and st.complaint_draft is not draft_before:
        ctx.case_link_reason = "draft"  # the complaint draft was (re)built and displayed in this reply
    elif ctx.case_link_reason is None and st.workflow_status == WorkflowStatus.CONFIRMED and status_before != WorkflowStatus.CONFIRMED:
        ctx.case_link_reason = "confirmed"  # the user has just confirmed the complaint: give the case reference + link
    ctx.source = "template"
    st.current_action = ctx.decision.action
    out = _step(ctx, "incident_collector")
    out["response_source"] = ctx.source
    return out


def _handoff_reply(ctx: GraphContext) -> None:
    ctx.conv.handoff_requested = True
    ctx.reply = M.text("handoff", ctx.lang)
    if ctx.conv.workflow_active:
        ctx.reply += "\n\n" + M.text("handoff_resume", ctx.lang)
    ctx.source = "template"
    ctx.conv.current_action = ctx.decision.action


def _record_follow_up(ctx: GraphContext, session, case) -> None:
    """Store the user's answer to the follow-up on the case. A Panic Mode report or a request for a human while a
    follow-up is waiting also counts as 'still needs help'; so does a long message that clearly says so."""
    from app.services import case_notifications as CN

    fu = case.follow_up or {}
    outcome = ctx.follow_up_outcome
    if outcome is None and CN.awaiting_question(fu) is not None:
        if ctx.decision.action in (Action.PANIC_MODE, Action.HUMAN_HANDOFF):
            outcome = "help"
        elif CN.classify_reply(ctx.inp.message, CN.awaiting_question(fu)["yes_means"]) == "help":
            outcome = "help"
    if outcome:
        CN.record_reply(session, case, outcome, ctx.inp.message)


def _case_link(ctx: GraphContext, case_id: int) -> str:
    """'\n🔗 View your case: <DASHBOARD_PUBLIC_URL>/#/cases/<id>' or '' when DASHBOARD_PUBLIC_URL is empty.
    The dashboard has no login yet (see config.py), so this link opens the case for anyone who has it."""
    base = (ctx.settings.dashboard_public_url or "").strip().rstrip("/")
    if not base:
        return ""
    return "\n" + M.text("case_link", ctx.lang, url=f"{base}/#/cases/{case_id}")


def support_case(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Create / Update Support Case. Reached from Human handoff (writes the handoff reply first), from Panic Mode
    (a victim always gets a case: critical when money was lost) and from a normal reply when this conversation
    already has an open case (so the case keeps up with new messages and findings)."""
    ctx = runtime.context
    if ctx.decision.action == Action.HUMAN_HANDOFF:
        _handoff_reply(ctx)
    out_extra: dict = {"response_source": ctx.source}
    if ctx.handle is not None and ctx.settings.support_cases_enabled:
        try:
            from sqlalchemy import select

            from app.db.models import SupportCase, SupportTeam
            from app.services.case_routing_service import ensure_demo_seed
            from app.services.support_case_service import case_ref, sync_from_conversation

            session = ctx.handle.session
            with session.begin_nested():
                if ctx.settings.support_seed_demo_teams and not ctx.service._seeded:
                    ensure_demo_seed(session)
                    ctx.service._seeded = True
                before = session.execute(
                    select(SupportCase.id, SupportCase.priority).where(SupportCase.open_key == ctx.handle.row.id)
                ).first()
                case = sync_from_conversation(
                    session, conversation=ctx.handle.row, state=ctx.conv, action=ctx.decision.action,
                    triage=ctx.conv.last_triage if ctx.triage is not None else None,
                    investigation=ctx.conv.last_investigation if ctx.findings_updated else None,
                    message=ctx.inp.message,
                )
                if case is not None:
                    session.flush()
                    team = session.get(SupportTeam, case.team_id) if case.team_id else None
                    ref = case_ref(case.id)
                    ctx.support_case = {
                        "id": case.id, "case_ref": ref, "status": case.status, "priority": case.priority,
                        "team_code": team.code if team else None,
                    }
                    ctx.case_created = before is None
                    ctx.case_became_critical = case.priority == "critical" and (before is None or before.priority != "critical")
                    # The dashboard link only goes with the complaint draft, the CONFIRM reply or an explicit link request; case
                    # creation (Panic Mode start, handoff) shows the reference only.
                    _record_follow_up(ctx, session, case)
                    link = _case_link(ctx, case.id) if ctx.case_link_reason else ""
                    note = M.text("case_note", ctx.lang, ref=ref) + link
                    if ctx.decision.action == Action.HUMAN_HANDOFF:
                        rest = ctx.reply.split("\n\n", 1)[1] if "\n\n" in ctx.reply else ""
                        ctx.reply = M.text("handoff_case", ctx.lang, ref=ref) + (f"\n\n{rest}" if rest else "")
                    elif ctx.decision.action == Action.PANIC_MODE and ctx.decision.workflow_command == "start":
                        ctx.reply += "\n\n" + note
                    elif ctx.case_link_reason:
                        ctx.reply += "\n\n" + note
        except Exception as exc:  # noqa: BLE001 - the reply and chat state must survive a support-case failure
            logger.exception("support_case_sync_failed request_id=%s error=%s", ctx.inp.request_id, type(exc).__name__)
            ctx.notes.append("support case could not be updated")
        out_extra["support_case"] = ctx.support_case
    if ctx.reply_tail:  # the pending Panic Mode question goes after the case note, even if the case lookup failed
        ctx.reply += "\n\n" + ctx.reply_tail
        ctx.reply_tail = ""
    out = _step(ctx, "support_case")
    out.update(out_extra)
    return out


def save_state(state: GraphState, runtime: Runtime[GraphContext]) -> dict:
    """Save State: facts (+ what the bot asked), rolling summary, then the conversation row (redacted)."""
    ctx = runtime.context
    ctx.conv.facts = C.observe_reply(ctx.conv.facts, ctx.reply)
    if ctx.controller.route == C.LANGUAGE_SWITCH and ctx.asked_before:
        ctx.conv.facts["asked_about"] = ctx.asked_before  # the question is still open after a language change
    ctx.conv.summary = C.build_summary(ctx.conv, ctx.settings.conversation_summary_max_chars)
    if ctx.handle is not None:
        ctx.handle.save(
            ctx.conv, user_text=ctx.inp.message, reply=ctx.reply, action=ctx.decision.action,
            triage=ctx.conv.last_triage if ctx.triage is not None else None, investigation=ctx.investigation,
            external_message_id=ctx.inp.message_id, request_id=ctx.inp.request_id,
        )
    from app.utils.secret_redaction import redact_secrets

    out = _step(ctx, "save_state")
    out.update(
        reply=redact_secrets(ctx.reply)[:4000],
        workflow_status=ctx.conv.workflow_status.value,
        pending_question=ctx.conv.pending_question.value if ctx.conv.pending_question else None,
        summary=ctx.conv.summary,
        notes=list(ctx.notes),
    )
    return out


# ---------------------------------------------------------------- conditional edges


def route_after_manager(state: GraphState) -> str:
    """'Agents 1 & 2 already ran?'  No (new story / emergency / new message) -> Agent 1;  Yes -> reuse."""
    return "run_triage" if (state.get("controller") or {}).get("run_triage") else "reuse_findings"


def route_after_triage(state: GraphState) -> str:
    """Agent 1 -> Agent 2 (always, as long as investigation is switched on in settings)."""
    return "run_investigation" if state.get("investigate_next", True) else "save_findings"


def route_next_action(state: GraphState) -> str:
    """Next Action: new suspicious evidence | normal response | Panic Mode | human handoff."""
    return state.get("next_action") or "normal_response"


def route_after_respond(state: GraphState) -> str:
    """A normal reply updates the support case only when this conversation already has an open one."""
    return "support_case" if state.get("has_open_case") else "save_state"
