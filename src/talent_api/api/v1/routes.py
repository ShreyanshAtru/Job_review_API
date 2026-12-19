from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from starlette.responses import FileResponse

from talent_api.core.auth import current_user_id
from talent_api.core.config import Settings, get_settings
from talent_api.schemas.api import ResumeSummary
from talent_api.services.resume_service import ResumeService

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
    return ResumeSummary.model_validate(record)


@router.get("/resumes/{resume_id}/download", tags=["resumes"])
async def download_resume(
    resume_id: str,
    user_id: Annotated[int, Depends(current_user_id)],
    resume_service: Annotated[ResumeService, Depends(ResumeService)],
) -> FileResponse:
    resume_file = await resume_service.file_for_owner(user_id, resume_id)
    if resume_file is None:
        raise HTTPException(status_code=404, detail="Resume not found.")
    path, filename, content_type = resume_file
    return FileResponse(path, filename=filename, media_type=content_type)
