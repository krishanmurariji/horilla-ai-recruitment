"""
entra_id/tests.py

Microsoft is never called: the Graph calls are replaced by fakes. Covers the matching rules, the running
marker and timing of the automatic sync, the Graph client (paging, retries, error sentences), the settings
page and its permissions, and Sign in with Microsoft (signed test tokens).
"""

import time
import uuid
from datetime import timedelta
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from employee.models import Employee, EmployeeWorkInformation
from entra_id import graph, signin, sync
from entra_id.models import EntraConfig, EntraSyncRun, EntraUserLink
from horilla.isolated_testcase import IsolatedTestCase

PASSWORD = "123qwe"
TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def make_employee(first_name, email, work_email=None, new_employee=False):
    employee = Employee.objects.create(employee_first_name=first_name, email=email, phone="9999999999")
    user = employee.employee_user_id
    user.is_new_employee = new_employee
    user.set_password(PASSWORD)
    user.save()
    if work_email is not None:
        EmployeeWorkInformation.objects.entire().filter(employee_id=employee).update(email=work_email)
    return Employee.objects.entire().get(pk=employee.pk)


def grant(employee, *codenames):
    employee.employee_user_id.user_permissions.add(
        *Permission.objects.filter(content_type__app_label="entra_id", codename__in=codenames)
    )


def work_email(employee):
    return EmployeeWorkInformation.objects.entire().get(employee_id=employee).email


def ms_user(object_id, upn, others=(), mail=None, enabled=True, name=""):
    return {
        "id": object_id,
        "userPrincipalName": upn,
        "mail": mail,
        "otherMails": list(others),
        "accountEnabled": enabled,
        "displayName": name,
    }


def configure(**extra):
    config = EntraConfig.current()
    config.tenant_id, config.client_id, config.client_secret = TENANT, CLIENT, "s3cret"
    for key, value in extra.items():
        setattr(config, key, value)
    config.save()
    return config


# ---------------------------------------------------------------------------
# Matching rules (no database writes)
# ---------------------------------------------------------------------------


def emp(name, personal, work="", link=None):
    return {"name": name, "personal": personal, "work": work, "link": link}


