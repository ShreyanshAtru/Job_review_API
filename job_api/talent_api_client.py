import httpx
from django.conf import settings
from django.utils.dateparse import parse_datetime
from rest_framework_simplejwt.tokens import AccessToken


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

    def list_resumes(self, user) -> list[dict]:
        response = self._request("GET", "/api/v1/resumes", headers=self._headers(user))
        resumes = response.json()
        for resume in resumes:
            if isinstance(resume.get("created_at"), str):
                resume["created_at"] = parse_datetime(resume["created_at"])
        return resumes

    def upload_resume(self, user, uploaded_file) -> dict:
        uploaded_file.seek(0)
        files = {
            "file": (
                uploaded_file.name,
                uploaded_file,
                uploaded_file.content_type or "application/octet-stream",
            )
        }
        response = self._request(
            "POST", "/api/v1/resumes", headers=self._headers(user), files=files
        )
        return response.json()

    def retry_resume(self, user, resume_id: str) -> dict:
        response = self._request(
            "POST",
            f"/api/v1/resumes/{resume_id}/retry",
            headers=self._headers(user),
        )
        return response.json()

    def download_resume(self, user, resume_id: str) -> httpx.Response:
        return self._request(
            "GET",
            f"/api/v1/resumes/{resume_id}/download",
            headers=self._headers(user),
        )

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
                response = client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise TalentApiError("The resume service is unavailable.") from exc
        if response.is_error:
            try:
                detail = response.json().get("detail", "Resume request failed.")
            except (ValueError, AttributeError):
                detail = "Resume request failed."
            raise TalentApiError(str(detail), response.status_code)
        return response
