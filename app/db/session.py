"""IN SIMPLE WORDS:
Connects to the database (PostgreSQL, or SQLite for a local test), creates the tables and search
indexes, and safely adds any new columns to an existing database without deleting anything.
FLOW: DATABASE_URL -> connect -> create tables + indexes -> add missing columns -> sessions for other files
WHAT'S INSIDE (technical, in easy words):
- class Database(settings): opens the database (PostgreSQL or SQLite).
  .session() -> a transaction (commit on success, rollback on error); .ping() -> bool;
  .init_schema(): creates missing tables, then .migrate() -> list[str]: adds missing columns (safe, additive only).
- get_database(settings) -> Database: one shared instance.
- DatabaseUnavailableError: raised when the database cannot be reached.

Database engine, sessions and schema setup.

PostgreSQL + pgvector is the target. SQLite also works for a local trial: embeddings are then stored as
JSON and similarity is computed in Python (see app/intelligence/search.py). The URL is a secret
(it may contain a password) and is never logged.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class DatabaseUnavailableError(Exception):
    """Raised when the database is not configured or cannot be reached."""


class Database:
    def __init__(self, settings: Settings) -> None:
        if not settings.database_configured:
            raise DatabaseUnavailableError("DATABASE_URL is not set")
        url = make_url(settings.database_url.get_secret_value())  # type: ignore[union-attr]
        self.dialect = url.get_backend_name()
        connect_args: dict = {}
        if self.dialect == "sqlite":
            connect_args["check_same_thread"] = False
            if url.database and url.database != ":memory:":
                Path(url.database).parent.mkdir(parents=True, exist_ok=True)
        elif self.dialect == "postgresql":
            connect_args["connect_timeout"] = 5
        self.engine: Engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args, future=True)
        if self.dialect == "sqlite":
            event.listen(self.engine, "connect", _sqlite_pragmas)
        self.vector_enabled = self.dialect == "postgresql" and settings.pgvector_enabled
        self._sessions = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    @property
    def is_postgres(self) -> bool:
        return self.dialect == "postgresql"

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._sessions()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def ping(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("database_ping_failed error=%s", type(exc).__name__)
            return False

    def init_schema(self) -> None:
        """Create the pgvector extension (if enabled), tables and search indexes. Idempotent."""
        from app.db.models import Base

        if self.vector_enabled:
            with self.engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(self.engine)
        added = self.migrate()
        if added:
            logger.info("schema_migrated added_columns=%s", added)
        if self.is_postgres:
            statements = [
                "CREATE INDEX IF NOT EXISTS ix_intel_records_fts ON intel_records USING gin (to_tsvector('simple', coalesce(search_text, '')))",
                "CREATE INDEX IF NOT EXISTS ix_user_observations_fts ON user_observations USING gin (to_tsvector('simple', coalesce(search_text, '')))",
            ]
            if self.vector_enabled:
                statements += [
                    "CREATE INDEX IF NOT EXISTS ix_intel_records_embedding ON intel_records USING hnsw (embedding vector_cosine_ops)",
                    "CREATE INDEX IF NOT EXISTS ix_user_observations_embedding ON user_observations USING hnsw (embedding vector_cosine_ops)",
                ]
            for stmt in statements:
                try:
                    with self.engine.begin() as conn:
                        conn.execute(text(stmt))
                except Exception as exc:  # noqa: BLE001 - an older pgvector without HNSW still works, just slower
                    logger.warning("index_create_failed error=%s", type(exc).__name__)

    def migrate(self) -> list[str]:
        """Additive, idempotent migration: create every model column missing from an existing table.

        Only nullable columns are added (no defaults rewritten, nothing dropped or altered), so running it
        on a live database is safe and running it twice is a no-op. Returns "table.column" names added."""
        from sqlalchemy import inspect

        from app.db.models import Base

        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        added: list[str] = []
        for table in Base.metadata.sorted_tables:
            if table.name not in tables:
                continue  # created by create_all
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                if not column.nullable or column.primary_key:
                    logger.warning("schema_migration_skipped column=%s.%s reason=not_nullable", table.name, column.name)
                    continue
                ddl_type = column.type.compile(dialect=self.engine.dialect)
                with self.engine.begin() as conn:
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl_type}'))
                added.append(f"{table.name}.{column.name}")
        return added


def _sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.close()


_lock = threading.Lock()
_database: Database | None = None


def get_database(settings: Settings | None = None) -> Database:
    """Process-wide Database. Raises DatabaseUnavailableError if DATABASE_URL is not set."""
    global _database
    with _lock:
        if _database is None:
            _database = Database(settings or get_settings())
        return _database
