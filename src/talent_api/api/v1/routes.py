from datetime import datetime, timezone
import json
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from talent_api.core.auth import current_user_id
from talent_api.core.config import Settings, get_settings
from talent_api.db import get_session
from talent_api.persistence.models import MatchEvent
from talent_api.schemas.api import ResumeSummary
from talent_api.schemas.resume import ContactInfo
from talent_api.schemas.retrieval import (
    MatchFeedbackRequest,
    MatchFeedbackResponse,
    MatchRequest,
    MatchResponse,
    ResumeProfileResponse,
    RetrievalRequest,
    SearchResponse,
)
from talent_api.services.resume_service import ResumeService
from talent_api.services.resume_retrieval_service import ResumeRetrievalService
from talent_api.tasks.resume_processing import process_resume

router = APIRouter()


@router.get("/me", tags=["account"])
async def get_current_account(user_id: Annotated[int, Depends(current_user_id)]) -> dict[str, int]:
    """Return the authenticated Django user ID for service-boundary checks."""
    return {"user_id": user_id}


@router.get("/resumes", response_model=list[ResumeSummary], tags=["resumes"])
async def list_resumes(
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
) -> list[ResumeSummary]:
    """List only the authenticated user's current and legacy resume records."""
    return await resume_service.list_for_owner(user_id)


@router.post(
    "/resumes",
    response_model=ResumeSummary,
    status_code=status.HTTP_201_CREATED,
    tags=["resumes"],
)
async def upload_resume(
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
) -> ResumeSummary:
    content = await file.read(settings.max_upload_bytes + 1)
    await file.close()
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Resume exceeds the 10 MB upload limit.")
    try:
        record = await resume_service.create_for_owner(user_id, file.filename or "resume", content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        process_resume.delay(str(record.id))
    except Exception as exc:
        await resume_service.mark_processing_queue_failed(uuid.UUID(str(record.id)))
        raise HTTPException(status_code=503, detail="Resume processing is temporarily unavailable.") from exc
    return ResumeSummary.model_validate(record)


@router.post("/resumes/{resume_id}/retry", response_model=ResumeSummary, tags=["resumes"])
async def retry_resume(
    resume_id: uuid.UUID,
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
) -> ResumeSummary:
    try:
        record = await resume_service.retry_for_owner(user_id, resume_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="Resume not found.")
    try:
        process_resume.delay(str(record.id))
    except Exception as exc:
        await resume_service.mark_processing_queue_failed(record.id)
        raise HTTPException(status_code=503, detail="Resume processing is temporarily unavailable.") from exc
    return ResumeSummary.model_validate(record)


@router.get("/resumes/{resume_id}/profile", response_model=ResumeProfileResponse, tags=["resumes"])
async def get_resume_profile(
    resume_id: uuid.UUID,
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
) -> ResumeProfileResponse:
    version = await resume_service.profile_for_owner(user_id, resume_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Parsed resume profile not found.")
    contact = None
    if version.encrypted_contact:
        try:
            contact = ContactInfo.model_validate(json.loads(version.encrypted_contact))
        except (ValueError, TypeError):
            contact = None
    return ResumeProfileResponse(
        resume_id=version.resume_id,
        version=version.version,
        schema_version=version.schema_version,
        parser_version=version.parser_version,
        profile=version.profile_json,
        contact=contact,
    )


@router.post("/search", response_model=SearchResponse, tags=["search"])
async def search_my_resumes(
    request: RetrievalRequest,
    user_id: Annotated[int, Depends(current_user_id)],
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SearchResponse:
    try:
        return await ResumeRetrievalService(session, settings).search(user_id, request)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Resume search is temporarily unavailable.") from exc


@router.post("/match", response_model=MatchResponse, tags=["search"])
async def match_job_description(
    request: MatchRequest,
    user_id: Annotated[int, Depends(current_user_id)],
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MatchResponse:
    try:
        return await ResumeRetrievalService(session, settings).match(
            user_id,
            request.job_description,
            request.resume_id,
            request.top_k,
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Resume matching is temporarily unavailable.") from exc


@router.post("/match/feedback", response_model=MatchFeedbackResponse, tags=["search"])
async def submit_match_feedback(
    request: MatchFeedbackRequest,
    user_id: Annotated[int, Depends(current_user_id)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MatchFeedbackResponse:
    """Record user feedback on their own MatchEvent only."""
    event = (
        await session.execute(
            select(MatchEvent).where(
                MatchEvent.id == request.match_event_id,
                MatchEvent.owner_user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail="Match event not found.")
    now = datetime.now(timezone.utc)
    event.feedback_rating = request.rating
    event.feedback_score_feel = request.score_feel
    event.feedback_at = now
    await session.commit()
    return MatchFeedbackResponse(
        match_event_id=event.id,
        rating=request.rating,
        score_feel=request.score_feel,
        feedback_at=now.isoformat(),
    )


@router.get("/resumes/{resume_id}/download", tags=["resumes"])
async def download_resume(
    resume_id: str,
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
) -> Response:
    resume_file = await resume_service.read_for_owner(user_id, resume_id)
    if resume_file is None:
        raise HTTPException(status_code=404, detail="Resume not found.")
    data, filename, content_type = resume_file
    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )
