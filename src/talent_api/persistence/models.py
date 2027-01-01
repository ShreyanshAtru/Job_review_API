import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid
from pgvector.sqlalchemy import Vector

from talent_api.persistence.base import Base


# Django owns this table. Keep only its key in this metadata so SQLAlchemy can
# resolve the cross-service foreign key without treating the table as ours.
Table(
    "auth_user",
    Base.metadata,
    Column("id", BigInteger, primary_key=True),
    info={"external": True},
)


class ResumeRecord(Base):
    __tablename__ = "resume_records"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "sha256", name="uq_resume_owner_sha256"),
        Index("ix_resume_records_owner_created", "owner_user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("auth_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="uploaded")
    complexity_route: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    profile_versions: Mapped[list["ResumeProfileVersion"]] = relationship(
        back_populates="resume",
        cascade="all, delete-orphan",
        order_by="ResumeProfileVersion.version.desc()",
    )


class ResumeProfileVersion(Base):
    __tablename__ = "resume_profile_versions"
    __table_args__ = (UniqueConstraint("resume_id", "version", name="uq_resume_profile_version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resume_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    profile_json: Mapped[dict[str, Any]] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)
    encrypted_contact: Mapped[str | None] = mapped_column(Text)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    resume: Mapped[ResumeRecord] = relationship(back_populates="profile_versions")


class ResumeEmbedding(Base):
    __tablename__ = "resume_embeddings"
    __table_args__ = (
        UniqueConstraint("resume_id", "chunk_index", name="uq_resume_embedding_chunk"),
        Index("ix_resume_embeddings_resume", "resume_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("resume_records.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str] = mapped_column(String(80), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(80), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MatchEvent(Base):
    """Privacy-safe telemetry and user feedback log for every /api/v1/match call.

    Stores NO raw JD text and NO raw resume text — only jd_hash (SHA-256),
    canonical skill labels, scores, latency, guardrail flags, and user rating.
    """

    __tablename__ = "match_events"
    __table_args__ = (
        Index("ix_match_events_owner_created", "owner_user_id", "created_at"),
        Index("ix_match_events_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("auth_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    resume_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resume_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    jd_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    jd_length: Mapped[int] = mapped_column(Integer, nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v2")
    parser_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunking_version: Mapped[str] = mapped_column(String(32), nullable=False, default="v1_section")
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    max_relevance: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_relevance: Mapped[float | None] = mapped_column(Float, nullable=True)
    jd_skills_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missing_mandatory_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missing_preferred_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missing_mandatory_skills: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    jd_parse_failed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    guardrail_flags: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    ai_review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="skipped")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feedback_rating: Mapped[str | None] = mapped_column(String(16), nullable=True)
    feedback_score_feel: Mapped[str | None] = mapped_column(String(24), nullable=True)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LegacyDjangoResume(Base):
    """Read existing Django-uploaded resumes until records transition to FastAPI storage."""

    __tablename__ = "job_api_resumedocument"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    file: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
