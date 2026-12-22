"""IN SIMPLE WORDS:
The Celery application: connects to the Redis queue and defines WHEN the periodic jobs run.
FLOW: CELERY_BROKER_URL (or REDIS_URL) -> Celery app -> worker runs tasks from app/tasks/jobs.py
      beat schedule -> every INTEL_COLLECTION_INTERVAL_MINUTES: collect_intelligence; daily: prune_checkpoints
WHAT'S INSIDE (technical, in easy words):
- celery_app = Celery("red_flag_detector"): JSON-only messages, no result backend (results are not needed),
  acks_late + prefetch 1 (a crashed worker's task is redelivered), short broker timeouts for the API side.
- beat_schedule: collect-intelligence (replaces the old `worker run` loop in Docker; that command still works),
  prune-checkpoints (deletes LangGraph checkpoints of conversations idle > LANGGRAPH_CHECKPOINT_RETENTION_DAYS).
Run:   celery -A app.tasks.celery_app worker --loglevel=INFO          (Windows: add --pool=solo)
       celery -A app.tasks.celery_app beat --loglevel=INFO --schedule /tmp/celerybeat-schedule
Used by app/tasks/__init__.py (enqueue) and the docker `worker` / `scheduler` services."""

from __future__ import annotations

from celery import Celery

from app.config import get_settings

_settings = get_settings()
_broker = ""
if _settings.celery_broker_url:
    _broker = _settings.celery_broker_url.get_secret_value().strip()
elif _settings.redis_url:
    _broker = _settings.redis_url.get_secret_value().strip()

celery_app = Celery("red_flag_detector", broker=_broker or "memory://", include=["app.tasks.jobs"])
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_ignore_result=True,
    result_backend=None,
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_connection_timeout=2,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 5, "visibility_timeout": 4 * 3600},
    task_time_limit=3 * 3600,
    beat_schedule={
        "collect-intelligence": {
            "task": "app.tasks.jobs.collect_intelligence",
            "schedule": float(_settings.intel_collection_interval_minutes * 60),
        },
        "prune-checkpoints": {
            "task": "app.tasks.jobs.prune_checkpoints",
            "schedule": 24 * 3600.0,
        },
    },
)
