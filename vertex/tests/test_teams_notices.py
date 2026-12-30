"""
vertex/tests/test_teams_notices.py

Vertex notices in Microsoft Teams (vertex/teams_notices.py). Microsoft is played by ``FakeMicrosoft``, which checks each
call against what its documentation asks for; nothing here talks to the real one.
"""

import io
import json
import zipfile
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from django.core import mail
from django.core.cache import cache
from django.db import transaction
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from entra_id.models import EntraConfig, EntraUserLink
from vertex import teams_notices
from vertex.models import TeamsNotice, TeamsNoticeMode, TeamsNoticeSetting
from vertex.notify import notify_employees
from vertex.tests.test_projects import VertexTestBase, grant, make_employee

TENANT = "11111111-1111-4111-8111-111111111111"
CLIENT = "22222222-2222-4222-8222-222222222222"
APP = "33333333-3333-4333-8333-333333333333"


class Answer:
    def __init__(self, status, payload=None, headers=None):
        self.status_code, self.payload, self.headers = status, payload, headers or {}
        self.reason = "reason"
        self.content = b"x"

    def json(self):
        if self.payload is None:
            raise ValueError
        return self.payload


class FakeMicrosoft:
    """Stands in for requests.Session. ``answers`` are given first, in order; after that everything is accepted."""

    def __init__(self):
        self.tokens = 0
        self.token_answer = None
        self.answers = []
        self.sent = []

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def request(self, method, url, **kwargs):  # entra_id.graph asks for the token this way
        assert url == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token", url
        self.tokens += 1
        return self.token_answer or Answer(200, {"access_token": f"token-{self.tokens}", "expires_in": 3600})

    def post(self, url, json=None, headers=None, timeout=None):
        parts = url.split("/")
        assert url.startswith("https://graph.microsoft.com/v1.0/users/"), url
        assert parts[-2:] == ["teamwork", "sendActivityNotification"], url
        assert headers["Authorization"].startswith("Bearer token-") and timeout
        assert json["topic"]["source"] == "text" and json["topic"]["value"]
        assert json["topic"]["webUrl"].startswith("https://teams.microsoft.com/l/")  # Microsoft takes no other address
        assert json["activityType"] == "systemDefault" and isinstance(json["chainId"], int)
        assert [p["name"] for p in json["templateParameters"]] == ["systemDefaultText"]
        assert 0 < len(json["templateParameters"][0]["value"]) <= 150 and len(json["previewText"]["content"]) <= 150
        answer = self.answers.pop(0) if self.answers else Answer(204)
        if isinstance(answer, Exception):
            raise answer
        if answer.status_code < 300:
            self.sent.append((parts[-3], json))
        return answer

    @property
    def texts(self):
        return [(who, body["templateParameters"][0]["value"]) for who, body in self.sent]


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", CSRF_TRUSTED_ORIGINS=["https://hr.example.com"]
)
class TeamsNoticeTestBase(VertexTestBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.microsoft = FakeMicrosoft()
        for target, value in (("requests.Session", self.microsoft), ("PAUSE", 0)):
            patcher = patch.object(teams_notices.requests if "." in target else teams_notices, target.split(".")[-1], value)
            patcher.start()
            self.addCleanup(patcher.stop)
        config = EntraConfig.current()
        config.tenant_id, config.client_id, config.client_secret = TENANT, CLIENT, "secret"
        config.save()
        self.boss = make_employee("Boss", "boss@tn.example", "9811000001")
        self.dev = make_employee("Dev", "dev@tn.example", "9811000002")
        self.plain = make_employee("Plain", "plain@tn.example", "9811000003")  # no Microsoft account
        for number, person in enumerate((self.boss, self.dev), 1):
            EntraUserLink.objects.create(employee=person, object_id=f"oid-{number}")
        self.switch(TeamsNoticeMode.EVERYONE)

    def switch(self, mode, *people, **fields):
        setting = TeamsNoticeSetting.current()
        setting.mode = mode
        for name, value in fields.items():
            setattr(setting, name, value)
        setting.save()
        setting.people.set(people)
        return setting

    def later(self):
        TeamsNotice.objects.filter(state=TeamsNotice.PENDING).update(next_try_at=timezone.now() - timedelta(seconds=1))


class QueueTests(TeamsNoticeTestBase):
    def test_a_notice_goes_to_the_bell_the_mail_and_teams(self):
        notify_employees(self.boss, [self.dev, self.boss], "A goal was assigned.", "/vertex/my-goals/")
        self.assertEqual(teams_notices.run_due(), 1)
        self.assertEqual(self.microsoft.texts, [("oid-2", "A goal was assigned.")])  # not the one who did it
        self.assertEqual(Notification.objects.filter(recipient=self.dev.employee_user_id).count(), 1)
        self.assertEqual([m.to for m in mail.outbox], [["dev@tn.example"]])
        self.assertEqual(teams_notices.run_due(), 0)  # once

    def test_off_and_people_without_a_microsoft_account(self):
        notify_employees(None, [self.plain], "One", "/")
        self.dev.entra_link.account_enabled = False
        self.dev.entra_link.save()
        notify_employees(None, [self.dev], "Two", "/")
        self.switch(TeamsNoticeMode.OFF)
        notify_employees(None, [self.boss], "Three", "/")
        self.assertFalse(TeamsNotice.objects.exists())
        self.assertEqual(Notification.objects.count(), 3)

    def test_a_trial_reaches_only_the_chosen_people(self):
        self.switch(TeamsNoticeMode.TRIAL, self.dev)
        notify_employees(None, [self.boss, self.dev], "Hello", "/")
        self.assertEqual([n.employee for n in TeamsNotice.objects.all()], [self.dev])

    def test_short_text_none_long_text_and_repeats(self):
        notify_employees(None, [self.dev], "Rejected: far too expensive", "/a/", teams="Rejected.")
        notify_employees(None, [self.dev], "Not for Teams", "/b/", teams=None)
        notify_employees(None, [self.dev], "x" * 200, "/c/")
        notify_employees(None, [self.dev], "x" * 200, "/c/")
        self.assertEqual([n.text for n in TeamsNotice.objects.order_by("pk")], ["Rejected.", "x" * 149 + "…"])

    def test_nothing_is_sent_when_the_save_is_undone(self):
        try:
            with transaction.atomic():
                notify_employees(None, [self.dev], "Undone", "/")
                raise KeyError
        except KeyError:
            pass
        self.assertEqual(teams_notices.run_due(), 0)

    def test_a_problem_here_never_reaches_the_page(self):
        with patch.object(teams_notices, "_linked", side_effect=RuntimeError), self.assertLogs(teams_notices.logger, "ERROR"):
            self.assertEqual(notify_employees(None, [self.dev], "Still in the bell", "/"), 1)
        self.assertEqual(Notification.objects.count(), 1)

    def test_the_link_opens_the_page_through_the_app(self):
        self.switch(TeamsNoticeMode.EVERYONE, app_id=APP)
        notify_employees(None, [self.dev], "Comment", "/vertex/projects/5/?tab=comments")
        teams_notices.run_due()
        url = urlsplit(self.microsoft.sent[0][1]["topic"]["webUrl"])
        query = parse_qs(url.query)
        self.assertEqual(url.path, f"/l/entity/{APP}/home")
        self.assertEqual(json.loads(query["context"][0]), {"subEntityId": "/vertex/projects/5/?tab=comments"})
        self.assertEqual(query["webUrl"], ["https://hr.example.com/vertex/projects/5/?tab=comments"])


class SendingTests(TeamsNoticeTestBase):
    def one(self, *answers):
        self.microsoft.answers = list(answers)
        notify_employees(None, [self.dev], "Hello", "/")
        with self.assertNoLogs(teams_notices.logger, "ERROR"):
            teams_notices.run_due()
        return TeamsNotice.objects.get()

    def test_busy_or_unreachable_is_tried_again_under_the_same_number(self):
        for answer in (Answer(429, {}, {"Retry-After": "120"}), Answer(503), requests.ReadTimeout()):
            with self.subTest(answer=answer):
                TeamsNotice.objects.all().delete()
                self.microsoft.sent.clear()
                notice = self.one(answer)
                self.assertEqual((notice.state, notice.attempts), (TeamsNotice.PENDING, 1))
                self.assertGreater(notice.next_try_at, timezone.now() + timedelta(seconds=100))
                self.assertEqual(teams_notices.run_due(), 0)  # not before its time
                self.later()
                self.assertEqual(teams_notices.run_due(), 1)
                self.assertEqual(self.microsoft.sent[0][1]["chainId"], notice.pk)

    def test_it_gives_up_after_a_few_tries_and_after_a_day(self):
        self.one(*[Answer(500)] * 5)
        for _try in range(4):
            self.later()
            teams_notices.run_due()
        self.assertEqual(TeamsNotice.objects.get().state, TeamsNotice.FAILED)
        TeamsNotice.objects.update(state=TeamsNotice.PENDING, created_at=timezone.now() - timedelta(hours=25))
        self.assertEqual(teams_notices.run_due(), 0)
        self.assertEqual(TeamsNotice.objects.get().state, TeamsNotice.FAILED)
        TeamsNotice.objects.update(created_at=timezone.now() - timedelta(days=31))
        teams_notices.run_due()
        self.assertFalse(TeamsNotice.objects.exists())

    def test_app_not_installed_fails_for_that_person_only(self):
        refused = Answer(403, {"error": {"message": "Ensure that the expected Teams app is installed"}})
        self.microsoft.answers = [refused, refused]  # asked once more with a fresh token
        notify_employees(None, [self.boss, self.dev], "Hello", "/")
        self.assertEqual(teams_notices.run_due(), 1)
        self.assertEqual(self.microsoft.tokens, 2)
        failed = TeamsNotice.objects.get(state=TeamsNotice.FAILED)
        self.assertIn("not installed", failed.error)
        self.assertIn("Ensure that", failed.error)

    def test_a_token_from_before_the_consent_is_renewed(self):
        self.assertEqual(self.one(Answer(403, {"error": {}})).state, TeamsNotice.SENT)

    def test_wrong_keys_stop_the_run_and_are_shown_until_solved(self):
        self.microsoft.token_answer = Answer(401, {"error": "x", "error_description": "AADSTS7000222: expired"})
        notify_employees(None, [self.boss, self.dev], "Hello", "/")
        with self.assertLogs(teams_notices.logger, "WARNING"):
            teams_notices.run_due()
        self.assertEqual(self.microsoft.tokens, 1)
        self.assertIn("expired", TeamsNoticeSetting.current().last_error)
        self.assertEqual(set(TeamsNotice.objects.values_list("state", "attempts")), {(TeamsNotice.PENDING, 0)})
        self.microsoft.token_answer = None
        self.later()
        self.assertEqual(teams_notices.run_due(), 2)
        self.assertEqual(TeamsNoticeSetting.current().last_error, "")

    def test_two_workers_never_send_the_same_notice(self):
        notify_employees(None, [self.dev], "Hello", "/")
        pk = TeamsNotice.objects.get().pk
        self.assertIsNotNone(teams_notices._claim(pk))
        self.assertIsNone(teams_notices._claim(pk))
        self.assertEqual(teams_notices.run_due(), 0)


class SensitiveTextTests(TeamsNoticeTestBase):
    """Reasons, notes, ratings and scores stay in Ariel HR."""

    def test_an_automatic_improvement_plan(self):
        from vertex.performance import evaluate_and_trigger_pip

        grant(self.boss, "add_pip")
        evaluate_and_trigger_pip(self.dev, 31, "2026-Q4", self.plain)
        texts = " ".join(n.text for n in TeamsNotice.objects.all())
        self.assertEqual(TeamsNotice.objects.count(), 2)
        for secret in ("31", "score", "Dev", "Performance Improvement"):
            self.assertNotIn(secret, texts)
        self.assertIn("31", Notification.objects.filter(recipient=self.dev.employee_user_id).first().verb)

    def test_a_rejected_expense(self):
        from vertex import expenses
        from vertex.models import Expense

        expense = Expense(title="Chairs", amount=100, expense_date=timezone.localdate(), approval_required=True)
        expenses.raise_expense(expense, self.dev)
        expenses.reject(expense.pk, self.boss, "Too expensive for us")
        self.assertEqual(TeamsNotice.objects.get(employee=self.dev).text, "'Chairs' was rejected.")
        self.assertIn("Too expensive", Notification.objects.get(recipient=self.dev.employee_user_id).verb)

    def test_every_notice_with_a_reason_note_or_rating_has_a_short_text(self):
        """A new notice that shows one must say what Teams gets."""
        import ast
        from pathlib import Path

        root, missing, seen = Path(teams_notices.__file__).parent, [], 0
        for path in root.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "notify_employees"):
                    continue
                source = " ".join(ast.unparse(arg) for arg in node.args)
                if any(word in source for word in ("reason", "note)", "note.strip", "'note'", "rating")):
                    seen += 1
                    if "teams" not in {k.arg for k in node.keywords}:
                        missing.append(f"{path.name}:{node.lineno}")
        self.assertEqual(missing, [])
        self.assertGreaterEqual(seen, 6)