class PlanTests(IsolatedTestCase):
    def test_fills_an_empty_work_email_from_other_emails_ignoring_case(self):
        result = sync.plan([ms_user("o1", "Gulshan@Co.onmicrosoft.com", ["GULSHAN@gmail.com"])], {1: emp("Gulshan", "gulshan@gmail.com")})
        self.assertEqual(result["updates"], {1: "gulshan@co.onmicrosoft.com"})
        self.assertEqual(result["links"][1]["id"], "o1")

    def test_mail_wins_over_the_sign_in_name(self):
        result = sync.plan([ms_user("o1", "g@co.onmicrosoft.com", ["g@gmail.com"], mail="g@company.in")], {1: emp("G", "g@gmail.com")})
        self.assertEqual(result["updates"], {1: "g@company.in"})

    def test_an_equal_work_email_is_left_alone(self):
        result = sync.plan([ms_user("o1", "g@co.in", ["g@gmail.com"])], {1: emp("G", "g@gmail.com", work="g@co.in")})
        self.assertEqual(result["updates"], {})
        self.assertEqual(result["already_set"], 1)

    def test_a_different_work_email_is_never_overwritten(self):
        result = sync.plan([ms_user("o1", "new@co.in", ["g@gmail.com"])], {1: emp("G", "g@gmail.com", work="old@co.in")})
        self.assertEqual(result["updates"], {})
        self.assertEqual(result["different"], [{"employee": "G", "work_email": "old@co.in", "microsoft": "new@co.in"}])

    def test_accounts_without_a_match_are_reported(self):
        result = sync.plan(
            [ms_user("o1", "admin@co.in"), ms_user("o2", "x@co.in", ["nobody@gmail.com"])], {1: emp("G", "g@gmail.com")}
        )
        self.assertEqual(len(result["not_matched"]), 2)
        self.assertEqual(result["updates"], {})

    def test_one_personal_email_on_two_employees_is_a_conflict(self):
        result = sync.plan([ms_user("o1", "g@co.in", ["g@gmail.com"])], {1: emp("A", "g@gmail.com"), 2: emp("B", "g@gmail.com")})
        self.assertEqual(result["updates"], {})
        self.assertEqual(len(result["conflicts"]), 1)

    def test_two_accounts_for_one_employee_is_a_conflict(self):
        result = sync.plan(
            [ms_user("o1", "a@co.in", ["g@gmail.com"]), ms_user("o2", "b@co.in", ["g@gmail.com"])], {1: emp("G", "g@gmail.com")}
        )
        self.assertEqual(result["updates"], {})
        self.assertEqual(len(result["conflicts"]), 2)

    def test_an_address_already_someone_elses_work_email_is_a_conflict(self):
        result = sync.plan(
            [ms_user("o1", "g@co.in", ["g@gmail.com"])], {1: emp("G", "g@gmail.com"), 2: emp("Other", "o@gmail.com", work="g@co.in")}
        )
        self.assertEqual(result["updates"], {})
        self.assertIn("Other", result["conflicts"][0]["reason"])

    def test_an_employee_who_already_has_the_address_as_work_email_is_linked(self):
        people = {1: emp("G", "g@gmail.com", work="g@co.in"), 2: emp("H", "h@co.in", work="h@co.in")}
        accounts = [ms_user("o1", "G@co.in"), ms_user("o2", "h@co.in", ["unknown@gmail.com"]), ms_user("o3", "x@co.in")]
        result = sync.plan(accounts, people)
        self.assertEqual({emp_id: a["id"] for emp_id, a in result["links"].items()}, {1: "o1", 2: "o2"})
        self.assertEqual((result["updates"], result["already_set"]), ({}, 2))
        self.assertEqual([n["account"] for n in result["not_matched"]], ["x@co.in"])

    def test_a_work_email_match_is_never_guessed(self):
        two = {1: emp("A", "a@gmail.com", work="s@co.in"), 2: emp("B", "b@gmail.com", work="s@co.in")}
        result = sync.plan([ms_user("o1", "s@co.in")], two)
        self.assertEqual((result["links"], len(result["conflicts"])), ({}, 1))
        # Other emails win; the account with the same address is reported
        one = {1: emp("A", "a@gmail.com", work="a@co.in")}
        result = sync.plan([ms_user("o1", "a@co.in"), ms_user("o2", "new@co.in", ["a@gmail.com"])], one)
        self.assertEqual((result["links"][1]["id"], len(result["conflicts"])), ("o2", 1))

    def test_a_linked_account_keeps_its_employee_and_beats_other_emails(self):
        employees = {1: emp("G", "changed@gmail.com", link="o1"), 2: emp("H", "h@gmail.com")}
        result = sync.plan(
            [ms_user("o1", "g@co.in"), ms_user("o9", "h2@co.in", ["changed@gmail.com"])], employees
        )
        self.assertEqual(result["updates"], {1: "g@co.in"})
        self.assertIn("already linked", result["conflicts"][0]["reason"])

    def test_accounts_without_id_or_address_are_ignored(self):
        result = sync.plan([{"id": "", "userPrincipalName": "x@co.in"}, {"id": "o1"}], {})
        self.assertEqual(result["microsoft_users"], 0)


# ---------------------------------------------------------------------------
# A whole run, the running marker and the timing
# ---------------------------------------------------------------------------


