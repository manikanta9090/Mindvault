"""ORM model for a chunk of a saved knowledge item.

This module defines persistence only. The chunk text and metadata live in SQL.
The embedding vector is stored in PostgreSQL via pgvector (or as JSON in the
SQLite test/dev fallback) so semantic search does not require local ChromaDB.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.knowledge_item import KnowledgeItem
from app.services.embeddings import EMBEDDING_DIMENSION

CONTENT_HASH_MAX_LENGTH = 64
EMBEDDING_MODEL_MAX_LENGTH = 128
CHROMA_ID_MAX_LENGTH = 512
STATUS_MAX_LENGTH = 16


def _embedding_column_type() -> object:
    """Use pgvector on PostgreSQL and JSON on SQLite/test backends."""

    try:
        from pgvector.sqlalchemy import Vector

        return Vector(EMBEDDING_DIMENSION).with_variant(JSON(), "sqlite")
    except Exception:
        # Keeps imports/tests working even if pgvector isn't installed yet.
        return JSON()


class ChunkStatus(StrEnum):
    """Processing lifecycle of a knowledge chunk."""

    PENDING = "PENDING"
    INDEXED = "INDEXED"
    FAILED = "FAILED"


def _utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""

    return datetime.now(timezone.utc)


class KnowledgeChunk(Base):
    """A single chunk belonging to a knowledge item."""

    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    knowledge_item_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_items.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Kept consistent with the owning item so vector filters and SQL checks can
    # both enforce isolation. Nullable for pre-authentication databases.
    user_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(CONTENT_HASH_MAX_LENGTH), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_model: Mapped[str | None] = mapped_column(
        String(EMBEDDING_MODEL_MAX_LENGTH),
        nullable=True,
    )
    dimension: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Legacy stable ID retained for idempotency/debugging; semantic search uses
    # the embedding column.
    chroma_id: Mapped[str | None] = mapped_column(String(CHROMA_ID_MAX_LENGTH), nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(_embedding_column_type(), nullable=True)
    status: Mapped[ChunkStatus] = mapped_column(
        Enum(
            ChunkStatus,
            native_enum=False,
            create_constraint=True,
            length=STATUS_MAX_LENGTH,
        ),
        nullable=False,
        default=ChunkStatus.PENDING,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    knowledge_item: Mapped[KnowledgeItem] = relationship()

    __table_args__ = (
        Index("ix_knowledge_chunks_knowledge_item_id", "knowledge_item_id"),
        Index("ix_knowledge_chunks_user_id", "user_id"),
        Index("ix_knowledge_chunks_status", "status"),
        UniqueConstraint(
            "knowledge_item_id",
            "chunk_index",
            "content_hash",
            name="uq_knowledge_chunks_item_index_hash",
        ),
    )
