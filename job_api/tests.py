from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from .models import Candidate, JobSeekerProfile
from .talent_api_client import TalentApiError


class CandidateStatusAPITests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="reviewer", password="test-password"
        )
        self.candidate = Candidate.objects.create(
            first_name="Ari",
            last_name="Patel",
            email_address="ari@example.com",
            mobile_number="+14155552671",
            assigned_reviewer=self.user,
        )
        self.url = f"/api/candidates/{self.candidate.pk}/status/"
        self.client = APIClient()

    def test_legacy_candidate_dashboard_redirects_to_personal_workspace(self):
        self.client.force_authenticate(self.user)

        response = self.client.get("/api/show-all-candidate/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("dashboard"))

    def test_reviewer_cannot_open_another_users_candidate(self):
        other_user = get_user_model().objects.create_user(username="another-reviewer")
        other_candidate = Candidate.objects.create(
            first_name="Sam",
            last_name="Lee",
            email_address="sam@example.com",
            mobile_number="+14155552672",
            assigned_reviewer=other_user,
        )
        self.client.force_authenticate(self.user)

        response = self.client.patch(
            f"/api/candidates/{other_candidate.pk}/status/",
            {"status": Candidate.ACC},
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "CANDIDATE_NOT_FOUND")

    def test_patch_updates_status_for_authenticated_reviewer(self):
        self.client.force_authenticate(self.user)

        response = self.client.patch(self.url, {"status": Candidate.ACC}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": self.candidate.pk, "status": Candidate.ACC})
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, Candidate.ACC)

    def test_invalid_status_returns_enum_error_and_does_not_update(self):
        self.client.force_authenticate(self.user)

        response = self.client.patch(self.url, {"status": "UNKNOWN"}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "VALIDATION_ERROR")
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, Candidate.AP)

    def test_missing_candidate_returns_enum_error(self):
        self.client.force_authenticate(self.user)

        response = self.client.patch("/api/candidates/99999/status/", {"status": Candidate.ACC}, format="json")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "CANDIDATE_NOT_FOUND")

    def test_status_update_requires_authentication(self):
        response = self.client.patch(self.url, {"status": Candidate.ACC}, format="json")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "AUTHENTICATION_REQUIRED")

    def test_get_is_not_allowed_and_does_not_update_status(self):
        self.client.force_authenticate(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.json()["code"], "METHOD_NOT_ALLOWED")
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, Candidate.AP)

    def test_candidate_detail_renders_status_patch_controls(self):
        self.client.force_authenticate(self.user)

        response = self.client.get(f"/api/candidate-info/{self.candidate.pk}/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-url="{self.url}"')
        self.assertContains(response, 'candidate-status.js')
        self.assertContains(response, 'value="ACCEPT"')
        self.assertContains(response, 'value="REJECT"')


class AccountFlowLinkTests(TestCase):
    def test_login_registration_and_reset_pages_link_to_each_other(self):
        login_response = self.client.get(reverse("login"))
        self.assertEqual(login_response.status_code, 200)
        self.assertContains(login_response, f'href="{reverse("register")}"')
        self.assertContains(login_response, f'href="{reverse("password_reset")}"')
        self.assertContains(login_response, 'href="/static/css/app.css?v=4"')

        registration_response = self.client.get(reverse("register"))
        self.assertEqual(registration_response.status_code, 200)
        self.assertContains(registration_response, f'href="{reverse("login")}"')

        reset_response = self.client.get(reverse("password_reset"))
        self.assertEqual(reset_response.status_code, 200)
        self.assertContains(reset_response, f'href="{reverse("login")}"')

    def test_registration_creates_job_seeker_and_signs_them_in_to_dashboard(self):
        response = self.client.post(
            reverse("register"),
            {
                "username": "new-reviewer",
                "email": "new-reviewer@example.com",
                "password1": "VeryComplex!Temp-0927",
                "password2": "VeryComplex!Temp-0927",
            },
        )

        self.assertRedirects(
            response,
            reverse("dashboard"),
            fetch_redirect_response=False,
        )
        user = get_user_model().objects.get(username="new-reviewer")
        self.assertFalse(user.is_staff)
        self.assertEqual(str(self.client.session["_auth_user_id"]), str(user.pk))


class JobSeekerDashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="job-seeker", email="seeker@example.com", password="test-password"
        )
        self.client.force_login(self.user)

    def tearDown(self):
        for profile in JobSeekerProfile.objects.all():
            if profile.profile_picture:
                profile.profile_picture.delete(save=False)

    def test_dashboard_shows_personal_workspace_instead_of_candidate_pipeline(self):
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "YOUR PERSONAL WORKSPACE")
        self.assertContains(response, "Resume library")
        self.assertContains(response, "Resume service unavailable")
        self.assertContains(response, 'href="/static/css/dashboard.css?v=2"')
        self.assertNotContains(response, "All candidates")

    def test_profile_route_opens_the_signed_in_users_workspace(self):
        response = self.client.get(reverse("profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Personal details")
        self.assertContains(response, "Resume library")

    def test_resume_upload_is_private_and_downloadable_only_by_owner(self):
        upload = SimpleUploadedFile(
            "my-resume.pdf", b"%PDF-1.4 sample resume content", content_type="application/pdf"
        )
        api_response = SimpleNamespace(
            content=b"%PDF-1.4 sample resume content",
            headers={
                "content-type": "application/pdf",
                "content-disposition": 'attachment; filename="my-resume.pdf"',
            },
        )
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.upload_resume = AsyncMock(return_value={})
            api_client.list_resumes = AsyncMock(return_value=[])
            api_client.download_resume = AsyncMock(return_value=api_response)
            response = self.client.post(
                reverse("dashboard"),
                {"action": "upload_resume", "file": upload},
            )
            self.assertRedirects(response, reverse("dashboard"))
            api_client.upload_resume.assert_called_once()
            self.assertEqual(api_client.upload_resume.call_args.args[0].pk, self.user.pk)

            api_client.list_resumes.return_value = [
                {
                    "id": "resume-uuid",
                    "display_name": "my-resume.pdf",
                    "created_at": "2026-12-19T12:00:00Z",
                }
            ]
            dashboard = self.client.get(reverse("dashboard"))
            self.assertContains(dashboard, "my-resume.pdf")

            download = self.client.get(reverse("resume-download", args=["resume-uuid"]))
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download["Content-Disposition"], 'attachment; filename="my-resume.pdf"')
            self.assertIn(b"sample resume content", download.content)
            self.assertEqual(api_client.download_resume.call_args.args[0].pk, self.user.pk)

    def test_dashboard_rejects_unsupported_resume_types(self):
        upload = SimpleUploadedFile("notes.txt", b"not a resume")
        response = self.client.post(reverse("dashboard"), {"action": "upload_resume", "file": upload})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload your resume as a PDF or DOCX file.")

    def test_user_can_upload_a_profile_picture(self):
        image_bytes = BytesIO()
        Image.new("RGB", (3, 3), color="#5361e8").save(image_bytes, format="PNG")
        image_upload = SimpleUploadedFile(
            "profile.jpg", image_bytes.getvalue(), content_type="image/jpeg"
        )

        response = self.client.post(
            reverse("dashboard"),
            {
                "action": "update_profile_picture",
                "first_name": "Jamie",
                "last_name": "Nguyen",
                "email": "jamie@example.com",
                "profile_picture": image_upload,
            },
        )

        self.assertRedirects(response, reverse("dashboard"))
        profile = JobSeekerProfile.objects.get(user=self.user)
        self.assertTrue(profile.profile_picture.name.startswith("profile_pictures/"))
        self.assertTrue(profile.profile_picture.name.endswith(".png"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.get_full_name(), "Jamie Nguyen")
        self.assertContains(self.client.get(reverse("dashboard")), profile.profile_picture.url)