class RunTests(IsolatedTestCase):
    def setUp(self):
        configure()
        self.gulshan = make_employee("Gulshan", "gulshan@gmail.com")
        self.priya = make_employee("Priya", "priya@gmail.com", work_email="priya@old.in")

    def _run(self, users, **kwargs):
        with mock.patch.object(graph, "iter_users", return_value=iter(users)):
            return sync.run(**kwargs)

    def test_a_run_fills_in_the_work_email_and_links_the_account(self):
        record = self._run(
            [ms_user("o1", "gulshan@co.in", ["gulshan@gmail.com"]), ms_user("o2", "priya@co.in", ["priya@gmail.com"])]
        )
        self.assertEqual(record.status, EntraSyncRun.SUCCESS)
        self.assertEqual((record.updated, record.different, record.microsoft_users), (1, 1, 2))
        self.assertEqual(work_email(self.gulshan), "gulshan@co.in")
        self.assertEqual(work_email(self.priya), "priya@old.in")  # never overwritten
        self.assertEqual(EntraUserLink.objects.get(object_id="o1").employee, self.gulshan)
        config = EntraConfig.current()
        self.assertIsNone(config.sync_started_at)
        self.assertIsNotNone(config.last_success_at)

    def test_running_again_changes_nothing(self):
        users = [ms_user("o1", "gulshan@co.in", ["gulshan@gmail.com"])]
        self._run(users)
        record = self._run(users)
        self.assertEqual((record.updated, record.already_set), (0, 1))
        self.assertEqual(EntraUserLink.objects.count(), 1)

    def test_links_of_accounts_gone_from_microsoft_are_removed(self):
        self._run([ms_user("o1", "gulshan@co.in", ["gulshan@gmail.com"])])
        self._run([])
        self.assertFalse(EntraUserLink.objects.exists())

    def test_a_recreated_account_takes_over_the_link(self):
        self._run([ms_user("o1", "gulshan@co.in", ["gulshan@gmail.com"])])
        self._run([ms_user("o2", "gulshan@co.in", ["gulshan@gmail.com"])])
        self.assertEqual(EntraUserLink.objects.get(employee=self.gulshan).object_id, "o2")

    def test_a_failure_is_recorded_and_admins_are_told_once(self):
        admin = make_employee("Admin", "admin@gmail.com")
        grant(admin, "change_entraconfig")
        with mock.patch.object(graph, "iter_users", side_effect=graph.EntraError("The client secret has expired.")):
            with mock.patch.object(sync, "_notify_admins") as notify:
                first = sync.run(EntraSyncRun.AUTO)
                second = sync.run(EntraSyncRun.AUTO)
        self.assertEqual((first.status, second.status), (EntraSyncRun.FAILED, EntraSyncRun.FAILED))
        self.assertEqual(notify.call_count, 1)
        config = EntraConfig.current()
        self.assertEqual(config.last_status, "failed")
        self.assertIn("expired", config.last_message)
        self.assertIsNone(config.sync_started_at)
        # a success clears the streak, so the next failure is reported again
        self._run([])
        self.assertFalse(EntraConfig.current().failure_notified)

    def test_an_unexpected_error_never_leaves_the_marker_behind(self):
        with mock.patch.object(graph, "iter_users", side_effect=RuntimeError("boom")):
            record = sync.run()
        self.assertEqual(record.status, EntraSyncRun.FAILED)
        self.assertIsNone(EntraConfig.current().sync_started_at)

    def test_only_one_sync_runs_at_a_time(self):
        self.assertTrue(sync.claim())
        self.assertFalse(sync.claim())
        self.assertIsNone(self._run([]))
        sync.release()
        self.assertIsNotNone(self._run([]))

    def test_a_stale_marker_is_taken_over(self):
        EntraConfig.objects.filter(pk=1).update(sync_started_at=timezone.now() - timedelta(hours=1))
        self.assertTrue(sync.claim())

    def test_the_automatic_sync_is_due_after_the_configured_hours(self):
        now = timezone.now()
        config = configure(sync_every_hours=3, last_attempt_at=None)
        self.assertTrue(sync.is_due(config, now))
        config.last_attempt_at = now - timedelta(hours=2)
        self.assertFalse(sync.is_due(config, now))
        config.last_attempt_at = now - timedelta(hours=3, minutes=1)
        self.assertTrue(sync.is_due(config, now))
        config.auto_sync = False
        self.assertFalse(sync.is_due(config, now))

    def test_tick_runs_when_due_and_not_otherwise(self):
        configure(last_attempt_at=timezone.now())
        with mock.patch.object(sync, "run") as run:
            sync.tick.__wrapped__()  # without with_db_cleanup, which would close the test's connection
            run.assert_not_called()
            EntraConfig.objects.filter(pk=1).update(last_attempt_at=timezone.now() - timedelta(hours=4))
            sync.tick.__wrapped__()
            run.assert_called_once_with(EntraSyncRun.AUTO)

    def test_history_keeps_the_newest_100_runs(self):
        EntraSyncRun.objects.bulk_create([EntraSyncRun(status=EntraSyncRun.SUCCESS) for _ in range(105)])
        self._run([])
        self.assertEqual(EntraSyncRun.objects.count(), 100)


# ---------------------------------------------------------------------------
# The Graph client
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = text
        self.reason = "reason"

    def json(self):
        if self._payload is None:
            raise ValueError
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


TOKEN = FakeResponse(200, {"access_token": "tok", "expires_in": 3600})


