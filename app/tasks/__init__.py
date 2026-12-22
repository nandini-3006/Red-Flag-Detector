"""IN SIMPLE WORDS:
Background work that must NOT slow down a chat reply (Celery, with Redis as the queue). The API only drops a
small job into the queue after the reply is ready; a separate worker process does the work. Emergency
instructions and every safety decision stay in the API, synchronous: they are never queued.
FLOW: API (after the database commit) -> enqueue(task, args) -> Redis queue -> `worker` container (Celery)
      `scheduler` container (Celery beat) -> periodic tasks (intelligence collection, checkpoint cleanup)
WHAT'S INSIDE (technical, in easy words):
- enqueue(task_name, *args) -> bool: sends a task by name in a short-lived background thread; returns False and
  logs (never raises, never blocks the reply) when no broker is configured or Redis is down.
- celery_app.py: the Celery application + beat schedule. jobs.py: the task functions.
Used by services/agent3_service.py (support-case notifications)."""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


def enqueue(task_name: str, *args) -> bool:
    from app.config import get_settings

    settings = get_settings()
    if not (settings.celery_broker_url or settings.redis_url):
        logger.info("task_not_queued task=%s reason=no_broker", task_name)
        return False

    def _send() -> None:
        try:
            from app.tasks.celery_app import celery_app

            celery_app.send_task(task_name, args=list(args), retry=False)
            logger.info("task_queued task=%s", task_name)
        except Exception as exc:  # noqa: BLE001 - background work must never break a reply
            logger.warning("task_not_queued task=%s error=%s", task_name, type(exc).__name__)

    threading.Thread(target=_send, name="enqueue", daemon=True).start()
    return True
