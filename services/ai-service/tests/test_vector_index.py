"""Unit tests for pgvector dense indexing, hybrid RRF retrieval, fallback, and /embed."""

import json
import sys
from types import ModuleType
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, select

from ai_service import chat, rag, vector_index
from ai_service.config import Settings
from ai_service.models import Base, KnowledgeChunk, KnowledgeChunkEmbedding, utcnow
from ai_service.rag import retrieve, upsert_document
from ai_service.reindex_vectors import reindex_all
from ai_service.schemas import ChatRequest
from ai_support import FakeCache


def _seed_doc(db, *, source_id, title, text, scope="film_education"):
    return upsert_document(
        db,
        dict(
            source_id=source_id,
            title=title,
            version="1",
            source_url="/film",
            effective_at=utcnow(),
            approved=True,
            provenance={"scope": scope},
            blocks=[{"text": text, "page_start": 1}],
        ),
    )


def test_retrieve_hybrid_uses_pgvector_dense_candidates_and_rrf(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        doc_en = _seed_doc(
            db,
            source_id="book-en",
            title="Camera Movement",
            text="Pan rotates the camera horizontally on a tripod.",
        )
        doc_vi = _seed_doc(
            db,
            source_id="guide-vi",
            title="Lia máy cơ bản",
            text="Kỹ thuật lia máy giúp theo dõi nhân vật di chuyển ngang.",
        )
        chunk_en = db.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_en.id)).one()
        chunk_vi = db.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_vi.id)).one()

        monkeypatch.setattr(vector_index, "supports_vectors", lambda _db: True)
        monkeypatch.setattr(
            rag,
            "dense_scores",
            lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Brute-force dense_scores must not run")),
        )
        # Only chunk_en is returned by pgvector top-k; chunk_vi must only get BM25 RRF score.
        monkeypatch.setattr(
            vector_index,
            "dense_candidates",
            lambda _db, question, scope, url, **kw: {chunk_en.id: 0.92},
        )

        trace = {}
        results = retrieve(
            db,
            "lia máy",
            limit=2,
            strategy="hybrid",
            scope="film_education",
            embedding_url="http://ai-embedding:8011",
            trace=trace,
        )

    assert trace["strategy"] == "hybrid"
    assert trace["effective_strategy"] == "hybrid"
    assert trace["used_pgvector"] is True
    assert "retrieval_fallback" not in trace
    assert {item["source_id"] for item in results} == {"book-en", "guide-vi"}
    # Both have rank-1 in one signal (chunk_vi in BM25, chunk_en in dense); tie breaks by smaller chunk.id (chunk_en).
    assert results[0]["score"] == pytest.approx(1 / 61)
    assert results[1]["score"] == pytest.approx(1 / 61)
    engine.dispose()


