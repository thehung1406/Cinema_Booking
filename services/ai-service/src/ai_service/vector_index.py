"""Persistent pgvector dense chunk index and nearest-neighbor retrieval."""

import logging
import math
from time import monotonic

import httpx
from pgvector.sqlalchemy import Vector
from sqlalchemy import Float, bindparam, delete, func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from .models import KnowledgeChunk, KnowledgeChunkEmbedding, KnowledgeDocument, utcnow

EMBEDDING_DIMENSIONS = 384
DEFAULT_INDEX_BATCH_SIZE = 64
MAX_EMBED_BATCH_SIZE = 500
logger = logging.getLogger("cinema.ai")


def _model_version(model: str | None, revision: str | None) -> str:
    model = (model or "").strip()
    revision = (revision or "").strip()
    if model and revision:
        return f"{model}@{revision}"
    return model


def supports_vectors(db) -> bool:
    if db is None or getattr(db, "bind", None) is None:
        return False
    if db.bind.dialect.name != "postgresql":
        return False
    return db.execute(text("SELECT to_regclass('ai_chunk_embeddings')")).scalar_one_or_none() is not None


def current_model_version(origin: str, *, timeout: float = 5.0) -> str:
    if not origin:
        return ""
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            response = client.get(origin.rstrip("/") + "/health/ready")
            if response.status_code != 200:
                return ""
            payload = response.json()
        return _model_version(payload.get("embedding_model"), payload.get("revision"))
    except Exception:
        return ""


def embed_texts(
    origin: str,
    texts: list[str],
    kind: str,
    *,
    dimensions: int = EMBEDDING_DIMENSIONS,
    deadline: float | None = None,
    timeout: float = 8.0,
) -> tuple[list[list[float]], str]:
    if not origin:
        raise RuntimeError("Inference service is not configured")
    if kind not in {"query", "passage"}:
        raise ValueError("Unsupported embedding kind")
    if not texts:
        return [], ""
    request_timeout = timeout if deadline is None else min(timeout, deadline - monotonic())
    if request_timeout <= 0:
        raise TimeoutError("Retrieval inference budget exhausted")
    with httpx.Client(timeout=request_timeout, trust_env=False, follow_redirects=False) as client:
        response = client.post(origin.rstrip("/") + "/embed", json={"texts": list(texts), "kind": kind})
        response.raise_for_status()
        payload = response.json()
    vectors = payload.get("vectors")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise ValueError("Invalid embedding vector count")
    cleaned: list[list[float]] = []
    for vector in vectors:
        if (
            not isinstance(vector, list)
            or len(vector) != dimensions
            or any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in vector)
        ):
            raise ValueError("Invalid embedding vector values")
        cleaned.append([float(v) for v in vector])
    return cleaned, _model_version(payload.get("model"), payload.get("revision"))


