"""Background resume extraction, blind-hiring redaction, and vector persistence."""

import asyncio
import json
import logging
from pathlib import Path
import time
import uuid

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from talent_api.core.config import Settings
from talent_api.persistence.models import ResumeEmbedding, ResumeProfileVersion, ResumeRecord
from talent_api.services.document_parser import (
    extract_contact_info,
    extract_resume_links,
    extract_resume_pages,
    redact_pii,
    section_chunks,
    validate_docx,
)
from talent_api.services.jina_embeddings import JinaEmbeddingClient
from talent_api.services.llm_resume_parser import parse_resume_with_llm_or_fallback
from talent_api.services.storage_service import build_storage
from shared.resume_status_events import ResumeStatusEventBus

logger = logging.getLogger(__name__)


class ResumeProcessingService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._storage = build_storage(settings)
        self._status_events = ResumeStatusEventBus(settings.redis_url)

    async def process(self, resume_id: uuid.UUID) -> None:
        started = time.perf_counter()
        resume = await self._session.get(ResumeRecord, resume_id)
        if resume is None:
            logger.warning("Resume processing skipped | resume_id=%s reason=not_found", resume_id)
            return
        logger.info("Resume processing start | resume_id=%s owner_user_id=%s", resume.id, resume.owner_user_id)
        resume.status = "processing"
        resume.error_code = None
        await self._session.commit()
        await self._status_events.publish(resume.owner_user_id, str(resume.id), resume.status)

        try:
            try:
                content = await asyncio.to_thread(self._storage.get_bytes, resume.storage_key)
            except (FileNotFoundError, ValueError) as exc:
                raise ProcessingError("resume_file_missing") from exc
            suffix = Path(resume.display_name).suffix.lower()
            if suffix == ".docx" and not validate_docx(content):
                raise ProcessingError("invalid_docx")
            page_text = extract_resume_pages(content, suffix)
            pdf_links = extract_resume_links(content, suffix)
            local_contact = extract_contact_info(page_text, pdf_links)
            identifiers = await self._known_identifiers(resume.owner_user_id)
            for key in ("full_name", "email", "phone"):
                val = local_contact.get(key)
                if val and ("@" in val or len(val.strip()) >= 3):
                    identifiers.append(val)
            scrubbed_pages = {page: redact_pii(text, identifiers) for page, text in page_text.items()}
            llm_pages = page_text if self._settings.llm_extract_personal_details else scrubbed_pages
            profile, llm_contact, parser_version = await parse_resume_with_llm_or_fallback(
                llm_pages,
                self._settings,
                known_links=pdf_links,
                fallback_pages=scrubbed_pages,
            )
            # Merge LLM-extracted personal_details with local header/link extraction fallback.
            private_contact = dict(local_contact)
            if llm_contact is not None:
                for key, val in llm_contact.model_dump().items():
                    if val:
                        private_contact[key] = val
                extra_ids = [
                    private_contact.get(k)
                    for k in ("full_name", "email", "phone")
                    if private_contact.get(k) and ("@" in str(private_contact.get(k)) or len(str(private_contact.get(k)).strip()) >= 3)
                ]
                if extra_ids:
                    scrubbed_pages = {page: redact_pii(text, [*identifiers, *extra_ids]) for page, text in page_text.items()}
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
            encrypted_contact = (
                json.dumps(private_contact, ensure_ascii=False)
                if any(private_contact.values())
                else None
            )
            self._session.add(
                ResumeProfileVersion(
                    resume_id=resume_id,
                    version=(latest_version or 0) + 1,
                    schema_version=profile.schema_version,
                    profile_json=profile_json,
                    encrypted_contact=encrypted_contact,
                    parser_version=parser_version,
                )
            )
            resume.status = "ready"
            resume.error_code = None
            await self._session.commit()
            await self._status_events.publish(resume.owner_user_id, str(resume.id), resume.status)
            logger.info(
                "Resume processing ready | resume_id=%s pages=%d chunks=%d skills=%d experience=%d education=%d projects=%d parser=%s contact_fields=%d duration_ms=%d",
                resume.id,
                len(scrubbed_pages),
                len(chunks),
                len(profile.skills),
                len(profile.experience),
                len(profile.education),
                len(profile.projects),
                parser_version,
                sum(1 for v in private_contact.values() if v),
                int((time.perf_counter() - started) * 1000),
            )
        except ProcessingError as exc:
            logger.warning(
                "Resume processing failed | resume_id=%s error_code=%s duration_ms=%d",
                resume_id,
                exc.code,
                int((time.perf_counter() - started) * 1000),
            )
            await self._mark_failed(resume, exc.code)
        except Exception:
            logger.exception(
                "Resume processing failed unexpectedly | resume_id=%s duration_ms=%d",
                resume_id,
                int((time.perf_counter() - started) * 1000),
            )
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
