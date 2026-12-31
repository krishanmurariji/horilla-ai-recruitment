"""
vertex/tests/test_teams_app.py

The Ariel HR app inside Microsoft Teams (vertex/teams_app.py), and the notices of the other parts of the system on their
way to Teams. Tokens are signed here with a key of our own that stands in for Microsoft's.
"""

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse
from notifications.models import Notification
from notifications.signals import notify

from entra_id import signin
from entra_id.models import EntraConfig, EntraUserLink
from vertex import teams_app, teams_notices
from vertex.models import TeamsNotice, TeamsNoticeMode
from vertex.notify import notify_employees
from vertex.tests.test_teams_notices import CLIENT, TENANT, TeamsNoticeTestBase

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class EveryNoticeTests(TeamsNoticeTestBase):
    """What any part of the system puts in the bell also goes to Teams."""

    def send(self, recipient, verb="Your leave request has been approved", redirect="/leave/user-request-view?id=1", **more):
        notify.send(self.boss, recipient=recipient, verb=verb, redirect=redirect, icon="people-circle", **more)

    def test_one_person_a_list_a_queryset_and_a_group(self):
        users = [self.dev.employee_user_id, self.plain.employee_user_id]
        group = Group.objects.create(name="Teams group")
        group.user_set.set(users)
        for number, recipient in enumerate(
            (users[0], users, get_user_model().objects.filter(pk__in=[u.pk for u in users]), group)
        ):
            with self.subTest(number=number):
                TeamsNotice.objects.all().delete()
                self.send(recipient, verb=f"Notice {number}")
                self.assertEqual([(n.employee, n.text) for n in TeamsNotice.objects.all()], [(self.dev, f"Notice {number}")])
        self.assertEqual(teams_notices.run_due(), 1)
        self.assertEqual(self.microsoft.texts, [("oid-2", "Notice 3")])

    def test_a_vertex_notice_goes_once_and_with_its_own_words(self):
        notify_employees(self.boss, [self.dev], "Rejected: too expensive", "/vertex/", teams="Rejected.")
        notify_employees(self.boss, [self.dev], "Bell only", "/vertex/", teams=None)
        self.assertEqual([n.text for n in TeamsNotice.objects.all()], ["Rejected."])

    def test_off_and_trial(self):
        self.switch(TeamsNoticeMode.OFF)
        self.send(self.dev.employee_user_id)
        self.switch(TeamsNoticeMode.TRIAL, self.boss)
        self.send([self.dev.employee_user_id, self.boss.employee_user_id])
        self.assertEqual([n.employee for n in TeamsNotice.objects.all()], [self.boss])

    def test_the_same_words_about_two_requests_are_two_notices(self):
        for number in (1, 1, 2):
            self.send(self.dev.employee_user_id, redirect=f"/leave/user-request-view?id={number}")
        self.assertEqual(TeamsNotice.objects.count(), 2)

    def test_a_disciplinary_notice_says_nothing_on_a_locked_phone(self):
        self.send(self.dev.employee_user_id, "Disciplinary action is taken on you.", "/employee/disciplinary-actions/")
        self.assertEqual(TeamsNotice.objects.get().text, "You have a private notification in Ariel HR.")

    def test_odd_addresses(self):
        for given, path in (("#", "/"), (None, "/"), ("offboarding/x/", "/offboarding/x/"), ("/a/?b=1#c", "/a/?b=1#c")):
            self.assertEqual(teams_notices.page_path(given), path)

    def test_a_problem_here_never_reaches_the_page(self):
        with patch.object(teams_notices, "_queue", side_effect=RuntimeError), self.assertLogs(teams_notices.logger, "ERROR"):
            self.send(self.dev.employee_user_id)
        self.assertEqual(Notification.objects.count(), 1)

    def test_only_one_background_sender_at_a_time(self):
        with patch.object(teams_notices, "run_due", side_effect=[2, 0]) as run:
            teams_notices._send_in_background.__wrapped__()
            self.assertEqual(run.call_count, 2)  # looks again for what came in meanwhile
            with teams_notices._sending:
                teams_notices._send_in_background.__wrapped__()
            self.assertEqual(run.call_count, 2)
        self.assertFalse(teams_notices._sending.locked())


