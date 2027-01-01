"""Add match_events table for online eval guardrails and user feedback.

Revision ID: 0003_match_events
Revises: 0002_resume_embeddings
Create Date: 2027-01-01
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_match_events"
down_revision = "0002_resume_embeddings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "match_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.BigInteger(), nullable=False),
        sa.Column("resume_id", sa.Uuid(), nullable=False),
        sa.Column("jd_hash", sa.String(length=64), nullable=False),
        sa.Column("jd_length", sa.Integer(), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("score_version", sa.String(length=16), nullable=False, server_default="v2"),
        sa.Column("parser_version", sa.String(length=64), nullable=True),
        sa.Column("chunking_version", sa.String(length=32), nullable=False, server_default="v1_section"),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("max_relevance", sa.Float(), nullable=True),
        sa.Column("avg_relevance", sa.Float(), nullable=True),
        sa.Column("jd_skills_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_mandatory_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_preferred_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "missing_mandatory_skills",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("jd_parse_failed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "guardrail_flags",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("ai_review_status", sa.String(length=24), nullable=False, server_default="skipped"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("feedback_rating", sa.String(length=16), nullable=True),
        sa.Column("feedback_score_feel", sa.String(length=24), nullable=True),
        sa.Column("feedback_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["owner_user_id"], ["auth_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resume_id"], ["resume_records.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_match_events_owner_created", "match_events", ["owner_user_id", "created_at"])
    op.create_index("ix_match_events_created", "match_events", ["created_at"])
    op.create_index("ix_match_events_resume_id", "match_events", ["resume_id"])


def downgrade() -> None:
    op.drop_index("ix_match_events_resume_id", table_name="match_events")
    op.drop_index("ix_match_events_created", table_name="match_events")
    op.drop_index("ix_match_events_owner_created", table_name="match_events")
    op.drop_table("match_events")
