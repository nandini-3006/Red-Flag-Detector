"""IN SIMPLE WORDS:
Creates the shared parts once (database connection, Gemini, embedding model, search, campaign tracker)
so the API and the background worker reuse them instead of creating new ones each time.
FLOW: settings -> build database + Gemini + embeddings + search + tracker -> shared runtime
WHAT'S INSIDE (technical, in easy words):
- class IntelligenceRuntime: one bundle of shared objects: settings, gemini, embedder, db, searcher, tracker.
- build_runtime(settings, gemini) -> IntelligenceRuntime: creates them (works even if the DB is down: db_error set).
- get_runtime() -> IntelligenceRuntime: cached shared instance used by the API and worker.

Process-wide wiring of the intelligence components, shared by the API (Agent 2, observations) and the
background collector. One Gemini service, one embedding model, one database engine per process."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from app.config import Settings, get_settings
from app.db.session import Database, DatabaseUnavailableError, get_database
from app.intelligence.campaign_tracker import CampaignTracker
from app.intelligence.embeddings import EmbeddingService, get_embedding_service
from app.intelligence.search import HybridSearcher
from app.services.gemini_service import GeminiService

logger = logging.getLogger(__name__)


@dataclass
class IntelligenceRuntime:
    settings: Settings
    gemini: GeminiService
    embedder: EmbeddingService
    db: Database | None
    db_error: str | None
    searcher: HybridSearcher | None
    tracker: CampaignTracker | None


_lock = threading.Lock()
_runtime: IntelligenceRuntime | None = None


def build_runtime(settings: Settings, gemini: GeminiService | None = None) -> IntelligenceRuntime:
    db: Database | None = None
    db_error: str | None = None
    try:
        db = get_database(settings)
    except DatabaseUnavailableError as exc:
        db_error = str(exc)
    except Exception as exc:  # noqa: BLE001 - e.g. a malformed URL or missing driver
        db_error = f"database configuration error: {type(exc).__name__}"
        logger.warning("database_init_failed error=%s", type(exc).__name__)
    return IntelligenceRuntime(
        settings=settings,
        gemini=gemini or GeminiService(settings),
        embedder=get_embedding_service(settings),
        db=db,
        db_error=db_error,
        searcher=HybridSearcher(db, settings) if db else None,
        tracker=CampaignTracker(db, settings) if db else None,
    )


def get_runtime() -> IntelligenceRuntime:
    global _runtime
    with _lock:
        if _runtime is None:
            _runtime = build_runtime(get_settings())
        return _runtime
