"""IN SIMPLE WORDS:
This is where the server starts. It creates the FastAPI app, adds the URL routes (Agents 1-3, intelligence,
human support), adds a /health check, brings the database schema up to date, and, if switched on, starts the
background news collector inside the server.
FLOW: start server -> load settings -> (DB_AUTO_MIGRATE) create missing tables/columns -> register routes
      -> (optional) start collector thread -> wait for requests
WHAT'S INSIDE (technical, in easy words):
- app = FastAPI(...): the web server. Routers: routes/message.py, routes/investigation.py, routes/support.py,
  routes/automation.py, routes/voice.py (VOICE_ENABLED).
- lifespan(): runs at start-up. With DB_AUTO_MIGRATE=true (default) and a DATABASE_URL it runs
  Database.init_schema() (create missing tables + add missing nullable columns; idempotent, never drops anything;
  a failure is logged and does not stop the API). If INTEL_SCHEDULER_ENABLED=true it starts the intel collector.
- validation_exception_handler(): when the request body is wrong (e.g. no 'message'), returns a clean 422 error.
- ENDPOINT GET /health -> {"status": "ok"}: just says the server is alive (Docker health check).
- ENDPOINT GET /health/details -> database / redis / LangGraph checkpoint / Celery broker status (LangGraph milestone).
- Start-up also refuses to run with APP_ENV=production and no CONVERSATION_HASH_SALT, and prepares the
  LangGraph checkpoint tables.

FastAPI application entry point."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routes.automation import router as automation_router
from app.routes.automation import test_router as notifications_test_router
from app.routes.investigation import router as investigation_router
from app.routes.message import router as message_router
from app.routes.support import router as support_router
from app.routes.voice import router as voice_router

# Application logs (metadata only; see app/agents/triage_agent.py). Uvicorn configures its own loggers.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Optionally run the Scam Intelligence collector inside the API process (INTEL_SCHEDULER_ENABLED=true).
    The recommended setup is a separate process: python -m app.intelligence.worker run"""
    settings = get_settings()
    if settings.is_production and not (
        (settings.conversation_hash_salt and settings.conversation_hash_salt.get_secret_value().strip())
        or (settings.observation_hash_salt and settings.observation_hash_salt.get_secret_value().strip())
    ):
        # Never fall back to the built-in salt in production: user ids would be hashed with a public value.
        raise RuntimeError("APP_ENV=production requires CONVERSATION_HASH_SALT (python -c \"import secrets; print(secrets.token_hex(32))\")")
    if settings.is_production and settings.dashboard_public_url.strip():
        logging.getLogger(__name__).warning(
            "dashboard_link_without_login: DASHBOARD_PUBLIC_URL is set, so users receive case links, but the "
            "dashboard has no login; anyone with the address can read every case"
        )
    if settings.db_auto_migrate and settings.database_configured:
        try:
            from app.db.session import get_database

            get_database(settings).init_schema()
        except Exception as exc:  # noqa: BLE001 - the chat endpoint must still start
            logging.getLogger(__name__).warning("startup_schema_check_failed error=%s", type(exc).__name__)
    if settings.agent3_enabled and settings.database_configured:
        try:  # create the LangGraph checkpoint tables now instead of on the first message
            from app.graph.checkpointer import get_checkpointer

            get_checkpointer(settings)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("startup_checkpointer_failed error=%s", type(exc).__name__)
    handle = None
    if settings.intel_scheduler_enabled:
        from app.intelligence.runtime import get_runtime
        from app.intelligence.worker import start_background_scheduler

        handle = start_background_scheduler(get_runtime())
    yield
    if handle is not None:
        handle[1].set()


app = FastAPI(title="Red Flag Detector", version="0.1.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Return a clear 422 response when the request body is invalid."""
    return JSONResponse(
        status_code=422,
        content={
            "error": "Invalid request body. Expected JSON like {\"message\": \"text\"}.",
            "details": jsonable_encoder(exc.errors()),
        },
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/health/details")
def health_details() -> dict:
    """Which back-end parts are reachable (no secrets, no counts of user data)."""
    settings = get_settings()
    out: dict = {"status": "ok", "app_env": settings.app_env}
    try:
        from sqlalchemy import text

        from app.db.session import get_database

        if settings.database_configured:
            with get_database(settings).session() as session:
                session.execute(text("SELECT 1"))
            out["database"] = "ok"
        else:
            out["database"] = "not_configured"
    except Exception as exc:  # noqa: BLE001
        out["database"], out["status"] = f"error:{type(exc).__name__}", "degraded"
    from app.services.conversation_cache import get_cache

    cache = get_cache()
    out["redis"] = ("ok" if cache.ping() else "unreachable") if cache.enabled else "not_configured"
    if out["redis"] == "unreachable":
        out["status"] = "degraded"
    from app.graph.checkpointer import checkpoint_mode, get_checkpointer

    out["langgraph_checkpoint"] = {"mode": checkpoint_mode(settings), "ready": get_checkpointer(settings) is not None}
    out["celery_broker"] = "configured" if (settings.celery_broker_url or settings.redis_url) else "not_configured"
    return out


app.include_router(message_router)
app.include_router(investigation_router)
app.include_router(support_router)
app.include_router(automation_router)
app.include_router(notifications_test_router)
app.include_router(voice_router)