class GraphTests(IsolatedTestCase):
    def setUp(self):
        cache.clear()
        self.config = configure()

    def test_users_are_read_page_by_page(self):
        session = FakeSession(
            [
                TOKEN,
                FakeResponse(200, {"value": [{"id": "1"}], "@odata.nextLink": "https://graph/next"}),
                FakeResponse(200, {"value": [{"id": "2"}]}),
            ]
        )
        self.assertEqual([u["id"] for u in graph.iter_users(self.config, session)], ["1", "2"])
        self.assertIn("otherMails", session.calls[1][1])
        self.assertEqual(session.calls[2][1], "https://graph/next")

    def test_too_many_requests_is_retried_after_microsofts_wait(self):
        session = FakeSession([TOKEN, FakeResponse(429, {}, {"Retry-After": "2"}), FakeResponse(200, {"value": []})])
        with mock.patch.object(graph.time, "sleep") as sleep:
            self.assertEqual(list(graph.iter_users(self.config, session)), [])
        sleep.assert_called_once_with(2)

    def test_a_missing_permission_gives_a_sentence_to_act_on(self):
        denied = FakeResponse(403, {"error": {"code": "Authorization_RequestDenied"}})
        session = FakeSession([TOKEN, denied, TOKEN, denied])  # tried once more on a fresh token
        with self.assertRaisesMessage(graph.EntraError, "User.Read.All"):
            list(graph.iter_users(self.config, session))

    def test_a_wrong_secret_is_explained(self):
        session = FakeSession([FakeResponse(401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided."})])
        with self.assertRaisesMessage(graph.EntraError, "secret is wrong"):
            graph.app_token(self.config, session)

    def test_the_token_is_cached(self):
        session = FakeSession([TOKEN])
        self.assertEqual(graph.app_token(self.config, session), "tok")
        self.assertEqual(graph.app_token(self.config, session), "tok")
        self.assertEqual(len(session.calls), 1)

    def test_nothing_is_called_without_keys(self):
        config = EntraConfig.current()
        config.client_secret = ""
        with self.assertRaises(graph.EntraError):
            graph.app_token(config, FakeSession([]))


# ---------------------------------------------------------------------------
# Settings page and permissions
# ---------------------------------------------------------------------------


@override_settings(ENTRA_SYNC_IN_BACKGROUND=False)
class SettingsPageTests(IsolatedTestCase):
    def setUp(self):
        self.person = make_employee("Hr", "hr@gmail.com")
        self.client = Client()
        self.client.login(username=self.person.employee_user_id.username, password=PASSWORD)

    def assertDenied(self, response, text):
        """A missing permission redirects (full page) or shows the no-permission message; never the content."""
        self.assertNotIn(text, response.content.decode())

    def test_the_page_needs_its_permission(self):
        self.assertDenied(self.client.get(reverse("entra-settings")), "Connect to Microsoft")
        grant(self.person, "view_entraconfig")
        response = self.client.get(reverse("entra-settings"))
        self.assertContains(response, "Connect to Microsoft")
        self.assertNotContains(response, 'name="connection-client_secret"')  # no change permission: no form
        self.assertNotContains(response, reverse("entra-sync-now"))  # no Sync now button

    def test_saving_the_connection_keeps_a_blank_secret_and_tests_it(self):
        grant(self.person, "view_entraconfig", "change_entraconfig")
        configure()
        data = {"section": "connection", "connection-tenant_id": TENANT.upper(), "connection-client_id": CLIENT, "connection-client_secret": ""}
        with mock.patch.object(graph, "test_connection", return_value={"users": 7, "more": False, "with_other_emails": 7}) as tested:
            response = self.client.post(reverse("entra-settings"), data)
        self.assertEqual(response.status_code, 302)
        tested.assert_called_once()
        config = EntraConfig.current()
        self.assertEqual((config.client_secret, config.tenant_id, config.connection_ok), ("s3cret", TENANT, True))
        self.assertContains(self.client.get(reverse("entra-settings")), "7 users")

    def test_a_failed_connection_shows_in_the_header_and_step(self):
        grant(self.person, "view_entraconfig", "change_entraconfig")
        data = {"section": "connection", "connection-tenant_id": TENANT, "connection-client_id": CLIENT, "connection-client_secret": "x"}
        with mock.patch.object(graph, "test_connection", side_effect=graph.EntraError("The client secret is wrong.")):
            self.client.post(reverse("entra-settings"), data)
        response = self.client.get(reverse("entra-settings"))
        self.assertContains(response, "Connection failed")
        self.assertContains(response, "The client secret is wrong.")

    def test_bad_ids_and_a_missing_secret_are_refused(self):
        grant(self.person, "view_entraconfig", "change_entraconfig")
        data = {"section": "connection", "connection-tenant_id": "contoso.com", "connection-client_id": CLIENT, "connection-client_secret": ""}
        response = self.client.post(reverse("entra-settings"), data)
        self.assertContains(response, "should look like")
        self.assertContains(response, "needed to connect")
        self.assertEqual(EntraConfig.current().tenant_id, "")

    def test_sync_settings_save_on_their_own(self):
        grant(self.person, "view_entraconfig", "change_entraconfig")
        configure()
        response = self.client.post(reverse("entra-settings"), {"section": "sync", "sync-sync_every_hours": "6"})
        self.assertEqual(response.status_code, 302)
        config = EntraConfig.current()
        self.assertEqual((config.auto_sync, config.sync_every_hours, config.client_secret), (False, 6, "s3cret"))
        self.client.post(reverse("entra-settings"), {"section": "sync", "sync-auto_sync": "on", "sync-sync_every_hours": "48"})
        self.assertEqual(EntraConfig.current().sync_every_hours, 6)  # not one of the choices

    def test_switching_on_without_keys_is_refused(self):
        grant(self.person, "view_entraconfig", "change_entraconfig")
        response = self.client.post(reverse("entra-settings"), {"section": "signin", "signin-signin_enabled": "on"})
        self.assertContains(response, "Available when Entra ID is connected.")
        self.assertFalse(EntraConfig.current().signin_enabled)

    def test_saving_needs_the_change_permission(self):
        grant(self.person, "view_entraconfig")
        configure()
        response = self.client.post(reverse("entra-settings"), {"section": "signin", "signin-signin_enabled": "on"})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(EntraConfig.current().signin_enabled)

    def test_sync_now_needs_its_permission_and_runs(self):
        configure()
        self.assertNotEqual(self.client.post(reverse("entra-sync-now")).status_code, 200)
        grant(self.person, "run_entra_sync")
        new = make_employee("New", "new@gmail.com")
        with mock.patch.object(graph, "iter_users", return_value=iter([ms_user("o1", "new@co.in", ["new@gmail.com"])])):
            response = self.client.post(reverse("entra-sync-now"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "Work Email filled in")
        self.assertEqual(work_email(new), "new@co.in")
        self.assertEqual(EntraSyncRun.objects.get().started_by, self.person.employee_user_id)
        self.assertTrue(EntraConfig.current().connection_ok)

    def test_a_sync_failing_at_microsoft_marks_the_connection_failed(self):
        configure()
        with mock.patch.object(graph, "iter_users", side_effect=graph.EntraError("The client secret has expired.")):
            with mock.patch.object(sync, "_notify_admins"):
                sync.run()
        config = EntraConfig.current()
        self.assertEqual((config.connection_ok, config.connection_message), (False, "The client secret has expired."))

    def test_sync_now_while_running_says_so(self):
        configure()
        grant(self.person, "run_entra_sync")
        sync.claim()
        with mock.patch.object(sync, "run") as run:
            response = self.client.post(reverse("entra-sync-now"), HTTP_HX_REQUEST="true")
        run.assert_not_called()
        self.assertContains(response, "already running")

    def test_test_connection_needs_its_permission(self):
        configure()
        with mock.patch.object(graph, "test_connection", return_value={"users": 42, "more": False, "with_other_emails": 40}) as tested:
            self.client.post(reverse("entra-test-connection"))
            tested.assert_not_called()
            grant(self.person, "test_entra_connection")
            self.assertEqual(self.client.post(reverse("entra-test-connection")).status_code, 302)
        config = EntraConfig.current()
        self.assertEqual(
            (config.connection_ok, config.connection_message),
            (True, "HRMS can read your directory: 42 users. 40 have Other emails."),
        )
        with mock.patch.object(graph, "test_connection", side_effect=graph.EntraError("Nope.")):
            self.client.post(reverse("entra-test-connection"))
        self.assertEqual(EntraConfig.current().connection_message, "Nope.")

    def test_run_details_need_the_history_permission(self):
        run = EntraSyncRun.objects.create(status=EntraSyncRun.SUCCESS, details={"updated": [{"employee": "Zed", "work_email": "z@co.in"}]})
        self.assertDenied(self.client.get(reverse("entra-sync-run", args=[run.pk])), "Zed")
        grant(self.person, "view_entrasyncrun")
        self.assertContains(self.client.get(reverse("entra-sync-run", args=[run.pk])), "Zed")


# ---------------------------------------------------------------------------
# Sign in with Microsoft
# ---------------------------------------------------------------------------

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJwks:
    def get_signing_key_from_jwt(self, _token):
        return mock.Mock(key=KEY.public_key())


def id_token(nonce, oid="oid-1", name="gulshan@co.in", tenant=TENANT, audience=CLIENT, key=KEY):
    now = int(time.time())
    claims = {
        "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
        "aud": audience,
        "tid": tenant,
        "oid": oid,
        "preferred_username": name,
        "nonce": nonce,
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
    }
    return jwt.encode(claims, key, algorithm="RS256")


class SignInTests(IsolatedTestCase):
    def setUp(self):
        configure(signin_enabled=True)
        self.gulshan = make_employee("Gulshan", "gulshan@gmail.com", work_email="gulshan@co.in", new_employee=True)
        self.client = Client()
        patcher = mock.patch.object(signin, "_jwks", return_value=FakeJwks())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _start(self, next_url=None):
        url = reverse("entra-signin") + (f"?next={next_url}" if next_url else "")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/authorize?"))
        return self.client.session[signin.SESSION_KEY]

    def _callback(self, token, state):
        reply = FakeResponse(200, {"id_token": token})
        with mock.patch.object(graph, "request", return_value=reply):
            return self.client.get(reverse("entra-callback"), {"code": "abc", "state": state})

    def _signed_in(self):
        return "_auth_user_id" in self.client.session

    def test_the_login_page_shows_the_button_only_when_switched_on(self):
        self.assertContains(self.client.get(reverse("login")), "Sign in with Microsoft")
        EntraConfig.objects.filter(pk=1).update(signin_enabled=False)
        self.assertNotContains(self.client.get(reverse("login")), "Sign in with Microsoft")

    def test_sign_in_by_work_email_links_the_account_and_skips_otp_and_password_change(self):
        pending = self._start(next_url="/employee/employee-view/")
        response = self._callback(id_token(pending["nonce"]), pending["state"])
        self.assertTrue(self._signed_in())
        self.assertEqual(response["Location"], "/employee/employee-view/")
        self.assertTrue(self.client.session["otp_code_verified"])
        self.assertEqual(EntraUserLink.objects.get(object_id="oid-1").employee, self.gulshan)
        # a new employee is normally sent to set an HRMS password; not after a Microsoft sign-in
        self.assertNotEqual(self.client.get("/", follow=False).get("Location", ""), "/change-password/")

    def test_sign_in_by_the_syncs_link(self):
        other = make_employee("Linked", "linked@gmail.com")
        EntraUserLink.objects.create(employee=other, object_id="oid-9", user_principal_name="x@co.in")
        pending = self._start()
        self._callback(id_token(pending["nonce"], oid="oid-9", name="whatever@co.in"), pending["state"])
        self.assertEqual(int(self.client.session["_auth_user_id"]), other.employee_user_id.pk)

    def test_an_unknown_microsoft_account_is_refused(self):
        pending = self._start()
        response = self._callback(id_token(pending["nonce"], oid="oid-x", name="stranger@co.in"), pending["state"])
        self.assertFalse(self._signed_in())
        self.assertEqual(response["Location"], reverse("login"))
        self.assertFalse(EntraUserLink.objects.exists())

    def test_a_wrong_state_is_refused(self):
        pending = self._start()
        self._callback(id_token(pending["nonce"]), "not-the-state")
        self.assertFalse(self._signed_in())

    def test_a_state_works_once(self):
        pending = self._start()
        self._callback(id_token(pending["nonce"]), pending["state"])
        self.client.logout()
        self._callback(id_token(pending["nonce"]), pending["state"])
        self.assertFalse(self._signed_in())

    def test_a_wrong_nonce_is_refused(self):
        pending = self._start()
        self._callback(id_token("other-nonce"), pending["state"])
        self.assertFalse(self._signed_in())

    def test_a_token_for_another_app_or_tenant_is_refused(self):
        pending = self._start()
        self._callback(id_token(pending["nonce"], audience=str(uuid.uuid4())), pending["state"])
        self.assertFalse(self._signed_in())
        pending = self._start()
        self._callback(id_token(pending["nonce"], tenant=str(uuid.uuid4())), pending["state"])
        self.assertFalse(self._signed_in())

    def test_a_token_signed_by_someone_else_is_refused(self):
        pending = self._start()
        forged = id_token(pending["nonce"], key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
        self._callback(forged, pending["state"])
        self.assertFalse(self._signed_in())

    def test_an_archived_employee_is_refused(self):
        Employee.objects.entire().filter(pk=self.gulshan.pk).update(is_active=False)
        pending = self._start()
        self._callback(id_token(pending["nonce"]), pending["state"])
        self.assertFalse(self._signed_in())

    def test_switched_off_means_no_microsoft_sign_in(self):
        EntraConfig.objects.filter(pk=1).update(signin_enabled=False)
        self.assertEqual(self.client.get(reverse("entra-signin"))["Location"], reverse("login"))
        self.assertEqual(self.client.get(reverse("entra-callback"))["Location"], reverse("login"))

    def test_an_outside_next_address_is_ignored(self):
        pending = self._start(next_url="https://evil.example/")
        response = self._callback(id_token(pending["nonce"]), pending["state"])
        self.assertEqual(response["Location"], "/")

    def test_cancelling_at_microsoft_is_explained(self):
        self._start()
        response = self.client.get(reverse("entra-callback"), {"error": "access_denied", "state": "x"}, follow=True)
        self.assertContains(response, "cancelled")


# ---------------------------------------------------------------------------
# Wrong set-ups: missing or late permission, a stale token, Test and sync agreeing, the page staying in step
# ---------------------------------------------------------------------------


def app_jwt(*roles):
    """An app-only token as Microsoft shapes it; only its roles claim is read (for explanations)."""
    return jwt.encode({"roles": list(roles)} if roles else {"aud": "graph"}, "k" * 32, algorithm="HS256")


def token_reply(*roles):
    return FakeResponse(200, {"access_token": app_jwt(*roles), "expires_in": 3600})


DENIED = FakeResponse(403, {"error": {"code": "Authorization_RequestDenied", "message": "Insufficient privileges"}})
USERS = FakeResponse(200, {"value": [ms_user("o1", "a@co.in", ["a@gmail.com"]), ms_user("o2", "b@co.in")]})


class WrongSetupTests(IsolatedTestCase):
    def setUp(self):
        cache.clear()
        self.config = configure()

    def test_the_roles_in_a_token_are_read(self):
        self.assertEqual(graph.token_roles(app_jwt("User.Read.All", "Mail.Send")), ["Mail.Send", "User.Read.All"])
        self.assertEqual(graph.token_roles(app_jwt()), [])
        self.assertIsNone(graph.token_roles("not-a-jwt"))

    def test_no_consent_yet_is_explained(self):
        session = FakeSession([token_reply(), DENIED, token_reply(), DENIED])
        with self.assertRaisesMessage(graph.EntraError, "has not given this Azure application any application permission"):
            list(graph.iter_users(self.config, session))

    def test_the_wrong_permission_is_named(self):
        session = FakeSession([token_reply("User.ReadBasic.All"), DENIED, token_reply("User.ReadBasic.All"), DENIED])
        with self.assertRaisesMessage(graph.EntraError, "has User.ReadBasic.All but not User.Read.All"):
            list(graph.iter_users(self.config, session))

    def test_a_consent_that_is_still_applying_says_to_wait(self):
        session = FakeSession([token_reply("User.Read.All"), DENIED, token_reply("User.Read.All"), DENIED])
        with self.assertRaisesMessage(graph.EntraError, "up to 10 minutes"):
            list(graph.iter_users(self.config, session))

    def test_a_token_from_before_the_consent_is_replaced_and_the_sync_works(self):
        # the first automatic sync ran before admin consent and cached a token without the permission
        cache.set(graph._token_cache_key(self.config), app_jwt(), 3000)
        session = FakeSession([DENIED, token_reply("User.Read.All"), USERS])
        self.assertEqual([user["id"] for user in graph.iter_users(self.config, session)], ["o1", "o2"])
        self.assertEqual(graph.token_roles(cache.get(graph._token_cache_key(self.config))), ["User.Read.All"])

    def test_the_test_makes_the_same_read_as_the_sync_and_counts_other_emails(self):
        session = FakeSession([token_reply("User.Read.All"), USERS])
        with mock.patch.object(graph.requests, "Session", return_value=session):
            result = graph.test_connection(self.config)
        self.assertEqual(result, {"users": 2, "more": False, "with_other_emails": 1})
        self.assertEqual(session.calls[1][1], graph.USERS_URL)

    def test_the_test_fails_when_the_token_cannot_read_other_emails_even_if_graph_lists_users(self):
        session = FakeSession([token_reply("User.ReadBasic.All"), USERS])
        with mock.patch.object(graph.requests, "Session", return_value=session):
            with self.assertRaisesMessage(graph.EntraError, "not User.Read.All"):
                graph.test_connection(self.config)

    def test_new_secret_and_app_errors_are_explained(self):
        for code, words in (("7000218", "secret is missing"), ("7000112", "disabled"), ("700025", "public client")):
            payload = {"error": "invalid_client", "error_description": f"AADSTS{code}: something."}
            self.assertIn(words, graph.describe_login_error(payload))


class ConnectionMessageTests(IsolatedTestCase):
    def test_counts_and_other_emails(self):
        from entra_id.views import connection_message

        self.assertEqual(
            connection_message({"users": 2, "more": False, "with_other_emails": 1}),
            "HRMS can read your directory: 2 users. 1 has Other emails.",
        )
        self.assertEqual(
            connection_message({"users": 1, "more": False, "with_other_emails": 1}),
            "HRMS can read your directory: 1 user. 1 has Other emails.",
        )
        self.assertIn("more than 999", connection_message({"users": 999, "more": True, "with_other_emails": 5}))

    def test_nobody_with_other_emails_is_a_warning(self):
        from entra_id.views import connection_message

        self.assertIn("can't match new employees", connection_message({"users": 3, "more": False, "with_other_emails": 0}))


@override_settings(ENTRA_SYNC_IN_BACKGROUND=False)
class PageStaysInStepTests(IsolatedTestCase):
    def setUp(self):
        self.person = make_employee("Hr", "hr2@gmail.com")
        grant(self.person, "view_entraconfig", "change_entraconfig", "run_entra_sync", "view_entrasyncrun", "test_entra_connection")
        self.client = Client()
        self.client.login(username=self.person.employee_user_id.username, password=PASSWORD)

    def test_before_connecting_the_form_takes_the_whole_row_and_there_is_no_sync_panel(self):
        response = self.client.get(reverse("entra-settings"))
        self.assertContains(response, 'class="ex-cards is-wide" id="ez-cards"')
        self.assertNotContains(response, 'id="ex-status"')
        self.assertContains(response, "Not connected")

    def test_a_good_sync_after_a_failed_one_also_fixes_the_header_and_connection_line(self):
        configure(connection_ok=False, connection_message="The Azure application may not read users.", last_status="failed")
        page = self.client.get(reverse("entra-settings"))
        self.assertContains(page, "Connection failed")
        new = make_employee("New", "new2@gmail.com")
        with mock.patch.object(graph, "iter_users", return_value=iter([ms_user("o1", "new2@co.in", ["new2@gmail.com"])])):
            response = self.client.post(reverse("entra-sync-now"), HTTP_HX_REQUEST="true")
        body = response.content.decode()
        self.assertIn('id="ez-hero-pill" hx-swap-oob="outerHTML"', body)
        self.assertIn('id="ez-conn-alert" hx-swap-oob="outerHTML"', body)
        pill = body.split('id="ez-hero-pill"')[1].split('id="ez-conn-alert"')[0]
        self.assertIn(">Connected<", pill)
        self.assertNotIn("failed", pill)
        self.assertEqual(work_email(new), "new2@co.in")

    def test_the_status_reload_carries_the_header_too(self):
        configure(connection_ok=True, last_status="success")
        body = self.client.get(reverse("entra-sync-status"), HTTP_HX_REQUEST="true").content.decode()
        self.assertIn('hx-swap-oob="outerHTML"', body)

    def test_sync_now_cannot_be_clicked_twice_while_it_is_sent(self):
        configure(connection_ok=True)
        self.assertContains(self.client.get(reverse("entra-settings")), 'hx-disabled-elt="find button"')

    def test_a_sync_that_matched_nobody_says_what_to_check(self):
        configure(connection_ok=True)
        with mock.patch.object(graph, "iter_users", return_value=iter([ms_user("o9", "x@co.in")])):
            response = self.client.post(reverse("entra-sync-now"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "No Microsoft account matched an employee")

    def test_a_failed_sync_followed_by_a_passing_test_says_to_sync_again(self):
        configure(connection_ok=True)
        with mock.patch.object(graph, "iter_users", side_effect=graph.EntraError("Nope.")):
            with mock.patch.object(sync, "_notify_admins"):
                sync.run()
        EntraConfig.objects.filter(pk=1).update(connection_ok=True, connection_message="HRMS can read your directory: 2 users.")
        self.assertContains(self.client.get(reverse("entra-settings")), "Test connection passes now")
