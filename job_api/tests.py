from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Candidate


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

    def test_candidate_dashboard_only_shows_assigned_candidates(self):
        other_user = get_user_model().objects.create_user(username="another-reviewer")
        Candidate.objects.create(
            first_name="Sam",
            last_name="Lee",
            email_address="sam@example.com",
            mobile_number="+14155552672",
            assigned_reviewer=other_user,
        )
        self.client.force_authenticate(self.user)

        response = self.client.get("/api/show-all-candidate/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ari Patel")
        self.assertNotContains(response, "Sam Lee")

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
        self.assertContains(login_response, 'href="/static/css/app.css"')

        registration_response = self.client.get(reverse("register"))
        self.assertEqual(registration_response.status_code, 200)
        self.assertContains(registration_response, f'href="{reverse("login")}"')

        reset_response = self.client.get(reverse("password_reset"))
        self.assertEqual(reset_response.status_code, 200)
        self.assertContains(reset_response, f'href="{reverse("login")}"')

    def test_registration_creates_reviewer_and_signs_them_in(self):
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
            reverse("show-all-candidate"),
            fetch_redirect_response=False,
        )
        user = get_user_model().objects.get(username="new-reviewer")
        self.assertFalse(user.is_staff)
        self.assertEqual(str(self.client.session["_auth_user_id"]), str(user.pk))
