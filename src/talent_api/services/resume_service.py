import asyncio
from datetime import timezone
from hashlib import sha256
from io import BytesIO
from mimetypes import guess_type
from pathlib import Path
from typing import Annotated
import uuid
import zipfile

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from talent_api.core.config import Settings, get_settings
from talent_api.db import get_session
from talent_api.persistence.models import LegacyDjangoResume, ResumeProfileVersion, ResumeRecord
from talent_api.schemas.api import ResumeSummary
from talent_api.services.storage_service import build_storage


class ResumeService:
    """Own resume-related data access and use cases."""

    def __init__(
        self,
        session: Annotated[AsyncSession, Depends(get_session)],
        settings: Annotated[Settings, Depends(get_settings)],
    ) -> None:
        self._session = session
        self._storage_dir = settings.resume_storage_dir.resolve()
        self._storage = build_storage(settings)
        self._max_upload_bytes = settings.max_upload_bytes

    async def list_for_owner(self, owner_user_id: int) -> list[ResumeSummary]:
        result = await self._session.execute(
            select(ResumeRecord)
            .where(ResumeRecord.owner_user_id == owner_user_id)
        )
        summaries = [ResumeSummary.model_validate(row) for row in result.scalars().all()]

        legacy_result = await self._session.execute(
            select(LegacyDjangoResume).where(LegacyDjangoResume.user_id == owner_user_id)
        )
        for row in legacy_result.scalars().all():
            file_path = self._safe_path(row.file)
            size_bytes = file_path.stat().st_size if file_path and file_path.is_file() else 0
            content_type = guess_type(row.original_filename)[0] or "application/octet-stream"
            summaries.append(
                ResumeSummary(
                    id=f"legacy-{row.id}",
                    display_name=row.original_filename,
                    content_type=content_type,
                    size_bytes=size_bytes,
                    status="uploaded",
                    complexity_route=None,
                    created_at=row.uploaded_at,
                    updated_at=row.uploaded_at,
                )
            )

        summaries.sort(key=lambda item: self._timestamp(item.created_at), reverse=True)
        return summaries

    async def create_for_owner(
        self, owner_user_id: int, filename: str, content: bytes
    ) -> ResumeRecord:
        safe_name = Path(filename.replace("\\", "/")).name
        suffix = Path(safe_name).suffix.lower()
        if suffix not in {".pdf", ".docx"}:
            raise ValueError("Upload a PDF or DOCX resume.")
        if not content or len(content) > self._max_upload_bytes:
            raise ValueError("The resume must be between 1 byte and 10 MB.")
        if suffix == ".pdf" and not content.startswith(b"%PDF"):
            raise ValueError("The uploaded file is not a valid PDF.")
        if suffix == ".docx":
            try:
                with zipfile.ZipFile(BytesIO(content)) as document:
                    names = set(document.namelist())
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    raise ValueError("The uploaded file is not a valid DOCX document.")
            except zipfile.BadZipFile as exc:
                raise ValueError("The uploaded file is not a valid DOCX document.") from exc

        digest = sha256(content).hexdigest()
        existing_result = await self._session.execute(
            select(ResumeRecord).where(
                ResumeRecord.owner_user_id == owner_user_id,
                ResumeRecord.sha256 == digest,
            )
        )
        existing = existing_result.scalar_one_or_none()
        if existing:
            return existing

        resume_id = uuid.uuid4()
        display_name = safe_name[:160]
        storage_key = f"resumes/{owner_user_id}/{resume_id}{suffix}"
        content_type = (
            "application/pdf"
            if suffix == ".pdf"
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        await asyncio.to_thread(self._storage.put_bytes, storage_key, content, content_type)

        record = ResumeRecord(
            id=resume_id,
            owner_user_id=owner_user_id,
            display_name=display_name,
            storage_key=storage_key,
            sha256=digest,
            content_type=content_type,
            size_bytes=len(content),
            status="queued",
        )
        self._session.add(record)
        try:
            await self._session.flush()
            await self._session.refresh(record)
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            await asyncio.to_thread(self._storage.delete, storage_key)
            duplicate_result = await self._session.execute(
                select(ResumeRecord).where(
                    ResumeRecord.owner_user_id == owner_user_id,
                    ResumeRecord.sha256 == digest,
                )
            )
            duplicate = duplicate_result.scalar_one_or_none()
            if duplicate:
                return duplicate
            raise
        except Exception:
            await self._session.rollback()
            await asyncio.to_thread(self._storage.delete, storage_key)
            raise
        return record

    async def mark_processing_queue_failed(self, resume_id: uuid.UUID) -> None:
        result = await self._session.execute(select(ResumeRecord).where(ResumeRecord.id == resume_id))
        record = result.scalar_one_or_none()
        if record:
            record.status = "failed"
            record.error_code = "queue_unavailable"
            await self._session.commit()

    async def retry_for_owner(self, owner_user_id: int, resume_id: uuid.UUID) -> ResumeRecord | None:
        result = await self._session.execute(
            select(ResumeRecord)
            .where(
                ResumeRecord.id == resume_id,
                ResumeRecord.owner_user_id == owner_user_id,
            )
            .with_for_update()
        )
        record = result.scalar_one_or_none()
        if record is None:
            return None
        if record.status not in {"failed", "ready"}:
            raise ValueError("Only completed or failed resumes can be re-parsed.")

        record.status = "queued"
        record.error_code = None
        await self._session.commit()
        await self._session.refresh(record)
        return record

    async def profile_for_owner(self, owner_user_id: int, resume_id: uuid.UUID) -> ResumeProfileVersion | None:
        result = await self._session.execute(
            select(ResumeProfileVersion)
            .join(ResumeRecord, ResumeRecord.id == ResumeProfileVersion.resume_id)
            .where(
                ResumeRecord.owner_user_id == owner_user_id,
                ResumeProfileVersion.resume_id == resume_id,
            )
            .order_by(ResumeProfileVersion.version.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def read_for_owner(self, owner_user_id: int, resume_id: str) -> tuple[bytes, str, str] | None:
        if resume_id.startswith("legacy-"):
            try:
                legacy_id = int(resume_id.removeprefix("legacy-"))
            except ValueError:
                return None
            result = await self._session.execute(
                select(LegacyDjangoResume).where(
                    LegacyDjangoResume.id == legacy_id,
                    LegacyDjangoResume.user_id == owner_user_id,
                )
            )
            legacy = result.scalar_one_or_none()
            if legacy is None:
                return None
            path = self._safe_path(legacy.file)
            if path is None or not path.is_file():
                return None
            filename = legacy.original_filename
            data = await asyncio.to_thread(path.read_bytes)
            content_type = guess_type(filename)[0] or "application/octet-stream"
            return data, filename, content_type

        try:
            parsed_id = uuid.UUID(resume_id)
        except ValueError:
            return None
        result = await self._session.execute(
            select(ResumeRecord).where(
                ResumeRecord.id == parsed_id,
                ResumeRecord.owner_user_id == owner_user_id,
            )
        )
        resume = result.scalar_one_or_none()
        if resume is None:
            return None
        try:
            data = await asyncio.to_thread(self._storage.get_bytes, resume.storage_key)
        except (FileNotFoundError, ValueError):
            return None
        content_type = resume.content_type or guess_type(resume.display_name)[0] or "application/octet-stream"
        return data, resume.display_name, content_type

    async def file_for_owner(self, owner_user_id: int, resume_id: str):
        if resume_id.startswith("legacy-"):
            try:
                legacy_id = int(resume_id.removeprefix("legacy-"))
            except ValueError:
                return None
            result = await self._session.execute(
                select(LegacyDjangoResume).where(
                    LegacyDjangoResume.id == legacy_id,
                    LegacyDjangoResume.user_id == owner_user_id,
                )
            )
            legacy = result.scalar_one_or_none()
            if legacy is None:
                return None
            path = self._safe_path(legacy.file)
            filename = legacy.original_filename
        else:
            try:
                parsed_id = uuid.UUID(resume_id)
            except ValueError:
                return None
            result = await self._session.execute(
                select(ResumeRecord).where(
                    ResumeRecord.id == parsed_id,
                    ResumeRecord.owner_user_id == owner_user_id,
                )
            )
            resume = result.scalar_one_or_none()
            if resume is None:
                return None
            path = self._safe_path(resume.storage_key)
            filename = resume.display_name

        if path is None or not path.is_file():
            return None
        content_type = guess_type(filename)[0] or "application/octet-stream"
        return path, filename, content_type

    def _safe_path(self, storage_key: str) -> Path | None:
        root = self._storage_dir.resolve()
        path = (root / storage_key).resolve()
        if path == root or root not in path.parents:
            return None
        return path

    @staticmethod
    def _timestamp(value):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
