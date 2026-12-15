from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings


@dataclass(frozen=True)
class Database:
    """Engine and session factory belonging to one database configuration."""

    engine: Engine
    session_factory: sessionmaker[Session]

    def dispose(self) -> None:
        """Release the engine's connection pool."""

        self.engine.dispose()


def create_database(database_url: str) -> Database:
    """Build an engine and session factory for ``database_url``."""

    options: dict[str, Any] = {"pool_pre_ping": True}
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        # SQLite checks the connection's creating thread by default; FastAPI
        # routes run across threads, so allow sharing within the pool.
        options["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            options["poolclass"] = StaticPool

    engine = create_engine(database_url, **options)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection: Any, _: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
            finally:
                cursor.close()

    return Database(
        engine=engine,
        session_factory=sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
    )


class Base(DeclarativeBase):
    """Declarative base that future ORM models will inherit from."""


# One engine/factory for the configured application database.
database = create_database(get_settings().database_url)
engine = database.engine
SessionLocal = database.session_factory


def _ensure_sqlite_parent(target_engine: Engine) -> None:
    """Create the parent directory so SQLite can create its database file."""

    if target_engine.url.get_backend_name() != "sqlite":
        return

    database_path = target_engine.url.database
    if not database_path or database_path == ":memory:" or database_path.startswith("file:"):
        return

    Path(database_path).parent.mkdir(parents=True, exist_ok=True)


# ``create_all`` creates missing tables but never alters existing ones. These
# additive SQLite migrations keep pre-authentication databases usable without
# introducing a migration framework. Identifiers are fixed constants, not input.
_SQLITE_ADDITIVE_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("knowledge_items", "ix_knowledge_items_user_id"),
    ("knowledge_chunks", "ix_knowledge_chunks_user_id"),
)


def _apply_sqlite_migrations(connection: Connection) -> None:
    """Add nullable ownership columns to tables created before authentication."""

    if connection.dialect.name != "sqlite":
        return

    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    for table, index in _SQLITE_ADDITIVE_MIGRATIONS:
        if table not in tables:
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "user_id" not in columns:
            connection.execute(
                text(f"ALTER TABLE {table} ADD COLUMN user_id CHAR(32)")
            )
        connection.execute(
            text(f"CREATE INDEX IF NOT EXISTS {index} ON {table} (user_id)")
        )


def _apply_postgres_migrations(connection: Connection) -> None:
    """Make existing PostgreSQL tables compatible without destroying data.

    The project may be pointed at a Supabase/PostgreSQL database that was
    created manually. We only add missing additive structures.
    """

    if connection.dialect.name != "postgresql":
        return

    inspector = inspect(connection)
    tables = set(inspector.get_table_names())

    # Required for vector(384) columns on Supabase/PostgreSQL.
    connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    if "knowledge_chunks" not in tables:
        return

    columns = {column["name"] for column in inspector.get_columns("knowledge_chunks")}
    if "embedding" not in columns:
        connection.execute(
            text("ALTER TABLE knowledge_chunks ADD COLUMN embedding vector(384)")
        )

    # Helpful for per-user candidate filtering; not destructive.
    connection.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_user_status "
            "ON knowledge_chunks (user_id, status)"
        )
    )


def init_db(target: Database | None = None) -> None:
    """Explicitly create/prepare the configured database.

    Called from the application lifespan, not at import time. New tables are
    created automatically; additive migrations are applied where safe.
    """

    active = target if target is not None else database
    _ensure_sqlite_parent(active.engine)

    # Importing the package registers future model modules with Base.metadata.
    import app.models  # noqa: F401

    with active.engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Ensure extension exists before metadata create for vector columns.
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(bind=connection)
        _apply_sqlite_migrations(connection)
        _apply_postgres_migrations(connection)


def get_db(request: Request) -> Generator[Session, None, None]:
    """FastAPI dependency yielding a session that is closed after the request."""

    session = request.app.state.database.session_factory()
    try:
        yield session
    finally:
        session.close()