class TeamsAppTests(TeamsNoticeTestBase):
    def setUp(self):
        super().setUp()
        keys = SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=KEY.public_key()))
        patcher = patch.object(signin, "_jwks", lambda tenant: keys)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.feed, self.read = reverse("vertex-teams-feed"), reverse("vertex-teams-read")
        self.client = Client(enforce_csrf_checks=True)

    def token(self, key=KEY, **changes):
        claims = {
            "aud": f"api://testserver/{CLIENT}", "iss": f"https://sts.windows.net/{TENANT}/", "tid": TENANT, "oid": "oid-2",
            "scp": "access_as_user", "iat": int(time.time()), "exp": int(time.time()) + 600, **changes,
        }
        return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")

    def get(self, token=None, **params):
        return self.client.get(self.feed, params, HTTP_AUTHORIZATION=f"Bearer {token or self.token()}")

    def post(self, **data):
        return self.client.post(self.read, data, HTTP_AUTHORIZATION=f"Bearer {self.token()}")

    def note(self, person, verb="Hello", redirect="/leave/x/", **more):
        notify.send(self.boss, recipient=person.employee_user_id, verb=verb, redirect=redirect, **more)
        return Notification.objects.latest("pk")

    def test_a_person_sees_their_own_notices(self):
        self.note(self.boss, "Not yours")
        self.note(self.dev, "Leave approved")
        self.note(self.dev, "From the system", "/vertex/my-goals/", label="Ariel Vertex")
        answer = self.get()
        self.assertEqual(answer.status_code, 200)
        self.assertIn("no-store", answer["Cache-Control"])
        data = answer.json()
        self.assertEqual((data["name"], data["unread"], data["more"]), ("Dev", 2, False))
        self.assertEqual(
            [(i["text"], i["by"], i["area"], i["path"]) for i in data["items"]],
            [("From the system", "Ariel Vertex", "vertex", "/vertex/my-goals/"), ("Leave approved", "Boss", "leave", "/leave/x/")],
        )
        self.assertEqual([a["key"] for a in data["areas"]], ["leave", "vertex"])

    def test_both_versions_of_a_token(self):
        self.assertEqual(self.get(self.token(aud=CLIENT, iss=f"https://login.microsoftonline.com/{TENANT}/v2.0")).status_code, 200)

    def test_anything_but_a_genuine_token_is_refused(self):
        self.note(self.dev, "Private words")
        now = int(time.time())
        bad = {
            "signed by somebody else": self.token(OTHER_KEY),
            "for another application": self.token(aud="api://testserver/other"),
            "of another company": self.token(tid="99999999-9999-4999-8999-999999999999"),
            "from another issuer": self.token(iss="https://evil.example/"),
            "expired": self.token(iat=now - 7200, exp=now - 3600),
            "a sign-in token, not for this": self.token(aud=CLIENT, scp=None),
            "for another purpose": self.token(scp="other"),
            "without a person": self.token(oid=None),
            "unknown person": self.token(oid="oid-9", upn="nobody@tn.example", email="dev@tn.example"),
            "unsigned": jwt.encode({"aud": CLIENT, "oid": "oid-2"}, None, algorithm="none"),
            "nonsense": "abc",
        }
        for name, token in bad.items():
            with self.subTest(name):
                answer = self.get(token)
                self.assertEqual(answer.status_code, 401)
                self.assertNotContains(answer, "Private words", status_code=401)
        # being signed in to Ariel HR in the browser is not enough either, for reading or changing
        signed_in = self.login(self.dev)
        self.assertEqual(signed_in.get(self.feed).status_code, 401)
        self.assertEqual(signed_in.post(self.read, {"all": "1"}).status_code, 401)
        self.assertTrue(Notification.objects.get().unread)

    def test_archived_people_and_switched_off(self):
        type(self.dev).objects.filter(pk=self.dev.pk).update(is_active=False)
        self.assertEqual(self.get().status_code, 401)
        type(self.dev).objects.entire().filter(pk=self.dev.pk).update(is_active=True)
        self.assertEqual(self.get().status_code, 200)
        self.switch(TeamsNoticeMode.OFF)
        self.assertContains(self.get(), "switched off", status_code=401)
        self.switch(TeamsNoticeMode.EVERYONE)
        EntraConfig.objects.update(client_id="")
        self.assertEqual(self.get().status_code, 401)

    def test_a_new_person_is_found_by_their_work_email(self):
        from employee.models import EmployeeWorkInformation

        EmployeeWorkInformation.objects.update_or_create(employee_id=self.plain, defaults={"email": "plain@corp.example"})
        self.assertEqual(self.get(self.token(oid="oid-3", upn="plain@corp.example")).json()["name"], "Plain")
        self.assertEqual(EntraUserLink.objects.get(object_id="oid-3").employee, self.plain)

    def test_filters_and_older_ones(self):
        for number in range(teams_app.PAGE_SIZE + 5):
            self.note(self.dev, f"Leave {number}", "/leave/x/")
        self.note(self.dev, "Shift", "/employee/shift-request-view?id=1")
        self.note(self.dev, "Profile", "/employee/employee-profile/")
        self.note(self.dev, "Exit", "offboarding/offboarding-pipeline")
        general = self.note(self.dev, "Post", "/")
        general.mark_as_read()
        bare = Notification.objects.create(recipient=self.dev.employee_user_id, actor=self.boss, verb="No data")
        for area, texts in (("requests", ["Shift"]), ("employee", ["Profile"]), ("offboarding", ["Exit"]), ("general", ["No data", "Post"])):
            self.assertEqual([i["text"] for i in self.get(area=area).json()["items"]], texts)
        first = self.get().json()
        self.assertEqual((len(first["items"]), first["more"], first["items"][0]["id"]), (teams_app.PAGE_SIZE, True, bare.pk))
        rest = self.get(before=first["items"][-1]["id"]).json()
        self.assertEqual((len(rest["items"]), rest["more"]), (10, False))
        self.assertNotIn("Post", [i["text"] for i in self.get(unread="1").json()["items"]])
        self.assertEqual(self.get(area="nonsense", before="x").status_code, 200)

    def test_marking_as_read(self):
        theirs, one, two, three = self.note(self.boss), self.note(self.dev), self.note(self.dev, redirect="/a/?b=1"), self.note(self.dev)
        self.assertEqual(self.post(id=one.pk).json(), {"unread": 2})
        self.assertEqual(self.post(path="/a/?b=1").json(), {"unread": 1})
        self.assertEqual(self.post(id=theirs.pk).json(), {"unread": 1})
        self.assertEqual(self.post(id="9" * 40).json(), {"unread": 1})
        self.assertEqual(self.post(all="1").json(), {"unread": 0})
        self.assertEqual(self.client.get(self.read, HTTP_AUTHORIZATION=f"Bearer {self.token()}").status_code, 405)
        self.assertEqual(list(Notification.objects.filter(unread=True)), [theirs])

    def test_the_package_asks_for_the_sign_in(self):
        site = "https://hr.example.com"
        manifest = teams_notices.manifest(EntraConfig.current(), site)
        self.assertEqual(manifest["webApplicationInfo"], {"id": CLIENT, "resource": f"api://hr.example.com/{CLIENT}"})
        self.assertNotIn("secret", json.dumps(manifest))
