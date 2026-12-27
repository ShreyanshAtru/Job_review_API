import logging
import time

import httpx
from django.conf import settings
from django.utils.dateparse import parse_datetime
from rest_framework_simplejwt.tokens import AccessToken

logger = logging.getLogger(__name__)


class TalentApiError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class TalentApiClient:
    """Authenticated HTTP client for the resume service used by Django pages."""

    def __init__(self):
        self.base_url = settings.TALENT_API_URL.rstrip("/")
        self.timeout = settings.TALENT_API_TIMEOUT

    @staticmethod
    def _headers(user) -> dict[str, str]:
        token = AccessToken.for_user(user)
        return {"Authorization": f"Bearer {token}"}

    async def list_resumes(self, user) -> list[dict]:
        response = await self._request("GET", "/api/v1/resumes", headers=self._headers(user))
        resumes = response.json()
        for resume in resumes:
            if isinstance(resume.get("created_at"), str):
                resume["created_at"] = parse_datetime(resume["created_at"])
        return resumes

    async def upload_resume(self, user, uploaded_file) -> dict:
        uploaded_file.seek(0)
        files = {
            "file": (
                uploaded_file.name,
                uploaded_file,
                uploaded_file.content_type or "application/octet-stream",
            )
        }
        response = await self._request(
            "POST", "/api/v1/resumes", headers=self._headers(user), files=files
        )
        return response.json()

    async def retry_resume(self, user, resume_id: str) -> dict:
        response = await self._request(
            "POST",
            f"/api/v1/resumes/{resume_id}/retry",
            headers=self._headers(user),
        )
        return response.json()

    async def match_job_description(self, user, resume_id: str, job_description: str) -> dict:
        response = await self._request(
            "POST",
            "/api/v1/match",
            headers=self._headers(user),
            json={"resume_id": resume_id, "job_description": job_description, "top_k": 8},
            timeout=max(self.timeout, 60.0),
        )
        return response.json()

    async def get_resume_profile(self, user, resume_id: str) -> dict:
        response = await self._request(
            "GET",
            f"/api/v1/resumes/{resume_id}/profile",
            headers=self._headers(user),
        )
        return response.json()

    async def download_resume(self, user, resume_id: str) -> httpx.Response:
        return await self._request(
            "GET",
            f"/api/v1/resumes/{resume_id}/download",
            headers=self._headers(user),
        )

    async def _request(self, method: str, path: str, timeout: float | None = None, **kwargs) -> httpx.Response:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=timeout or self.timeout,
            ) as client:
                response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            logger.warning(
                "Talent API unreachable | method=%s path=%s duration_ms=%d error=%s",
                method,
                path,
                int((time.perf_counter() - started) * 1000),
                type(exc).__name__,
            )
            raise TalentApiError("The resume service is unavailable.") from exc
        duration_ms = int((time.perf_counter() - started) * 1000)
        if response.is_error:
            try:
                detail = response.json().get("detail", "Resume request failed.")
            except (ValueError, AttributeError):
                detail = "Resume request failed."
            logger.warning(
                "Talent API error | method=%s path=%s status=%d duration_ms=%d",
                method,
                path,
                response.status_code,
                duration_ms,
            )
            raise TalentApiError(str(detail), response.status_code)
        logger.info(
            "Talent API ok | method=%s path=%s status=%d duration_ms=%d",
            method,
            path,
            response.status_code,
            duration_ms,
        )
        return response
