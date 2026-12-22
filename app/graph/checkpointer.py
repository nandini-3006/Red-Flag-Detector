"""IN SIMPLE WORDS:
Creates the place where LangGraph saves a "checkpoint" after each conversation turn: which nodes ran, what the
controller decided, the action, the (redacted) message and reply. One thread per conversation (thread_id = the
salted, hashed conversation key). The `conversations` table remains the source of truth for the conversation
itself; the checkpoint is the durable record of the graph run and survives API / container restarts.
FLOW: LANGGRAPH_CHECKPOINT (auto) -> PostgreSQL DATABASE_URL ? PostgresSaver (own tables, pooled connections)
      : SQLite DATABASE_URL ? SqliteSaver in a SEPARATE file (<db>.langgraph.sqlite) : in-memory | off
WHAT'S INSIDE (technical, in easy words):
- get_checkpointer() -> BaseCheckpointSaver | None: built once; tables created with .setup() (idempotent).
  PostgreSQL: psycopg ConnectionPool(autocommit, prepare_threshold=0, dict rows), same database as the app but
  its own tables (checkpoints, checkpoint_writes, checkpoint_blobs, checkpoint_migrations).
  SQLite: a separate file, because the conversation row lock already holds the main SQLite file during a turn.
  Any failure -> None (the graph still runs, without checkpoints; logged).
- checkpoint_mode(settings) -> 'postgres' | 'sqlite' | 'memory' | 'off'.
- delete_thread(thread_id): remove one conversation's checkpoints (used by the cleanup task).
- Command line:  python -m app.graph.checkpointer setup | status
  (`setup` runs in the docker `init` service so the tables exist before the API starts.)
Used by app/graph/builder.py and app/tasks/jobs.py."""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from pathlib import Path

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_saver = None
_built = False


def _db_url(settings: Settings) -> str:
    return settings.database_url.get_secret_value().strip() if settings.database_url else ""


def checkpoint_mode(settings: Settings) -> str:
    mode = settings.langgraph_checkpoint
    if mode != "auto":
        return mode
    explicit = settings.langgraph_checkpoint_url.get_secret_value().strip() if settings.langgraph_checkpoint_url else ""
    url = explicit or _db_url(settings)
    if url.startswith("postgresql"):
        return "postgres"
    if url.startswith("sqlite") or (explicit and not url.startswith("postgres")):
        return "sqlite"
    return "memory"


def _pg_conninfo(settings: Settings) -> str:
    explicit = settings.langgraph_checkpoint_url.get_secret_value().strip() if settings.langgraph_checkpoint_url else ""
    url = explicit or _db_url(settings)
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _sqlite_path(settings: Settings) -> str:
    explicit = settings.langgraph_checkpoint_url.get_secret_value().strip() if settings.langgraph_checkpoint_url else ""
    if explicit:
        return explicit.removeprefix("sqlite:///")
    url = _db_url(settings)
    base = url.removeprefix("sqlite:///") if url.startswith("sqlite:///") else "./data/app.db"
    return str(Path(base).with_suffix("")) + ".langgraph.sqlite"


def _build(settings: Settings):
    mode = checkpoint_mode(settings)
    if mode == "off":
        return None
    if mode == "memory":
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()
    if mode == "postgres":
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        pool = ConnectionPool(
            _pg_conninfo(settings), min_size=1, max_size=5, open=True, timeout=10,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        saver = PostgresSaver(pool)
        saver.setup()
        return saver
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = _sqlite_path(settings)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def get_checkpointer(settings: Settings | None = None):
    """The shared checkpointer, or None if disabled / unavailable (never raises)."""
    global _saver, _built
    if _built:
        return _saver
    with _lock:
        if not _built:
            settings = settings or get_settings()
            try:
                _saver = _build(settings)
                logger.info("langgraph_checkpointer mode=%s ready=%s", checkpoint_mode(settings), _saver is not None)
            except Exception as exc:  # noqa: BLE001 - the chat must keep working without checkpoints
                logger.warning("langgraph_checkpointer_unavailable mode=%s error=%s", checkpoint_mode(settings), type(exc).__name__)
                _saver = None
            _built = True
    return _saver


def reset_checkpointer() -> None:
    """Forget the shared checkpointer (tests / settings changes)."""
    global _saver, _built
    with _lock:
        conn = getattr(_saver, "conn", None)
        if isinstance(conn, sqlite3.Connection):
            conn.close()
        _saver, _built = None, False


def delete_thread(thread_id: str) -> bool:
    saver = get_checkpointer()
    if saver is None:
        return False
    try:
        saver.delete_thread(thread_id)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("langgraph_delete_thread_failed error=%s", type(exc).__name__)
        return False


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    args = argv if argv is not None else sys.argv[1:]
    cmd = args[0] if args else "status"
    settings = get_settings()
    if cmd not in ("setup", "status"):
        print("usage: python -m app.graph.checkpointer setup | status")
        return 2
    saver = get_checkpointer(settings)
    mode = checkpoint_mode(settings)
    print(f"langgraph checkpoint mode={mode} ready={saver is not None}")
    return 0 if (saver is not None or mode == "off") else 1


if __name__ == "__main__":
    raise SystemExit(main())
