"""Vector storage and semantic search.

This module used to back semantic search with a local ChromaDB directory.
It now stores embeddings in the SQL database (pgvector on PostgreSQL, JSON on
SQLite for tests/dev) so deployments like Render Free don't need local disk.

The public surface kept by the rest of the app is intentionally small:
``VectorStore`` plus ``connect_vector_store``/``close_vector_store``/
``get_vector_store``/``stable_chroma_id``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from fastapi import FastAPI, Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.logging import logger
from app.models import ChunkStatus, KnowledgeChunk
from app.services.embeddings import EMBEDDING_DIMENSION, EMBEDDING_MODEL_NAME

# Kept for compatibility with older config/tests.
CHROMA_DISTANCE = "cosine"


class VectorStoreError(AppError):
    """A vector-store operation could not be completed."""

    status_code = 500
    code = "vector_store_failed"
    default_message = "The vector store could not complete the operation."


class VectorStoreUnavailableError(VectorStoreError):
    """No initialized vector store is available for this application."""

    status_code = 503
    code = "vector_store_unavailable"
    default_message = "The vector store is not available."


@dataclass(frozen=True)
class VectorHit:
    """One normalized semantic-search hit."""

    id: str
    text: str
    distance: float
    metadata: dict[str, Any]


def stable_chroma_id(item_id: int, chunk_index: int, content_hash: str) -> str:
    """Return a deterministic vector ID for one immutable chunk revision."""

    return f"knowledge_chunk_{item_id}_{chunk_index}_{content_hash}"


def _cosine_distance(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine distance in [0, 2], used for the SQLite test fallback."""

    if len(left) != len(right) or not left:
        return 2.0
    dot = sum(float(a) * float(b) for a, b in zip(left, right))
    left_norm = math.sqrt(sum(float(a) * float(a) for a in left))
    right_norm = math.sqrt(sum(float(b) * float(b) for b in right))
    if left_norm == 0 or right_norm == 0:
        return 2.0
    similarity = max(-1.0, min(1.0, dot / (left_norm * right_norm)))
    return 1.0 - similarity


def _metadata_for_chunk(chunk: KnowledgeChunk) -> dict[str, Any]:
    return {
        "user_id": str(chunk.user_id) if chunk.user_id else "",
        "knowledge_item_id": int(chunk.knowledge_item_id),
        "knowledge_chunk_id": int(chunk.id),
        "chunk_index": int(chunk.chunk_index),
        "content_hash": chunk.content_hash,
        "embedding_model": chunk.embedding_model or EMBEDDING_MODEL_NAME,
        "dimension": int(chunk.dimension or EMBEDDING_DIMENSION),
    }


