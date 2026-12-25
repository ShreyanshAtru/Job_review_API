"""Background resume extraction, blind-hiring redaction, and vector persistence."""

from pathlib import Path
import uuid

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from talent_api.core.config import Settings
from talent_api.persistence.models import ResumeEmbedding, ResumeProfileVersion, ResumeRecord
from talent_api.services.document_parser import extract_resume_pages, redact_pii, section_chunks, validate_docx
from talent_api.services.jina_embeddings import JinaEmbeddingClient
from talent_api.services.resume_profile_parser import parse_resume_profile
from shared.resume_status_events import ResumeStatusEventBus


class ResumeProcessingService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._status_events = ResumeStatusEventBus(settings.redis_url)

    async def process(self, resume_id: uuid.UUID) -> None:
        resume = await self._session.get(ResumeRecord, resume_id)
        if resume is None:
            return
        resume.status = "processing"
        resume.error_code = None
        await self._session.commit()
        await self._status_events.publish(resume.owner_user_id, str(resume.id), resume.status)

        try:
            file_path = self._safe_path(resume.storage_key)
            if file_path is None or not file_path.is_file():
                raise ProcessingError("resume_file_missing")
            content = file_path.read_bytes()
            suffix = Path(resume.display_name).suffix.lower()
            if suffix == ".docx" and not validate_docx(content):
                raise ProcessingError("invalid_docx")
            page_text = extract_resume_pages(content, suffix)
            identifiers = await self._known_identifiers(resume.owner_user_id)
            scrubbed_pages = {page: redact_pii(text, identifiers) for page, text in page_text.items()}
            profile = parse_resume_profile(scrubbed_pages)
            chunks = section_chunks("\n\n".join(scrubbed_pages.values()))
            if not chunks:
                raise ProcessingError("no_resume_content")
            if len(chunks) > 100:
                raise ProcessingError("resume_too_long")

            vectors = await JinaEmbeddingClient(self._settings).embed_passages(chunks)
            await self._session.execute(delete(ResumeEmbedding).where(ResumeEmbedding.resume_id == resume_id))
            self._session.add_all(
                ResumeEmbedding(
                    resume_id=resume_id,
                    chunk_index=index,
                    section=chunk.section,
                    content=chunk.text,
                    embedding_model=self._settings.jina_embedding_model,
                    embedding=vector,
                )
                for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
            )
            latest_version = await self._session.scalar(
                select(func.max(ResumeProfileVersion.version)).where(ResumeProfileVersion.resume_id == resume_id)
            )
            profile_json = profile.model_dump(mode="json")
            profile_json.pop("total_experience_months", None)
            profile_json.pop("total_experience_years", None)
            for skill in profile_json.get("skills", []):
                skill.pop("canonical_name", None)
            self._session.add(
                ResumeProfileVersion(
                    resume_id=resume_id,
                    version=(latest_version or 0) + 1,
                    schema_version=profile.schema_version,
                    profile_json=profile_json,
                    parser_version="rules-v1",
                )
            )
            resume.status = "ready"
            resume.error_code = None
            await self._session.commit()
            await self._status_events.publish(resume.owner_user_id, str(resume.id), resume.status)
        except ProcessingError as exc:
            await self._mark_failed(resume, exc.code)
        except Exception:
            await self._mark_failed(resume, "processing_failed")

    async def mark_queue_failed(self, resume_id: uuid.UUID) -> None:
        resume = await self._session.get(ResumeRecord, resume_id)
        if resume:
            await self._mark_failed(resume, "queue_unavailable")

    async def _known_identifiers(self, owner_user_id: int) -> list[str]:
        result = await self._session.execute(
            text("SELECT email, first_name, last_name, username FROM auth_user WHERE id = :user_id"),
            {"user_id": owner_user_id},
        )
        row = result.mappings().one_or_none()
        if not row:
            return []
        full_name = " ".join(part for part in (row["first_name"], row["last_name"]) if part)
        return [
            value
            for value in (row["email"], full_name, row["first_name"], row["last_name"], row["username"])
            if value and ("@" in value or len(value.strip()) >= 3)
        ]

    def _safe_path(self, storage_key: str) -> Path | None:
        root = self._settings.resume_storage_dir.resolve()
        path = (root / storage_key).resolve()
        return path if path != root and root in path.parents else None

    async def _mark_failed(self, resume: ResumeRecord, error_code: str) -> None:
        resume_id = resume.id
        await self._session.rollback()
        resume = await self._session.get(ResumeRecord, resume_id)
        if resume:
            resume.status = "failed"
            resume.error_code = error_code
            await self._session.commit()
            await self._status_events.publish(resume.owner_user_id, str(resume.id), resume.status)


class ProcessingError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
