"""Store PII-redacted resume chunks and Jina vectors in pgvector.

Revision ID: 0002_resume_embeddings
Revises: 0001_resume_records
Create Date: 2026-12-19
"""

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision = "0002_resume_embeddings"
down_revision = "0001_resume_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "resume_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("resume_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(length=80), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(length=80), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["resume_id"], ["resume_records.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("resume_id", "chunk_index", name="uq_resume_embedding_chunk"),
    )
    op.create_index("ix_resume_embeddings_resume", "resume_embeddings", ["resume_id"])
    op.create_index(
        "ix_resume_embeddings_vector_hnsw",
        "resume_embeddings",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_resume_embeddings_vector_hnsw", table_name="resume_embeddings")
    op.drop_index("ix_resume_embeddings_resume", table_name="resume_embeddings")
    op.drop_table("resume_embeddings")