class VectorStore:
    """SQL-backed vector store.

    ``session`` is required for data operations because vectors live in the same
    database as chunk rows. The object itself is lightweight and safe to keep on
    app.state.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self) -> None:
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def _require_session(self, session: Session | None) -> Session:
        if not self._connected:
            raise VectorStoreUnavailableError()
        if session is None:
            raise VectorStoreError("A database session is required for vector operations.")
        return session

    def count(self, session: Session | None = None) -> int:
        db = self._require_session(session)
        try:
            value = db.scalar(
                select(func.count())
                .select_from(KnowledgeChunk)
                .where(
                    KnowledgeChunk.status == ChunkStatus.INDEXED,
                    KnowledgeChunk.embedding.is_not(None),
                )
            )
            return int(value or 0)
        except Exception as exc:
            raise VectorStoreError("The vector store could not be counted.") from exc

    def upsert(
        self,
        *,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        documents: Sequence[str],
        metadatas: Sequence[Mapping[str, Any]],
        session: Session | None = None,
    ) -> None:
        """Persist embeddings onto existing chunk rows.

        The rows themselves are created by the indexing service. This method
        updates their embedding payload and stable vector id.
        """

        db = self._require_session(session)
        if not ids:
            return
        if not (len(ids) == len(embeddings) == len(documents) == len(metadatas)):
            raise VectorStoreError("Vector store received mismatched vector batches.")

        try:
            for vector_id, embedding, _document, metadata in zip(
                ids, embeddings, documents, metadatas
            ):
                chunk_id = metadata.get("knowledge_chunk_id")
                chunk: KnowledgeChunk | None = None
                if chunk_id is not None:
                    chunk = db.get(KnowledgeChunk, int(chunk_id))
                if chunk is None:
                    chunk = db.scalars(
                        select(KnowledgeChunk).where(KnowledgeChunk.chroma_id == str(vector_id))
                    ).first()
                if chunk is None:
                    raise VectorStoreError(
                        "Vector store could not find the chunk row for an embedding.",
                        details={"vector_id": str(vector_id), "chunk_id": chunk_id},
                    )

                vector = [float(value) for value in embedding]
                if len(vector) != EMBEDDING_DIMENSION:
                    raise VectorStoreError("Vector store received an invalid embedding dimension.")
                chunk.embedding = vector
                chunk.chroma_id = str(vector_id)
                # dimension/model are already set by indexing; keep them consistent.
                if chunk.dimension is None:
                    chunk.dimension = EMBEDDING_DIMENSION
                if not chunk.embedding_model:
                    chunk.embedding_model = EMBEDDING_MODEL_NAME
            db.flush()
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("The embedding vectors could not be stored.") from exc

    def query(
        self,
        embedding: Sequence[float],
        *,
        n_results: int,
        where: Mapping[str, Any] | None = None,
        session: Session | None = None,
    ) -> list[VectorHit]:
        """Return nearest indexed chunks.

        On PostgreSQL this uses pgvector cosine distance. On SQLite it falls
        back to in-Python cosine distance over filtered candidates.
        """

        if n_results <= 0:
            return []
        db = self._require_session(session)
        query_vector = [float(value) for value in embedding]

        try:
            dialect = db.get_bind().dialect.name
            filters = [
                KnowledgeChunk.status == ChunkStatus.INDEXED,
                KnowledgeChunk.embedding.is_not(None),
                KnowledgeChunk.chroma_id.is_not(None),
            ]
            if where and where.get("user_id") is not None:
                # user_id is stored as UUID in SQLAlchemy; compare as string/UUID.
                filters.append(KnowledgeChunk.user_id == where.get("user_id"))

            if dialect == "postgresql":
                distance_expr = KnowledgeChunk.embedding.cosine_distance(query_vector).label("distance")
                rows = db.execute(
                    select(KnowledgeChunk, distance_expr)
                    .where(*filters)
                    .order_by(distance_expr, KnowledgeChunk.id)
                    .limit(n_results)
                ).all()
                hits: list[VectorHit] = []
                for chunk, distance in rows:
                    if not chunk.chroma_id:
                        continue
                    hits.append(
                        VectorHit(
                            id=str(chunk.chroma_id),
                            text=chunk.text,
                            distance=float(distance),
                            metadata=_metadata_for_chunk(chunk),
                        )
                    )
                return hits

            # SQLite/dev fallback: compute cosine distance in Python.
            candidates = list(db.scalars(select(KnowledgeChunk).where(*filters)).all())
            scored: list[VectorHit] = []
            for chunk in candidates:
                raw = chunk.embedding
                if not isinstance(raw, (list, tuple)) or not chunk.chroma_id:
                    continue
                scored.append(
                    VectorHit(
                        id=str(chunk.chroma_id),
                        text=chunk.text,
                        distance=_cosine_distance(query_vector, [float(v) for v in raw]),
                        metadata=_metadata_for_chunk(chunk),
                    )
                )
            scored.sort(key=lambda hit: (hit.distance, hit.id))
            return scored[:n_results]
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError("The vector query could not be completed.") from exc

    def item_vector_ids(self, knowledge_item_id: int, session: Session | None = None) -> list[str]:
        db = self._require_session(session)
        try:
            rows = db.scalars(
                select(KnowledgeChunk.chroma_id)
                .where(
                    KnowledgeChunk.knowledge_item_id == int(knowledge_item_id),
                    KnowledgeChunk.status == ChunkStatus.INDEXED,
                    KnowledgeChunk.chroma_id.is_not(None),
                    KnowledgeChunk.embedding.is_not(None),
                )
                .order_by(KnowledgeChunk.chunk_index)
            ).all()
            return [str(value) for value in rows if value]
        except Exception as exc:
            raise VectorStoreError("The vector store lookup could not be completed.") from exc

    def delete(self, ids: Sequence[str], session: Session | None = None) -> None:
        """Clear embeddings for the given vector IDs."""

        if not ids:
            return
        db = self._require_session(session)
        try:
            rows = list(
                db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.chroma_id.in_(list(ids)))).all()
            )
            for row in rows:
                row.embedding = None
                row.status = ChunkStatus.PENDING
                # Keep chroma_id/content hash/text metadata; reindex can reuse IDs.
            db.flush()
        except Exception as exc:
            raise VectorStoreError("The embedding vectors could not be deleted.") from exc

    def delete_stale(self, knowledge_item_id: int, keep_ids: set[str], session: Session | None = None) -> None:
        db = self._require_session(session)
        try:
            rows = list(
                db.scalars(
                    select(KnowledgeChunk).where(
                        KnowledgeChunk.knowledge_item_id == int(knowledge_item_id),
                        KnowledgeChunk.chroma_id.is_not(None),
                    )
                ).all()
            )
            for row in rows:
                if row.chroma_id in keep_ids:
                    continue
                row.embedding = None
                # Stale rows should not be returned by semantic search.
                row.status = ChunkStatus.PENDING
            db.flush()
        except Exception as exc:
            raise VectorStoreError("The stale embedding vectors could not be deleted.") from exc


def connect_vector_store(app: FastAPI) -> VectorStore:
    """Initialize the SQL-backed vector store for the app lifespan."""

    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    store = VectorStore(settings)
    store.connect()

    app.state.vector_store = store
    # Compatibility attributes (old code/tests may reference these).
    app.state.chroma_client = None
    app.state.chroma_collection = None
    logger.info(
        "vector_store_initialized",
        extra={"backend": "pgvector/sql"},
    )
    return store


def close_vector_store(app: FastAPI) -> None:
    """Close the lifespan-owned store and clear its application state."""

    store = getattr(app.state, "vector_store", None)
    if store is not None:
        store.close()
    app.state.vector_store = None
    app.state.chroma_client = None
    app.state.chroma_collection = None


def get_vector_store(request: Request) -> VectorStore:
    """FastAPI dependency exposing the lifespan-owned vector store."""

    store = getattr(request.app.state, "vector_store", None)
    if store is None or getattr(store, "connected", False) is not True:
        raise VectorStoreUnavailableError()
    return store


__all__ = [
    "CHROMA_DISTANCE",
    "VectorHit",
    "VectorStore",
    "VectorStoreError",
    "VectorStoreUnavailableError",
    "close_vector_store",
    "connect_vector_store",
    "get_vector_store",
    "stable_chroma_id",
]