class PageTests(TeamsNoticeTestBase):
    url = property(lambda self: reverse("vertex-teams-notices"))

    def test_each_action_has_its_own_permission(self):
        client = self.login(self.boss)
        self.assertNotEqual(client.get(self.url).status_code, 200)
        client.post(reverse("vertex-teams-notice-test"))
        self.assertNotEqual(client.get(reverse("vertex-teams-app-package"), secure=True).status_code, 200)
        grant(self.boss, "view_teamsnoticesetting")
        client = self.login(self.boss)
        page = client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="mode"')
        self.assertNotContains(page, "Send me a test")
        client.post(self.url, {"mode": "off"})
        client.post(reverse("vertex-teams-notice-test"))
        self.assertEqual(TeamsNoticeSetting.current().mode, TeamsNoticeMode.EVERYONE)
        self.assertEqual(self.microsoft.sent, [])

    def test_saving_the_settings(self):
        grant(self.boss, "view_teamsnoticesetting", "change_teamsnoticesetting")
        client = self.login(self.boss)
        self.assertContains(client.post(self.url, {"mode": "trial"}), "Choose at least one person")
        self.assertContains(client.post(self.url, {"mode": "everyone", "app_id": "nonsense"}), "not a Teams app ID")
        self.assertRedirects(client.post(self.url, {"mode": "trial", "people": [self.dev.pk], "app_id": APP}), self.url)
        setting = TeamsNoticeSetting.current()
        self.assertEqual((setting.mode, setting.app_id, list(setting.people.all())), ("trial", APP, [self.dev]))
        notify_employees(None, [self.dev], "Waiting", "/")
        client.post(self.url, {"mode": "off"})
        self.assertFalse(TeamsNotice.objects.exists())  # not sent weeks later, when it is switched on again
        EntraConfig.objects.update(client_id="")
        self.assertContains(client.post(self.url, {"mode": "everyone"}), "Set up Microsoft Entra ID first.")
        self.assertEqual(TeamsNoticeSetting.current().mode, "off")

    def test_the_page_names_failures_but_not_what_was_said(self):
        grant(self.boss, "view_teamsnoticesetting")
        TeamsNotice.objects.create(employee=self.dev, text="Private words", state=TeamsNotice.FAILED, error="Not installed")
        page = self.login(self.boss).get(self.url)
        self.assertContains(page, "Not installed")
        self.assertContains(page, "Plain")  # not linked yet
        self.assertNotContains(page, "Private words")

    def test_the_test_button_works_while_everything_is_off(self):
        self.switch(TeamsNoticeMode.OFF)
        grant(self.boss, "view_teamsnoticesetting", "add_teamsnotice")
        client, test = self.login(self.boss), reverse("vertex-teams-notice-test")
        self.assertContains(client.post(test, follow=True), "Microsoft accepted the test")
        self.assertEqual([who for who, _text in self.microsoft.texts], ["oid-1"])
        self.microsoft.answers = [Answer(403, {"error": {"message": "No app"}})] * 2
        self.assertContains(client.post(test, follow=True), "The test was not sent.")
        self.assertFalse(TeamsNotice.objects.exclude(state=TeamsNotice.SENT).exists())

    def test_the_app_package(self):
        grant(self.boss, "view_teamsnoticesetting")
        client, url = self.login(self.boss), reverse("vertex-teams-app-package")
        self.assertRedirects(client.get(url), self.url)  # http: Teams would refuse it
        response = client.get(url, secure=True)
        with zipfile.ZipFile(io.BytesIO(response.content)) as package:
            self.assertEqual(sorted(package.namelist()), ["color.png", "manifest.json", "outline.png"])
            manifest = json.loads(package.read("manifest.json"))
            from PIL import Image

            for name, size in (("color.png", 192), ("outline.png", 32)):
                self.assertEqual(Image.open(io.BytesIO(package.read(name))).size, (size, size))
        self.assertEqual(manifest["webApplicationInfo"]["id"], CLIENT)
        self.assertEqual(manifest["id"], teams_notices.manifest_id(EntraConfig.current()))
        self.assertEqual(manifest["staticTabs"][0]["contentUrl"], "https://testserver" + reverse("vertex-teams-open"))
        self.assertNotIn("secret", json.dumps(manifest))

    def test_the_page_teams_opens(self):
        response = Client().get(reverse("vertex-teams-open"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-Frame-Options", response.headers)
        # no data on it: the same page for somebody signed in as for a stranger
        self.assertEqual(self.login(self.boss).get(reverse("vertex-teams-open")).content, response.content)
        self.assertIn("https://teams.microsoft.com", response["Content-Security-Policy"])
        self.assertIn("X-Frame-Options", self.login(self.boss).get("/").headers)  # every other page stays closed