def index_document(
    db,
    document_id: int,
    embedding_url: str,
    *,
    dimensions: int = EMBEDDING_DIMENSIONS,
    batch_size: int = DEFAULT_INDEX_BATCH_SIZE,
    model_version: str | None = None,
    timeout: float = 60.0,
) -> int:
    if not embedding_url or not supports_vectors(db):
        return 0
    if batch_size < 1 or batch_size > MAX_EMBED_BATCH_SIZE:
        raise ValueError("Invalid embedding batch size")
    expected_version = model_version if model_version is not None else current_model_version(embedding_url)
    chunks = db.exec(
        select(KnowledgeChunk.id, KnowledgeChunk.content)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(KnowledgeChunk.id)
    ).all()
    if not chunks:
        db.rollback()
        return 0
    chunk_ids = [chunk_id for chunk_id, _ in chunks]
    existing_stmt = select(KnowledgeChunkEmbedding.chunk_id).where(KnowledgeChunkEmbedding.chunk_id.in_(chunk_ids))
    if expected_version:
        existing_stmt = existing_stmt.where(KnowledgeChunkEmbedding.model_version == expected_version)
    indexed_ids = set(db.exec(existing_stmt).all())
    missing = [(chunk_id, content) for chunk_id, content in chunks if chunk_id not in indexed_ids]
    # Release DB connection/transaction before calling the remote embedding service.
    db.rollback()
    if not missing:
        return 0

    written = 0
    is_postgres = db.bind is not None and db.bind.dialect.name == "postgresql"
    for offset in range(0, len(missing), batch_size):
        batch = missing[offset:offset + batch_size]
        vectors, returned_version = embed_texts(
            embedding_url,
            [content for _, content in batch],
            "passage",
            dimensions=dimensions,
            timeout=timeout,
        )
        version = returned_version or expected_version or "unknown"
        batch_ids = [chunk_id for chunk_id, _ in batch]
        still_present = set(db.exec(select(KnowledgeChunk.id).where(KnowledgeChunk.id.in_(batch_ids))).all())
        now = utcnow()
        rows = [
            dict(chunk_id=chunk_id, model_version=version, embedding=vector, created_at=now)
            for (chunk_id, _), vector in zip(batch, vectors)
            if chunk_id in still_present
        ]
        if not rows:
            db.rollback()
            continue
        try:
            if is_postgres:
                stmt = pg_insert(KnowledgeChunkEmbedding).values(rows)
                stmt = stmt.on_conflict_do_update(
                    index_elements=[KnowledgeChunkEmbedding.chunk_id],
                    set_={
                        "model_version": stmt.excluded.model_version,
                        "embedding": stmt.excluded.embedding,
                        "created_at": stmt.excluded.created_at,
                    },
                )
                db.execute(stmt)
            else:
                db.exec(delete(KnowledgeChunkEmbedding).where(KnowledgeChunkEmbedding.chunk_id.in_(still_present)))
                db.add_all([KnowledgeChunkEmbedding(**row) for row in rows])
            db.commit()
            written += len(rows)
        except IntegrityError:
            db.rollback()
            logger.warning("Skipped dense embeddings for concurrently replaced document_id=%s", document_id)
    return written


def try_index_document(
    db,
    document_id: int,
    embedding_url: str,
    *,
    dimensions: int = EMBEDDING_DIMENSIONS,
    batch_size: int = DEFAULT_INDEX_BATCH_SIZE,
) -> int:
    if not embedding_url:
        return 0
    try:
        return index_document(db, document_id, embedding_url, dimensions=dimensions, batch_size=batch_size)
    except Exception:
        db.rollback()
        logger.warning("Dense vector indexing failed for document_id=%s; BM25 remains active", document_id, exc_info=True)
        return 0


def dense_candidates(
    db,
    question: str,
    scope: str | None,
    embedding_url: str,
    *,
    limit: int = 50,
    dimensions: int = EMBEDDING_DIMENSIONS,
    deadline: float | None = None,
) -> dict[int, float]:
    # Embed the query before opening the PostgreSQL read transaction.
    vectors, model_version = embed_texts(
        embedding_url, [question], "query", dimensions=dimensions, deadline=deadline
    )
    query_vector = vectors[0]
    # The column is JSON().with_variant(Vector), so its comparator lacks pgvector helpers; use `<=>` directly.
    distance = KnowledgeChunkEmbedding.embedding.op("<=>", return_type=Float)(
        bindparam("query_vector", query_vector, type_=Vector(dimensions))
    )
    stmt = (
        select(KnowledgeChunkEmbedding.chunk_id, distance.label("distance"))
        .join(KnowledgeChunk, KnowledgeChunk.id == KnowledgeChunkEmbedding.chunk_id)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeDocument.approved.is_(True),
            KnowledgeDocument.effective_at <= utcnow(),
        )
    )
    if model_version:
        stmt = stmt.where(KnowledgeChunkEmbedding.model_version == model_version)
    if scope:
        stmt = stmt.where(
            func.coalesce(KnowledgeDocument.provenance.op("->>")("scope"), "policy") == scope
        )
    # Order by distance only: any extra sort key stops PostgreSQL from using the HNSW index.
    # Ties are broken by chunk id later in rag.retrieve.
    stmt = stmt.order_by(distance).limit(limit)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        # pgvector >= 0.8: keep scanning the graph when approved/scope filters drop candidates,
        # and search at least `limit` neighbours. SET LOCAL ends with the caller's rollback.
        db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
        db.execute(text(f"SET LOCAL hnsw.ef_search = {max(40, min(int(limit), 1000))}"))
    rows = db.exec(stmt).all()
    return {chunk_id: 1.0 - float(dist) for chunk_id, dist in rows if dist is not None}