def test_retrieve_falls_back_to_bm25_and_records_trace_when_embedding_fails(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        _seed_doc(
            db,
            source_id="policy-hold",
            title="Chính sách giữ ghế",
            text="Thời gian giữ ghế là 10 phút trước khi thanh toán.",
            scope="policy",
        )
        monkeypatch.setattr(vector_index, "supports_vectors", lambda _db: True)

        def broken_dense(*args, **kwargs):
            raise httpx.ConnectError("ai-embedding down")

        monkeypatch.setattr(vector_index, "dense_candidates", broken_dense)

        # Default fallback_to_bm25=False raises (preserves admin diagnostics & benchmark accuracy).
        with pytest.raises(httpx.ConnectError):
            retrieve(db, "giữ ghế bao lâu", strategy="hybrid", scope="policy", embedding_url="http://ai-embedding:8011")

        # Chat path sets fallback_to_bm25=True: falls back to BM25 and marks trace.
        trace = {}
        results = retrieve(
            db,
            "giữ ghế bao lâu",
            strategy="hybrid",
            scope="policy",
            embedding_url="http://ai-embedding:8011",
            fallback_to_bm25=True,
            trace=trace,
        )
        assert len(results) == 1
        assert results[0]["source_id"] == "policy-hold"
        assert trace["strategy"] == "hybrid"
        assert trace["effective_strategy"] == "bm25"
        assert trace["retrieval_fallback"] == "bm25"

        # End-to-end chat turn also surfaces retrieval_strategy and retrieval_fallback.
        class DummyReader:
            def matches(self, _message):
                return type("M", (), {"film_id": [], "theater_id": []})()

            def names(self, _ctx):
                return type("N", (), {"film_name": None, "theater_name": None})()

        settings = Settings(
            database_url="sqlite://",
            redis_url="redis://localhost/0",
            writes_enabled=True,
            retrieval_strategy="hybrid",
            embedding_url="http://ai-embedding:8011",
        )
        response = chat.chat(db, 1, ChatRequest(message="Giữ ghế bao lâu?"), FakeCache(), DummyReader(), settings)
    assert response["status"] == "ok"
    assert "10 phút" in response["answer"]
    assert response["retrieval_strategy"] == "hybrid"
    assert response["retrieval_fallback"] == "bm25"
    engine.dispose()


def test_index_document_skips_existing_vectors_and_reindexes_on_model_change(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    calls = []

    def fake_embed(origin, texts, kind, *, dimensions=384, deadline=None, timeout=8.0):
        calls.append((kind, list(texts)))
        return ([[0.25] * dimensions for _ in texts], "e5-small@rev1")

    monkeypatch.setattr(vector_index, "supports_vectors", lambda _db: True)
    monkeypatch.setattr(vector_index, "current_model_version", lambda _url: "e5-small@rev1")
    monkeypatch.setattr(vector_index, "embed_texts", fake_embed)

    with Session(engine) as db:
        doc = upsert_document(
            db,
            dict(
                source_id="multi",
                title="Guide",
                version="1",
                source_url="/guide",
                effective_at=utcnow(),
                approved=True,
                provenance={"scope": "policy"},
                blocks=[{"text": "First paragraph."}, {"text": "Second paragraph."}],
            ),
        )
        first_written = vector_index.index_document(db, doc.id, "http://ai-embedding:8011", dimensions=4)
        assert first_written == 2
        assert len(calls) == 1 and calls[0] == ("passage", ["First paragraph.", "Second paragraph."])

        # Second pass with same model_version skips all chunks (0 embed calls).
        second_written = vector_index.index_document(db, doc.id, "http://ai-embedding:8011", dimensions=4)
        assert second_written == 0
        assert len(calls) == 1

        # Reindex with a new model_version replaces the vectors.
        monkeypatch.setattr(vector_index, "current_model_version", lambda _url: "e5-small@rev2")
        monkeypatch.setattr(
            vector_index,
            "embed_texts",
            lambda origin, texts, kind, *, dimensions=384, **kw: ([[0.5] * dimensions for _ in texts], "e5-small@rev2"),
        )
        reindexed, docs_count, version = reindex_all(db, "http://ai-embedding:8011", dimensions=4)
        assert (reindexed, docs_count, version) == (2, 1, "e5-small@rev2")
        stored = db.exec(select(KnowledgeChunkEmbedding)).all()
        assert len(stored) == 2
        assert all(row.model_version == "e5-small@rev2" and row.embedding == [0.5] * 4 for row in stored)
    engine.dispose()


def test_embed_texts_validates_shape_and_finite_values(monkeypatch):
    original = httpx.Client

    def transport_for(payload):
        def respond(_request):
            return httpx.Response(200, json=payload)

        return lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "Client", transport_for({"vectors": [[0.1, 0.2, 0.3]], "model": "e5", "revision": "abc"}))
    vectors, version = vector_index.embed_texts("http://ai-embedding:8011", ["hello"], "query", dimensions=3)
    assert vectors == [[0.1, 0.2, 0.3]] and version == "e5@abc"

    # Wrong vector dimension.
    monkeypatch.setattr(httpx, "Client", transport_for({"vectors": [[0.1, 0.2]], "model": "e5", "revision": "abc"}))
    with pytest.raises(ValueError, match="values"):
        vector_index.embed_texts("http://ai-embedding:8011", ["hello"], "query", dimensions=3)

    # Non-finite value (NaN serialized via invalid JSON float check or None/bool).
    monkeypatch.setattr(httpx, "Client", transport_for({"vectors": [[True, 0.2, 0.3]], "model": "e5", "revision": "abc"}))
    with pytest.raises(ValueError, match="values"):
        vector_index.embed_texts("http://ai-embedding:8011", ["hello"], "query", dimensions=3)

    # Wrong vector count.
    monkeypatch.setattr(httpx, "Client", transport_for({"vectors": [], "model": "e5", "revision": "abc"}))
    with pytest.raises(ValueError, match="count"):
        vector_index.embed_texts("http://ai-embedding:8011", ["hello"], "query", dimensions=3)


def test_serve_retrieval_embed_endpoint_validates_inputs_and_prefixes(monkeypatch):
    import numpy as np
    from ml.serve_retrieval import create_app

    encoded_calls = []

    class FakeSentenceTransformer:
        device = "cpu"

        def __init__(self, model_id, **kwargs):
            self.model_id = model_id

        def encode(self, texts, normalize_embeddings=True, batch_size=16):
            encoded_calls.append(list(texts))
            return np.array([[0.5, 0.5, 0.5, 0.5] for _ in texts], dtype=np.float32)

    fake_st = ModuleType("sentence_transformers")
    fake_st.SentenceTransformer = FakeSentenceTransformer
    fake_st.CrossEncoder = MagicMock()
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st)

    revision = "6" * 40
    app = create_app("intfloat/multilingual-e5-small", revision, device="cpu")
    with TestClient(app) as client:
        ok = client.post("/embed", json={"texts": ["lia máy là gì"], "kind": "query"})
        assert ok.status_code == 200
        body = ok.json()
        assert body["model"] == "intfloat/multilingual-e5-small"
        assert body["revision"] == revision
        assert body["dim"] == 4
        assert body["vectors"] == [[0.5, 0.5, 0.5, 0.5]]
        assert encoded_calls[-1] == ["query: lia máy là gì"]

        # Passage kind uses passage prefix.
        passage = client.post("/embed", json={"texts": ["Pan rotates horizontally."], "kind": "passage"})
        assert passage.status_code == 200
        assert encoded_calls[-1] == ["passage: Pan rotates horizontally."]

        # Input validation checks.
        assert client.post("/embed", json={"texts": [], "kind": "query"}).status_code == 422
        assert client.post("/embed", json={"texts": ["   "], "kind": "query"}).status_code == 422
        assert client.post("/embed", json={"texts": ["ok"], "kind": "other"}).status_code == 422
        assert client.post("/embed", json={"texts": ["x" * 10001], "kind": "passage"}).status_code == 422


