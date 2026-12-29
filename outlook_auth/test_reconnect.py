"""
Outlook Mail: Sign in / Reconnect signs in the mailbox whose button was clicked, the callback saves the token on
that same mailbox, Microsoft's sign-in errors are shown in plain words, and one mailbox always stays primary.
All calls to Microsoft are mocked.
"""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.apps import apps
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from base.integration_ui import mailbox_card
from employee.models import Employee
from horilla.isolated_testcase import IsolatedTestCase
from outlook_auth.models import AzureApi
from outlook_auth.views import friendly_signin_error

PASSWORD = "123qwe"
REVOKED = (
    "invalid_grant: AADSTS50173: The provided grant has expired due to it being revoked, a fresh auth token is "
    "needed. The user might have changed or reset their password."
)


def make_mailbox(company, email, **extra):
    return AzureApi.objects.create(
        outlook_client_id=f"client-{email}",
        outlook_client_secret="secret",
        outlook_tenant_id="tenant",
        outlook_email=email,
        outlook_display_name=email.split("@")[0],
        outlook_redirect_uri="https://hrms.example.com/outlook/callback/",
        company=company,
        **extra,
    )


class SignedInAdmin(IsolatedTestCase):
    def setUp(self):
        from base.models import Company

        employee = Employee.objects.create(employee_first_name="Admin", email="ol-admin@gmail.com", phone="9999999999")
        self.user = employee.employee_user_id
        self.user.is_new_employee = False
        self.user.is_superuser = True
        self.user.is_staff = True
        self.user.set_password(PASSWORD)
        self.user.save()
        self.client = Client()
        self.client.force_login(self.user)
        self.company = Company.objects.create(company="Acme", address="a", country="c", state="s", city="c", zip="1")
        self.primary = make_mailbox(self.company, "hr@acme.com", is_primary=True)
        self.other = make_mailbox(self.company, "jobs@acme.com")

    def texts(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]


class ReconnectTests(SignedInAdmin):
    def test_each_card_signs_in_its_own_mailbox(self):
        response = self.client.get(reverse("outlook_view_records"))
        self.assertContains(response, f"{reverse('outlook_login')}?account={self.other.pk}")

    def test_reconnect_starts_the_sign_in_for_the_clicked_mailbox_not_the_primary_one(self):
        response = self.client.get(f"{reverse('outlook_login')}?account={self.other.pk}")
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(query["client_id"], [self.other.outlook_client_id])
        self.other.refresh_from_db()
        self.primary.refresh_from_db()
        self.assertEqual(query["state"], [self.other.oauth_state])
        self.assertIsNone(self.primary.oauth_state)

    def test_without_an_account_it_still_uses_the_primary_mailbox(self):
        response = self.client.get(reverse("outlook_login"))
        query = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(query["client_id"], [self.primary.outlook_client_id])

    def test_the_callback_saves_the_token_on_the_mailbox_the_sign_in_was_for(self):
        self.other.oauth_state = "state-for-jobs"
        self.other.reauth_required = True
        self.other.last_error = REVOKED
        self.other.save()
        token = {"access_token": "new", "refresh_token": "r", "expires_in": 3600}
        with patch("outlook_auth.views.OAuth2Session.fetch_token", return_value=token):
            response = self.client.get(reverse("outlook_callback"), {"code": "c", "state": "state-for-jobs"})
        self.assertRedirects(response, reverse("outlook_view_records"), fetch_redirect_response=False)
        self.other.refresh_from_db()
        self.primary.refresh_from_db()
        self.assertEqual(self.other.token["access_token"], "new")
        self.assertFalse(self.other.reauth_required)
        self.assertEqual(self.other.last_error, "")
        self.assertIsNone(self.other.oauth_state)  # a used state cannot be replayed
        self.assertEqual(self.primary.token, {})
        self.assertIn("jobs@acme.com is connected.", self.texts(response))

    def test_an_unknown_state_changes_nothing(self):
        with patch("outlook_auth.views.OAuth2Session.fetch_token") as fetch:
            response = self.client.get(reverse("outlook_callback"), {"code": "c", "state": "made-up"})
        fetch.assert_not_called()
        self.assertRedirects(response, reverse("outlook_view_records"), fetch_redirect_response=False)
        self.assertIn("could not be matched to a mailbox", " ".join(self.texts(response)))

    def test_a_cancelled_sign_in_is_reported_and_keeps_the_old_token(self):
        self.other.oauth_state = "s1"
        self.other.token = {"access_token": "old"}
        self.other.save()
        with patch("outlook_auth.views.OAuth2Session.fetch_token") as fetch:
            response = self.client.get(
                reverse("outlook_callback"),
                {"error": "access_denied", "error_description": "AADSTS65004: User declined to consent.", "state": "s1"},
            )
        fetch.assert_not_called()
        self.other.refresh_from_db()
        self.assertEqual(self.other.token, {"access_token": "old"})
        self.assertIn("not completed", " ".join(self.texts(response)))

    def test_a_failed_sign_in_goes_back_to_the_outlook_page_in_plain_words(self):
        self.other.oauth_state = "s2"
        self.other.save()
        error = Exception("(invalid_client) AADSTS7000222: The provided client secret keys are expired.")
        with patch("outlook_auth.views.OAuth2Session.fetch_token", side_effect=error):
            response = self.client.get(reverse("outlook_callback"), {"code": "c", "state": "s2"})
        self.assertRedirects(response, reverse("outlook_view_records"), fetch_redirect_response=False)
        self.assertIn("client secret", " ".join(self.texts(response)))


