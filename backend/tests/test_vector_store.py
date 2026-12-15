"""Tests for persistent vector storage (pgvector/SQL backend)."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import (
    DEFAULT_CHROMA_COLLECTION,
    DEFAULT_CHROMA_PATH,
    DEFAULT_RETRIEVAL_TOP_K,
    PROJECT_ROOT,
    Settings,
)
from app.core.database import Database, create_database, init_db
from app.main import create_app
from app.models import ChunkStatus, KnowledgeChunk, KnowledgeItem, ItemStatus, SourceType
from app.services.embeddings import EMBEDDING_DIMENSION
from app.services.vector_store import VectorStore

ALPHA = [1.0] + [0.0] * (EMBEDDING_DIMENSION - 1)
BETA = [0.0, 1.0] + [0.0] * (EMBEDDING_DIMENSION - 2)


def _settings(tmp_path: Path, name: str = "store.db") -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path.joinpath(name).as_posix()}",
        chroma_path=tmp_path / f"chroma-{name}",
    )


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    db = create_database(_settings(tmp_path).database_url)
    init_db(db)
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def store() -> VectorStore:
    s = VectorStore(_settings(Path(".")))
    s.connect()
    return s


def _make_chunk(
    session,
    *,
    item_id: int,
    index: int,
    text: str,
    chroma_id: str | None = None,
) -> KnowledgeChunk:
    item = session.get(KnowledgeItem, item_id)
    if item is None:
        item = KnowledgeItem(content="item", source_type=SourceType.NOTE, status=ItemStatus.COMPLETED)
        session.add(item)
        session.flush()
        item_id = item.id
    chunk = KnowledgeChunk(
        knowledge_item_id=item_id,
        user_id=item.user_id,
        chunk_index=index,
        content_hash=f"{index:064x}",
        text=text,
        token_count=1,
        embedding_model="sentence-transformers/all-MiniLM-L6-v2",
        dimension=EMBEDDING_DIMENSION,
        chroma_id=chroma_id,
        status=ChunkStatus.PENDING,
    )
    session.add(chunk)
    session.flush()
    return chunk


def test_chroma_settings_are_anchored_like_sqlite() -> None:
    defaults = Settings()

    assert DEFAULT_CHROMA_PATH == "./storage/chroma"
    assert DEFAULT_CHROMA_COLLECTION == "mindvault_chunks"
    assert DEFAULT_RETRIEVAL_TOP_K == 8
    assert defaults.chroma_path == PROJECT_ROOT / "storage" / "chroma"
    assert defaults.chroma_collection_name == "mindvault_chunks"
    assert defaults.retrieval_top_k == 8

    custom = Settings(chroma_path="./custom/chroma", retrieval_top_k=3)
    assert custom.chroma_path == PROJECT_ROOT / "custom" / "chroma"
    assert custom.retrieval_top_k == 3


def test_vector_store_is_initialized_by_lifespan_and_closed_on_shutdown(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, "lifespan.db"))

    assert app.state.vector_store is None
    assert app.state.chroma_client is None
    assert app.state.chroma_collection is None

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        active: VectorStore = app.state.vector_store
        assert active.connected
        assert app.state.chroma_client is None
        assert app.state.chroma_collection is None

    assert app.state.vector_store is None
    assert app.state.chroma_client is None
    assert app.state.chroma_collection is None
    assert not active.connected


def test_vectors_persist_across_client_restart(database: Database, store: VectorStore) -> None:
    with database.session_factory() as session:
        chunk = _make_chunk(session, item_id=1, index=0, text="survives restart", chroma_id="persistent")
        store.upsert(
            ids=["persistent"],
            embeddings=[ALPHA],
            documents=["survives restart"],
            metadatas=[{"knowledge_item_id": chunk.knowledge_item_id, "knowledge_chunk_id": chunk.id}],
            session=session,
        )
        session.commit()

    with database.session_factory() as session:
        assert store.count(session=session) == 0  # not marked indexed by vector store itself
        chunk = session.get(KnowledgeChunk, chunk.id)
        assert chunk is not None
        chunk.status = ChunkStatus.INDEXED
        session.commit()

    with database.session_factory() as session:
        assert store.count(session=session) == 1
        hits = store.query(ALPHA, n_results=1, session=session)
        assert [hit.id for hit in hits] == ["persistent"]
        assert hits[0].text == "survives restart"
        assert hits[0].metadata["knowledge_item_id"] == chunk.knowledge_item_id


def test_upsert_replaces_existing_id_without_duplicates(database: Database, store: VectorStore) -> None:
    with database.session_factory() as session:
        chunk = _make_chunk(session, item_id=1, index=0, text="old text", chroma_id="same-id")
        store.upsert(
            ids=["same-id"],
            embeddings=[ALPHA],
            documents=["old text"],
            metadatas=[{"knowledge_chunk_id": chunk.id, "knowledge_item_id": chunk.knowledge_item_id}],
            session=session,
        )
        store.upsert(
            ids=["same-id"],
            embeddings=[BETA],
            documents=["new text"],
            metadatas=[{"knowledge_chunk_id": chunk.id, "knowledge_item_id": chunk.knowledge_item_id}],
            session=session,
        )
        chunk.status = ChunkStatus.INDEXED
        session.commit()

    with database.session_factory() as session:
        assert store.count(session=session) == 1
        hits = store.query(BETA, n_results=1, session=session)
        assert hits[0].id == "same-id"
        assert hits[0].text == "old text"  # document is stored in SQL chunk row
        assert hits[0].metadata["knowledge_chunk_id"] == chunk.id


def test_cleanup_only_deletes_stale_ids_for_one_item(database: Database, store: VectorStore) -> None:
    with database.session_factory() as session:
        keep = _make_chunk(session, item_id=1, index=0, text="keep", chroma_id="keep")
        stale = _make_chunk(session, item_id=keep.knowledge_item_id, index=1, text="stale", chroma_id="stale")
        other_item = KnowledgeItem(content="other", source_type=SourceType.NOTE, status=ItemStatus.COMPLETED)
        session.add(other_item)
        session.flush()
        other = _make_chunk(session, item_id=other_item.id, index=0, text="other", chroma_id="other-item")
        for c in (keep, stale, other):
            c.status = ChunkStatus.INDEXED
            c.embedding = ALPHA if c.chroma_id != "stale" else BETA
        session.commit()

        store.delete_stale(keep.knowledge_item_id, {"keep"}, session=session)
        session.commit()

    with database.session_factory() as session:
        assert store.item_vector_ids(keep.knowledge_item_id, session=session) == ["keep"]
        assert set(store.item_vector_ids(other_item.id, session=session)) == {"other-item"}
        stale_row = session.get(KnowledgeChunk, stale.id)
        assert stale_row is not None
        assert stale_row.embedding is None
        assert stale_row.status == ChunkStatus.PENDING
