"""IN SIMPLE WORDS:
The background jobs the Celery worker runs. None of them is needed to answer a user: they collect new scam
reports, record support-case notifications and clean up old graph checkpoints.
FLOW: Redis queue -> worker -> job -> database (PostgreSQL)
WHAT'S INSIDE (technical, in easy words):
- collect_intelligence(): one IntelligenceScheduler.run_cycle() (sources -> history -> reprocess -> campaigns
  -> trend report). A Redis lock (SET NX, 3 h) makes sure two cycles never overlap, even with several workers.
- refresh_trends(): recompute campaigns + store a trend report (on demand).
- notify_support_case(case_id, reason): writes a 'notification_queued' audit event on the case and logs it.
  This is the hook for a real channel (e-mail / Slack / SMS to the support team), which is NOT connected yet.
- prune_checkpoints(): deletes LangGraph checkpoints of conversations not updated for
  LANGGRAPH_CHECKPOINT_RETENTION_DAYS (the conversation rows themselves are kept).
Used by the docker `worker` (celery worker) and `scheduler` (celery beat) services."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.tasks.celery_app import celery_app

logger = logging.getLogger("app.tasks.jobs")

_COLLECTION_LOCK = "lock:intel-collection"


def _redis():
    from app.config import get_settings

    settings = get_settings()
    url = settings.redis_url.get_secret_value().strip() if settings.redis_url else ""
    if not url:
        return None
    import redis

    return redis.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)


@celery_app.task(name="app.tasks.jobs.collect_intelligence")
def collect_intelligence() -> dict:
    from app.intelligence.runtime import get_runtime
    from app.intelligence.worker import IntelligenceScheduler

    r = _redis()
    token = datetime.now(timezone.utc).isoformat()
    if r is not None and not r.set(_COLLECTION_LOCK, token, nx=True, ex=3 * 3600):
        logger.info("collect_intelligence_skipped reason=another_cycle_running")
        return {"status": "skipped"}
    try:
        stats = IntelligenceScheduler(get_runtime()).run_cycle()
        logger.info("collect_intelligence_done")
        return {"status": "ok", "sources": len(stats.get("sources", [])) if isinstance(stats, dict) else None}
    finally:
        if r is not None and r.get(_COLLECTION_LOCK) == token.encode():
            r.delete(_COLLECTION_LOCK)


@celery_app.task(name="app.tasks.jobs.refresh_trends")
def refresh_trends() -> dict:
    from app.intelligence.runtime import get_runtime
    from app.intelligence.worker import IntelligenceScheduler

    return IntelligenceScheduler(get_runtime()).update_campaigns()


@celery_app.task(name="app.tasks.jobs.notify_support_case", bind=True, max_retries=3, default_retry_delay=30)
def notify_support_case(self, case_id: int, reason: str) -> dict:
    from app.db.models import CaseEvent, SupportCase, SupportTeam
    from app.intelligence.runtime import get_runtime

    runtime = get_runtime()
    if runtime.db is None:
        return {"status": "no_database"}
    try:
        with runtime.db.session() as session:
            case = session.get(SupportCase, case_id)
            if case is None:
                return {"status": "not_found"}
            team = session.get(SupportTeam, case.team_id) if case.team_id else None
            session.add(CaseEvent(
                case_id=case.id, actor="system", event_type="notification_queued",
                details={"reason": reason, "priority": case.priority, "team": team.code if team else None,
                         "channel": "log-only (no outbound channel configured)"},
            ))
            logger.info("support_case_notification case_id=%s reason=%s priority=%s team=%s",
                        case.id, reason, case.priority, team.code if team else None)
            return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001
        raise self.retry(exc=exc)


@celery_app.task(name="app.tasks.jobs.prune_checkpoints")
def prune_checkpoints() -> dict:
    from sqlalchemy import select

    from app.config import get_settings
    from app.db.models import Conversation
    from app.graph.checkpointer import delete_thread, get_checkpointer
    from app.intelligence.runtime import get_runtime

    settings = get_settings()
    runtime = get_runtime()
    if runtime.db is None or get_checkpointer(settings) is None:
        return {"status": "skipped"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.langgraph_checkpoint_retention_days)
    with runtime.db.session() as session:
        keys = session.execute(select(Conversation.conversation_key).where(Conversation.updated_at < cutoff)).scalars().all()
    deleted = sum(1 for k in keys if delete_thread(k))
    logger.info("prune_checkpoints deleted_threads=%d", deleted)
    return {"status": "ok", "deleted_threads": deleted}
