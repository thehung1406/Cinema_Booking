"""Backfill or refresh persistent pgvector dense embeddings for knowledge chunks."""

import argparse

from sqlalchemy import create_engine
from sqlmodel import Session, select

from . import vector_index
from .config import Settings
from .models import KnowledgeDocument
from .vector_index import DEFAULT_INDEX_BATCH_SIZE


def reindex_all(
    db,
    embedding_url: str,
    *,
    dimensions: int = 384,
    batch_size: int = DEFAULT_INDEX_BATCH_SIZE,
    approved_only: bool = True,
    document_id: int | None = None,
) -> tuple[int, int, str]:
    if not embedding_url:
        raise RuntimeError("AI_EMBEDDING_URL is required to index dense chunk vectors")
    if not vector_index.supports_vectors(db):
        raise RuntimeError("PostgreSQL pgvector table ai_chunk_embeddings is not available; run ai_004 migration first")
    model_version = vector_index.current_model_version(embedding_url)
    stmt = select(KnowledgeDocument.id).order_by(KnowledgeDocument.id)
    if document_id is not None:
        stmt = stmt.where(KnowledgeDocument.id == document_id)
    elif approved_only:
        stmt = stmt.where(KnowledgeDocument.approved.is_(True))
    doc_ids = list(db.exec(stmt).all())
    db.rollback()
    total_chunks = 0
    for doc_id in doc_ids:
        total_chunks += vector_index.index_document(
            db,
            doc_id,
            embedding_url,
            dimensions=dimensions,
            batch_size=batch_size,
            model_version=model_version,
        )
    return total_chunks, len(doc_ids), model_version


def main():
    parser = argparse.ArgumentParser(description="Backfill dense pgvector embeddings for AI knowledge chunks.")
    parser.add_argument("--all", action="store_true", help="Index unapproved drafts as well as approved documents.")
    parser.add_argument("--document-id", type=int, help="Reindex a single document ID.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_INDEX_BATCH_SIZE)
    args = parser.parse_args()
    settings = Settings()
    engine = create_engine(settings.database_url)
    try:
        with Session(engine) as db:
            indexed, docs, model_version = reindex_all(
                db,
                settings.embedding_url,
                dimensions=settings.embedding_dimensions,
                batch_size=args.batch_size,
                approved_only=not args.all,
                document_id=args.document_id,
            )
    finally:
        engine.dispose()
    print(f"Indexed {indexed} chunks across {docs} documents (model={model_version or 'auto'}).")


if __name__ == "__main__":
    main()
