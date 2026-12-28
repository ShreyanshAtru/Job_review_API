from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from docx import Document
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from .comparison import build_comparison_review
from .models import Candidate, JobSeekerProfile
from .tailored_resume import build_tailored_resume_docx
from .talent_api_client import TalentApiError
from .views import _build_review_token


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
        self.assertContains(response, 'href="/static/css/dashboard.css?v=4"')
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


class TailorWorkspaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="tailor-user", email="tailor@example.com", password="test-password"
        )
        self.other_user = get_user_model().objects.create_user(
            username="other-tailor-user", email="other@example.com", password="test-password"
        )
        self.client.force_login(self.user)
        self.resume_id = "11111111-1111-1111-1111-111111111111"
        self.ready_resumes = [
            {"id": self.resume_id, "display_name": "resume.pdf", "status": "ready"}
        ]
        self.profile = {
            "professional_summary": "Backend engineer.",
            "skills": [{"raw_name": "Python", "canonical_name": "Python"}],
            "experience": [],
            "education": [],
            "projects": [],
        }

    def test_step_rail_highlights_one_active_step_at_a_time(self):
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)

            initial = self.client.get(reverse("tailor-workspace"))
            self.assertEqual(initial.status_code, 200)
            self.assertContains(initial, "tailor-shell")
            self.assertContains(initial, "My Documents")
            self.assertEqual(initial.content.decode().count("doc-card is-active"), 0)

            preselected = self.client.get(
                f'{reverse("tailor-workspace")}?resume={self.resume_id}'
            )
            self.assertEqual(preselected.status_code, 200)
            self.assertEqual(preselected.content.decode().count("doc-card is-active"), 1)
            self.assertContains(preselected, 'tailor-workspace.js?v=3')

    def test_extract_preview_preserves_job_url_and_keeps_step_two_current(self):
        job_url = "https://example.com/jobs/backend"
        extracted_text = "We are hiring a Python backend engineer with PostgreSQL and Kubernetes experience. " * 2
        with (
            patch("job_api.views.TalentApiClient") as api_client_class,
            patch(
                "job_api.views.extract_job_description",
                new=AsyncMock(return_value=("Backend Engineer", extracted_text)),
            ),
        ):
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)

            response = self.client.post(
                reverse("tailor-workspace"),
                {"action": "extract", "resume_id": self.resume_id, "job_url": job_url},
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'name="job_url" value="{job_url}"')
        self.assertContains(response, "Review extracted job description")
        self.assertEqual(response.content.decode().count("doc-card is-active"), 1)

    def test_export_allows_only_signed_review_skills_and_rejects_bad_tokens(self):
        valid_token = _build_review_token(self.user.pk, self.resume_id, ["Kubernetes"])
        other_user_token = _build_review_token(
            self.other_user.pk, self.resume_id, ["Kubernetes"]
        )
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)
            api_client.get_resume_profile = AsyncMock(return_value={"profile": self.profile})

            response = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "export",
                    "resume_id": self.resume_id,
                    "review_token": valid_token,
                    "prioritized_skills": ["Python"],
                    "confirmed_skills": ["kubernetes", "FabricatedSkill", "Kubernetes"],
                },
            )
            self.assertEqual(response.status_code, 200)
            document = Document(BytesIO(response.content))
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
            self.assertIn("Kubernetes", text)
            self.assertNotIn("FabricatedSkill", text)
            self.assertEqual(text.count("Kubernetes"), 1)

            missing = self.client.post(
                reverse("tailor-workspace"),
                {"action": "export", "resume_id": self.resume_id, "confirmed_skills": ["Fake"]},
            )
            self.assertEqual(missing.status_code, 400)

            wrong_user = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "export",
                    "resume_id": self.resume_id,
                    "review_token": other_user_token,
                    "confirmed_skills": ["Kubernetes"],
                },
            )
            self.assertEqual(wrong_user.status_code, 400)

    def test_analyze_shows_good_to_stay_needs_update_and_docx_preview(self):
        job_text = "We need a Python backend engineer skilled in FastAPI, Docker, and PostgreSQL for our platform."
        rich_profile = {
            "professional_summary": "Backend engineer building APIs.",
            "skills": [
                {"raw_name": "HTML", "canonical_name": "HTML"},
                {"raw_name": "Python", "canonical_name": "Python"},
                {"raw_name": "PostgreSQL", "canonical_name": "PostgreSQL"},
            ],
            "experience": [],
            "education": [],
            "projects": [],
        }
        match_result = {
            "results": [
                {
                    "resume_id": self.resume_id,
                    "display_name": "resume.pdf",
                    "relevance": 0.82,
                    "matched_skills": ["PostgreSQL", "Python"],
                    "skills_to_review": ["Docker", "FastAPI"],
                    "evidence": [
                        {
                            "resume_id": self.resume_id,
                            "display_name": "resume.pdf",
                            "section": "experience",
                            "chunk_index": 0,
                            "content": "Built Python and PostgreSQL services.",
                            "relevance": 0.82,
                        }
                    ],
                }
            ]
        }
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)
            api_client.match_job_description = AsyncMock(return_value=match_result)
            api_client.get_resume_profile = AsyncMock(return_value={"profile": rich_profile})

            response = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "analyze",
                    "input_mode": "text",
                    "resume_id": self.resume_id,
                    "job_title": "Backend Engineer",
                    "job_description": job_text,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "GOOD TO STAY")
        self.assertContains(response, "NEEDS UPDATE")
        self.assertContains(response, "Reorder skills list")
        self.assertContains(response, "Highlight matched skills in summary")
        self.assertContains(response, 'data-tab-btn="preview"')
        self.assertContains(response, "data-gauge-needle")
        self.assertContains(response, reverse("resume-profile-review", args=[self.resume_id]))

    def test_profile_review_page_renders_extracted_data_and_checks_ownership(self):
        profile = {
            "professional_summary": "Python backend engineer.",
            "skills": [
                {
                    "raw_name": "Python",
                    "canonical_name": "Python",
                    "evidence": [{"source_page": 1, "evidence_quote": "Skills: Python"}],
                }
            ],
            "experience": [
                {
                    "title": "Software Engineer",
                    "employer": "Acme",
                    "start_date_text": "Jan 2022",
                    "is_current": True,
                    "achievements": ["Built REST APIs with FastAPI."],
                    "evidence": [{"source_page": 1, "evidence_quote": "Software Engineer | Acme"}],
                }
            ],
            "education": [],
            "projects": [],
        }
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)
            api_client.get_resume_profile = AsyncMock(
                return_value={
                    "resume_id": self.resume_id,
                    "version": 1,
                    "schema_version": "1.0",
                    "parser_version": "rules-v1",
                    "profile": profile,
                }
            )
            ok_response = self.client.get(reverse("resume-profile-review", args=[self.resume_id]))
            missing_response = self.client.get(
                reverse("resume-profile-review", args=["22222222-2222-2222-2222-222222222222"])
            )

        self.assertEqual(ok_response.status_code, 200)
        self.assertContains(ok_response, "EXTRACTED RESUME DATA")
        self.assertContains(ok_response, "rules-v1")
        self.assertContains(ok_response, "Built REST APIs with FastAPI.")
        self.assertContains(ok_response, "p. 1")
        self.assertEqual(missing_response.status_code, 404)

    def test_docx_export_deduplicates_legacy_experience_summary(self):
        legacy_profile = {
            "professional_summary": "Backend engineer.",
            "skills": [
                {"raw_name": "HTML", "canonical_name": "HTML"},
                {"raw_name": "Python", "canonical_name": "Python"},
            ],
            "experience": [
                {
                    "title": "Backend Engineer",
                    "employer": "Acme",
                    "start_date_text": "Jan 2022",
                    "is_current": True,
                    "summary": "Built FastAPI APIs. Cut latency by 40%.",
                    "achievements": ["Built FastAPI APIs.", "Cut latency by 40%."],
                }
            ],
            "education": [],
            "projects": [],
        }
        docx_bytes = build_tailored_resume_docx(
            legacy_profile,
            "Jamie Nguyen",
            "jamie@example.com",
            ["Python"],
            ["Docker"],
            job_title="Senior Backend Engineer",
        )
        document = Document(BytesIO(docx_bytes))
        full_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        self.assertEqual(full_text.count("Built FastAPI APIs."), 1)
        self.assertEqual(full_text.count("Cut latency by 40%."), 1)
        self.assertIn("Senior Backend Engineer", full_text)
        self.assertTrue(full_text.index("Python") < full_text.index("HTML"))
        self.assertIn("Docker", full_text)

    def test_comparison_review_flags_only_actual_gaps(self):
        review = build_comparison_review(
            {
                "professional_summary": "Experienced in Python and PostgreSQL.",
                "skills": [
                    {"raw_name": "Python", "canonical_name": "Python"},
                    {"raw_name": "PostgreSQL", "canonical_name": "PostgreSQL"},
                ],
                "experience": [{"title": "Engineer"}],
                "education": [{"institution": "State University"}],
            },
            {
                "matched_skills": ["Python", "PostgreSQL"],
                "skills_to_review": [],
                "evidence": [{"section": "experience", "content": "Built APIs"}],
            },
        )
        self.assertEqual(review["summary_status"], "good")
        self.assertFalse(review["skills_reorder_needed"])
        self.assertFalse(review["has_profile_gaps"])
        self.assertEqual(review["needs_update_count"], 0)

    def test_analyze_renders_ai_review_and_export_applies_summary_only_when_checked(self):
        job_text = "Hiring a Python backend engineer with FastAPI, PostgreSQL, and Kubernetes experience."
        match_result = {
            "results": [
                {
                    "resume_id": self.resume_id,
                    "display_name": "resume.pdf",
                    "relevance": 0.9,
                    "matched_skills": ["PostgreSQL", "Python"],
                    "skills_to_review": ["Kubernetes"],
                    "evidence": [],
                    "ai_review_status": "ok",
                    "ai_review": {
                        "model": "qwen/qwen4-max",
                        "overall_summary": "Solid backend fit; orchestration not mentioned.",
                        "good_to_stay": [
                            {
                                "area": "API development",
                                "detail": "Strong FastAPI and PostgreSQL evidence.",
                                "resume_evidence": "Built FastAPI APIs",
                            }
                        ],
                        "suggested_updates": [
                            {
                                "section": "summary",
                                "priority": "high",
                                "current_text": "Backend engineer.",
                                "proposed_text": "Backend engineer specializing in Python and PostgreSQL.",
                                "reason": "Surfaces matched skills up front.",
                                "needs_user_confirmation": False,
                            }
                        ],
                        "missing_requirements": [
                            {
                                "requirement": "Kubernetes",
                                "importance": "preferred",
                                "note": "Not found in this resume.",
                            }
                        ],
                    },
                }
            ]
        }
        with patch("job_api.views.TalentApiClient") as api_client_class:
            api_client = api_client_class.return_value
            api_client.list_resumes = AsyncMock(return_value=self.ready_resumes)
            api_client.match_job_description = AsyncMock(return_value=match_result)
            api_client.get_resume_profile = AsyncMock(return_value={"profile": self.profile})

            analyze = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "analyze",
                    "input_mode": "text",
                    "resume_id": self.resume_id,
                    "job_description": job_text,
                },
            )
            self.assertEqual(analyze.status_code, 200)
            self.assertContains(analyze, "qwen/qwen4-max")
            self.assertContains(analyze, "Solid backend fit; orchestration not mentioned.")
            self.assertContains(analyze, "API development")
            self.assertContains(analyze, "Apply this edited summary to downloaded DOCX")
            self.assertContains(analyze, "Kubernetes")

            token = _build_review_token(self.user.pk, self.resume_id, ["Kubernetes"])
            unchecked = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "export",
                    "resume_id": self.resume_id,
                    "review_token": token,
                    "custom_summary": "Updated summary text.",
                },
            )
            unchecked_text = "\n".join(p.text for p in Document(BytesIO(unchecked.content)).paragraphs)
            self.assertIn("Backend engineer.", unchecked_text)
            self.assertNotIn("Updated summary text.", unchecked_text)

            checked = self.client.post(
                reverse("tailor-workspace"),
                {
                    "action": "export",
                    "resume_id": self.resume_id,
                    "review_token": token,
                    "apply_summary": "1",
                    "custom_summary": "Updated summary text.",
                },
            )
            checked_text = "\n".join(p.text for p in Document(BytesIO(checked.content)).paragraphs)
            self.assertIn("Updated summary text.", checked_text)

    def test_tailored_docx_cleans_legacy_skill_prefixes_and_duplicate_education(self):
        legacy_profile = {
            "professional_summary": "Backend engineer.",
            "skills": [
                {"raw_name": "Languages: Python", "canonical_name": "Languages: Python"},
                {"raw_name": "Frameworks: Django", "canonical_name": "Frameworks: Django"},
            ],
            "experience": [],
            "education": [
                {"institution": "Example University", "degree": "B.Tech"},
                {
                    "institution": "Example University",
                    "degree": "B.Tech",
                    "start_date_text": "Aug 2018",
                    "end_date_text": "2022",
                },
            ],
            "projects": [],
        }
        docx_bytes = build_tailored_resume_docx(
            legacy_profile, "Shreyansh Jain", "test@example.com", ["Python"], []
        )
        document = Document(BytesIO(docx_bytes))
        para_text = "\n".join(p.text for p in document.paragraphs)
        table_text = "\n".join(
            cell.text for table in document.tables for row in table.rows for cell in row.cells
        )
        self.assertIn("Languages: Python", para_text)
        self.assertIn("Frameworks: Django", para_text)
        self.assertEqual(table_text.count("Example University"), 1)
        self.assertIn("Aug 2018", table_text)

    def test_classic_docx_includes_contact_header_tables_and_categorized_skills(self):
        profile = {
            "professional_summary": "Backend engineer with 4 years of experience.",
            "skills": [
                {"raw_name": "Python", "category": "Languages", "canonical_name": "Python"},
                {"raw_name": "JavaScript", "category": "Languages", "canonical_name": "JavaScript"},
                {"raw_name": "FastAPI", "category": "Frameworks", "canonical_name": "FastAPI"},
            ],
            "experience": [
                {
                    "title": "Backend Developer",
                    "employer": "Remedo.io",
                    "location": "Noida, India",
                    "start_date_text": "Feb 2026",
                    "end_date_text": "Oct 2026",
                    "achievements": ["Built Kafka pipelines."],
                }
            ],
            "projects": [
                {
                    "name": "Snipcast",
                    "subtitle": "Video repurposing app",
                    "achievements": ["Built FastAPI + FFmpeg pipeline."],
                    "url": "https://github.com/example/Snipcast",
                }
            ],
            "education": [
                {
                    "degree": "Bachelor of Technology",
                    "institution": "Rajasthan Technical University",
                    "start_date_text": "Aug 2018",
                    "end_date_text": "2022",
                }
            ],
        }
        contact = {
            "full_name": "Shreyansh Jain",
            "headline": "Backend Software Engineer | Python | AWS",
            "location": "Kota, Rajasthan, India",
            "email": "candidate@example.com",
            "phone": "+91-9876543210",
            "linkedin_url": "https://linkedin.com/in/example",
            "github_url": "https://github.com/example",
        }
        docx_bytes = build_tailored_resume_docx(
            profile, "Fallback Name", "fallback@example.com", ["FastAPI"], ["Docker"], contact=contact
        )
        document = Document(BytesIO(docx_bytes))
        para_text = "\n".join(p.text for p in document.paragraphs)
        table_text = "\n".join(
            cell.text for table in document.tables for row in table.rows for cell in row.cells
        )
        self.assertIn("Shreyansh Jain", para_text)
        self.assertIn("Kota, Rajasthan, India | candidate@example.com | +91-9876543210", para_text)
        self.assertIn("Languages: Python, JavaScript", para_text)
        self.assertIn("Additional: Docker", para_text)
        self.assertIn("Backend Developer — Remedo.io", table_text)
        self.assertIn("Noida, India", table_text)
        self.assertIn("Rajasthan Technical University", table_text)
