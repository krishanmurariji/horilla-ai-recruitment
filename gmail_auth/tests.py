"""
Gmail Mail: Sign in / Reconnect signs in the mailbox whose button was clicked, the callback saves the token on
that same mailbox, and one mailbox always stays primary. All calls to Google are mocked.
"""

from unittest.mock import MagicMock, patch

from django.test import Client
from django.urls import reverse

from employee.models import Employee
from gmail_auth.models import GoogleApi
from horilla.isolated_testcase import IsolatedTestCase

PASSWORD = "123qwe"


def make_mailbox(company, email, **extra):
    return GoogleApi.objects.create(
        google_client_id=f"client-{email}",
        google_client_secret="secret",
        google_project_id="project",
        google_email=email,
        google_display_name=email.split("@")[0],
        google_redirect_uri="https://hrms.example.com/gmail/callback/",
        company=company,
        **extra,
    )


def fake_flow(state="st"):
    flow = MagicMock()
    flow.authorization_url.return_value = ("https://accounts.google.com/o/oauth2/auth?x=1", state)
    flow.code_verifier = "verifier"
    flow.credentials = MagicMock(
        token="new", refresh_token="r", token_uri="https://oauth2.googleapis.com/token",
        client_id="c", client_secret="s", scopes=["gmail.readonly"], expiry=None,
    )
    return flow


class GmailReconnectTests(IsolatedTestCase):
    def setUp(self):
        from base.models import Company

        employee = Employee.objects.create(employee_first_name="Admin", email="gm-admin@gmail.com", phone="9999999999")
        user = employee.employee_user_id
        user.is_new_employee = False
        user.is_superuser = True
        user.is_staff = True
        user.set_password(PASSWORD)
        user.save()
        self.client = Client()
        self.client.force_login(user)
        company = Company.objects.create(company="Acme", address="a", country="c", state="s", city="c", zip="1")
        self.primary = make_mailbox(company, "hr@acme.com", is_primary=True)
        self.other = make_mailbox(company, "jobs@acme.com")

    def test_each_card_signs_in_its_own_mailbox(self):
        response = self.client.get(reverse("gmail_view_records"))
        self.assertContains(response, f"{reverse('gmail_login')}?account={self.other.pk}")

    def test_sign_in_starts_for_the_clicked_mailbox(self):
        with patch("gmail_auth.views.Flow.from_client_config", return_value=fake_flow("st-jobs")) as build:
            response = self.client.get(f"{reverse('gmail_login')}?account={self.other.pk}")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(build.call_args.args[0]["web"]["client_id"], self.other.google_client_id)
        self.other.refresh_from_db()
        self.primary.refresh_from_db()
        self.assertEqual(self.other.oauth_state, "st-jobs")
        self.assertIsNone(self.primary.oauth_state)

    def test_the_callback_saves_the_token_on_the_mailbox_the_sign_in_was_for(self):
        self.other.oauth_state = "st-jobs"
        self.other.save()
        with patch("gmail_auth.views.Flow.from_client_config", return_value=fake_flow()):
            response = self.client.get(reverse("gmail_callback"), {"code": "c", "state": "st-jobs"})
        self.assertRedirects(response, reverse("gmail_view_records"), fetch_redirect_response=False)
        self.other.refresh_from_db()
        self.primary.refresh_from_db()
        self.assertEqual(self.other.token["token"], "new")
        self.assertIsNone(self.other.oauth_state)
        self.assertEqual(self.primary.token, {})

    def test_an_unknown_state_changes_nothing(self):
        with patch("gmail_auth.views.Flow.from_client_config") as build:
            response = self.client.get(reverse("gmail_callback"), {"code": "c", "state": "made-up"})
        build.assert_not_called()
        self.assertRedirects(response, reverse("gmail_view_records"), fetch_redirect_response=False)

    def test_a_failed_sign_in_is_reported_instead_of_crashing(self):
        self.other.oauth_state = "s"
        self.other.save()
        flow = fake_flow()
        flow.fetch_token.side_effect = Exception("invalid_grant")
        with patch("gmail_auth.views.Flow.from_client_config", return_value=flow):
            response = self.client.get(reverse("gmail_callback"), {"code": "c", "state": "s"})
        self.assertRedirects(response, reverse("gmail_view_records"), fetch_redirect_response=False)

    def test_unticking_primary_on_the_only_mailbox_keeps_it_primary(self):
        self.other.delete()
        self.primary.is_primary = False
        self.primary.save()
        self.primary.refresh_from_db()
        self.assertTrue(self.primary.is_primary)