def test_dense_candidates_and_hybrid_query_real_pgvector(ai_store, monkeypatch):
    """Runs the real `<=>` query; mocks above cannot catch SQL/comparator errors."""

    def fake_embed(origin, texts, kind, *, dimensions=384, deadline=None, timeout=8.0):
        def vector(text):
            values = [0.0] * dimensions
            for word in text.lower().split():
                values[sum(map(ord, word)) % dimensions] += 1.0
            norm = sum(v * v for v in values) ** 0.5 or 1.0
            return [v / norm for v in values]

        return [vector(text) for text in texts], "fake-e5@rev1"

    monkeypatch.setattr(vector_index, "embed_texts", fake_embed)
    monkeypatch.setattr(vector_index, "current_model_version", lambda _url, **kw: "fake-e5@rev1")
    with Session(ai_store) as db:
        hold = _seed_doc(db, source_id="hold", title="Giu ghe", text="giu ghe 10 phut", scope="policy")
        qr = _seed_doc(db, source_id="qr", title="QR", text="ma qr soat ve", scope="policy")
        film = _seed_doc(db, source_id="pan", title="Pan", text="ma qr soat ve", scope="film_education")
        for doc in (hold, qr, film):
            assert vector_index.index_document(db, doc.id, "http://ai-embedding:8011") == 1
        assert vector_index.supports_vectors(db)
        db.rollback()

        dense = vector_index.dense_candidates(db, "ma qr soat ve", "policy", "http://ai-embedding:8011", limit=5)
        db.rollback()
        qr_chunk = db.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id == qr.id)).one()
        assert max(dense, key=dense.get) == qr_chunk.id
        assert dense[qr_chunk.id] == pytest.approx(1.0)
        # Scope filter excludes the identical film_education chunk.
        film_chunk = db.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id == film.id)).one()
        assert film_chunk.id not in dense
        db.rollback()

        trace = {}
        results = retrieve(db, "giu ghe bao lau", strategy="hybrid", scope="policy",
                           embedding_url="http://ai-embedding:8011", trace=trace)
    assert trace == {"strategy": "hybrid", "effective_strategy": "hybrid", "used_pgvector": True}
    assert results[0]["source_id"] == "hold"