class PlainErrorTests(SignedInAdmin):
    def test_a_changed_password_is_explained(self):
        text = friendly_signin_error(REVOKED)
        self.assertIn("password was changed or reset", text)
        self.assertIn("Reconnect", text)

    def test_other_known_codes(self):
        self.assertIn("multi-factor", friendly_signin_error("interaction_required: AADSTS50076: ..."))
        self.assertIn("not used for a long time", friendly_signin_error("invalid_grant: AADSTS700082: expired"))
        self.assertIn("Redirect URI", friendly_signin_error("AADSTS50011: The redirect URI ... does not match"))

    def test_an_unknown_error_is_shown_as_it_is(self):
        self.assertEqual(friendly_signin_error("HTTP 502: Bad gateway"), "HTTP 502: Bad gateway")

    def test_the_card_shows_plain_words_and_keeps_microsofts_answer_for_the_tooltip(self):
        self.other.token = {"access_token": "old", "refresh_token": "r"}
        self.other.reauth_required = True
        self.other.last_error = REVOKED
        self.other.save()
        response = self.client.get(reverse("outlook_view_records"))
        self.assertContains(response, "password was changed or reset")
        self.assertContains(response, "Microsoft said: invalid_grant: AADSTS50173")

    def test_a_connected_mailbox_shows_no_old_error(self):
        self.other.last_error = REVOKED
        card = mailbox_card(
            self.other, display_name="x", email="x", company=None, user=self.user, perm_prefix="outlook_auth",
            model_label="outlook_auth.AzureApi", login_url="/l", refresh_url="/r", edit_url="/e",
            describe_error=friendly_signin_error,
        )
        self.assertNotEqual(card["status"], "ok")  # no token yet, so the error is still relevant
        self.other.token = {"access_token": "a", "refresh_token": "r", "expires_in": 3600}
        self.other.save()
        from django.utils import timezone

        self.other.last_refreshed = timezone.now()
        card = mailbox_card(
            self.other, display_name="x", email="x", company=None, user=self.user, perm_prefix="outlook_auth",
            model_label="outlook_auth.AzureApi", login_url="/l", refresh_url="/r", edit_url="/e",
            describe_error=friendly_signin_error,
        )
        self.assertEqual(card["note"], "")


class PrimaryMailboxTests(SignedInAdmin):
    def test_unticking_primary_on_the_only_mailbox_keeps_it_primary(self):
        self.other.delete()
        self.primary.is_primary = False
        self.primary.save()
        self.primary.refresh_from_db()
        self.assertTrue(self.primary.is_primary)

    def test_ticking_another_mailbox_moves_primary(self):
        self.other.is_primary = True
        self.other.save()
        self.primary.refresh_from_db()
        self.assertFalse(self.primary.is_primary)
        self.assertEqual(AzureApi.objects.filter(is_primary=True).count(), 1)

    def test_editing_a_secondary_mailbox_leaves_the_primary_alone(self):
        self.other.outlook_display_name = "Jobs"
        self.other.save()
        self.other.refresh_from_db()
        self.primary.refresh_from_db()
        self.assertFalse(self.other.is_primary)
        self.assertTrue(self.primary.is_primary)

    def test_the_migration_repairs_a_database_with_no_primary_mailbox(self):
        from importlib import import_module

        AzureApi.objects.update(is_primary=False)
        migration = import_module("outlook_auth.migrations.0008_ensure_a_primary_mailbox")
        migration.ensure_a_primary_mailbox(apps, None)
        self.assertEqual(list(AzureApi.objects.filter(is_primary=True)), [self.primary])
