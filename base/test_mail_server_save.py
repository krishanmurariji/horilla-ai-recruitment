"""
Saving a mail server must always leave a primary one.

There is one server per company and one without a company. A save that broke this used to take
the primary mark from the current server first and delete the saved one afterwards, so nothing
was primary, and the form still said the server had been saved.
"""

from unittest.mock import patch

from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.urls import reverse

from base.models import Company, DynamicEmailConfiguration
from horilla.isolated_testcase import IsolatedTestCase
from horilla.models import HorillaModel
from horilla.test_access_control import grant, make_employee

HX = {"HTTP_HX_REQUEST": "true"}


class MailServerSaveTestCase(IsolatedTestCase):
    def setUp(self):
        DynamicEmailConfiguration._base_manager.all().delete()
        self.company_a, self.company_b = (
            Company.objects.create(
                company=name, address=name, country="c", state="s", city="c", zip="1"
            )
            for name in ("Save A", "Save B")
        )
        self.primary = self.server("primary", is_primary=True)
        self.other = self.server("other", company_id=self.company_a)
        self.before = self.rows()

    def server(self, name, **fields):
        return DynamicEmailConfiguration.objects.create(
            username=f"{name}@example.com", host="localhost", port=25, **fields
        )

    def rows(self):
        return {
            row["id"]: {k: v for k, v in row.items() if k != "modified_by_id"}
            for row in DynamicEmailConfiguration._base_manager.values()
        }

    def primaries(self):
        return [row["username"] for row in self.rows().values() if row["is_primary"]]


class ModelSaveTests(MailServerSaveTestCase):
    def assertRefused(self, save):
        with self.assertRaises(ValidationError):
            save()
        self.assertEqual(self.rows(), self.before)

    def test_a_second_server_without_a_company(self):
        for primary in (True, False):
            with self.subTest(primary=primary):
                self.assertRefused(lambda: self.server("new", is_primary=primary))

    def test_a_second_server_for_the_same_company(self):
        for primary in (True, False):
            with self.subTest(primary=primary):
                self.assertRefused(
                    lambda: self.server(
                        "new", is_primary=primary, company_id=self.company_a
                    )
                )

    def test_an_existing_server_that_loses_its_company(self):
        self.other.company_id = None
        self.other.is_primary = True
        self.assertRefused(self.other.save)

    def test_a_new_primary_takes_the_mark(self):
        self.server("new", is_primary=True, company_id=self.company_b)
        self.assertEqual(self.primaries(), ["new@example.com"])
        self.assertEqual(len(self.rows()), 3)

    def test_an_ordinary_save_leaves_the_mark_alone(self):
        self.server("new", company_id=self.company_b)
        self.other.save()
        self.primary.save()
        self.assertEqual(self.primaries(), ["primary@example.com"])

    def test_the_only_primary_keeps_the_mark(self):
        self.primary.is_primary = False
        self.primary.save()
        self.assertEqual(self.rows(), self.before)

    def test_the_first_server_becomes_primary(self):
        DynamicEmailConfiguration._base_manager.all().delete()
        self.server("first", company_id=self.company_a)
        self.assertEqual(self.primaries(), ["first@example.com"])

    def test_a_save_repairs_a_missing_primary(self):
        DynamicEmailConfiguration.objects.update(is_primary=False)
        self.other.save()
        self.assertEqual(self.primaries(), ["other@example.com"])

    def test_a_failure_halfway_changes_nothing(self):
        self.other.is_primary = True
        with patch.object(HorillaModel, "save", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                self.other.save()
        self.assertEqual(self.rows(), self.before)


class FormTests(MailServerSaveTestCase):
    def setUp(self):
        super().setUp()
        user, _employee = make_employee("mail_saver")
        grant(
            user, "base",
            "add_dynamicemailconfiguration", "change_dynamicemailconfiguration",
        )
        self.client.force_login(user)

    def send(self, server=None, **fields):
        url = (
            reverse("update-mail-server", args=[server.pk])
            if server
            else reverse("create-mail-server")
        )
        data = {
            "username": server.username if server else "new@example.com",
            "from_email": "sender@example.com",
            "display_name": "Sender",
            "host": "localhost",
            "port": 25,
            "timeout": 10,
            "password": "made-up",
            "send_via": "smtp",
            **fields,
        }
        return self.client.post(url, data, **HX)

    def assertRefused(self, response, text):
        self.assertEqual(self.rows(), self.before)
        self.assertContains(response, text)
        said = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertFalse([m for m in said if "successfully" in m], said)

    def test_a_second_server_without_a_company_is_explained(self):
        self.assertRefused(
            self.send(is_primary="on"), "Another mail server already has no company"
        )

    def test_clearing_the_company_of_a_server_is_explained(self):
        self.assertRefused(
            self.send(self.other, is_primary="on"),
            "Another mail server already has no company",
        )

    def test_a_second_server_for_the_same_company_is_explained(self):
        self.assertRefused(
            self.send(is_primary="on", company_id=self.company_a.pk), "already exists"
        )

    def test_unticking_the_only_primary_is_explained(self):
        self.assertRefused(
            self.send(self.primary, company_id=self.company_b.pk),
            "Mark another mail server as primary instead",
        )

    def test_a_new_primary_is_saved(self):
        self.send(is_primary="on", company_id=self.company_b.pk)
        self.assertEqual(self.primaries(), ["new@example.com"])

    def test_the_primary_can_be_edited(self):
        self.send(self.primary, is_primary="on", host="smtp.example.com")
        rows = self.rows()
        self.assertEqual(rows[self.primary.pk]["host"], "smtp.example.com")
        self.assertEqual(self.primaries(), ["primary@example.com"])

    def test_another_server_can_become_primary(self):
        self.send(self.other, is_primary="on", company_id=self.company_a.pk)
        self.assertEqual(self.primaries(), ["other@example.com"])
        self.assertEqual(len(self.rows()), 2)
