"""Store persistent dense chunk embeddings in pgvector with an HNSW cosine index."""
from alembic import op

revision = "ai_004"
down_revision = "ai_003"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
    op.execute(
        """
        CREATE TABLE ai_chunk_embeddings (
            chunk_id INTEGER PRIMARY KEY REFERENCES ai_chunks(id) ON DELETE CASCADE,
            model_version VARCHAR(120) NOT NULL,
            embedding public.vector(384) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_ai_chunk_embeddings_hnsw
        ON ai_chunk_embeddings USING hnsw (embedding public.vector_cosine_ops)
        """
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS ai_chunk_embeddings")
