"""
Deleting the primary mail server: a window asks for the server that takes over, which then
becomes primary while the old primary is deleted. It used to delete the picked server and
leave the old one, with no primary at all.

Who may do this is tested in test_settings_permissions.ReplacePrimaryMailTests.
"""

from unittest.mock import patch

from django.contrib.messages import constants, get_messages
from django.core.exceptions import ValidationError
from django.urls import reverse

from base.models import Company, DynamicEmailConfiguration
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee

HX = {"HTTP_HX_REQUEST": "true"}


def make_company(name):
    return Company.objects.create(
        company=name, address=name, country="c", state="s", city="c", zip="1"
    )


class ReplacePrimaryMailServerTests(IsolatedTestCase):
    def setUp(self):
        DynamicEmailConfiguration._base_manager.all().delete()
        self.company_a = make_company("Mail A")
        self.company_b = make_company("Mail B")
        self.primary = self.server("primary", is_primary=True)
        self.picked = self.server("picked", company_id=self.company_a)
        self.other = self.server("other", company_id=self.company_b)
        self.before = self.rows()

        user, _employee = make_employee("mail_replacer")
        grant(user, "base", "delete_dynamicemailconfiguration")
        self.client.force_login(user)
        self.said = 0

    def server(self, name, **fields):
        return DynamicEmailConfiguration.objects.create(
            username=f"{name}@example.com",
            from_email=f"{name}@example.com",
            host=f"smtp.{name}.example.com",
            port=587,
            password=f"{name}-test-value",
            **fields,
        )

    def rows(self):
        """Every server with all it holds, except who saved it last."""
        rows = DynamicEmailConfiguration._base_manager.values()
        return {
            row["id"]: {k: v for k, v in row.items() if k != "modified_by_id"}
            for row in rows
        }

    def replace(self, **data):
        response = self.client.post(reverse("replace-primary-mail"), data)
        self.assertRedirects(
            response, reverse("mail-server-conf"), fetch_redirect_response=False
        )
        said = [(m.level, str(m)) for m in get_messages(response.wsgi_request)]
        # no page is opened here, so messages of earlier requests are still waiting
        new, self.said = said[self.said :], len(said)
        return new

    def assertRefused(self, said, text):
        self.assertEqual(self.rows(), self.before)
        self.assertEqual(len(said), 1, said)
        self.assertIn(text, said[0][1])
        self.assertEqual(said[0][0], constants.ERROR)

    def assertReplaced(self, said, primary, picked):
        expected = {pk: row for pk, row in self.before.items() if pk != primary.pk}
        expected[picked.pk] = {**expected[picked.pk], "is_primary": True}
        self.assertEqual(self.rows(), expected)
        self.assertEqual(
            [text for _level, text in said], ["Primary Mail server configuration replaced"]
        )

    def test_the_picked_server_takes_over_and_the_old_primary_is_deleted(self):
        said = self.replace(replace_mail=self.picked.pk, primary_mail=self.primary.pk)
        self.assertReplaced(said, self.primary, self.picked)

    def test_a_window_opened_before_the_update_still_works(self):
        """It does not say which server it was opened for."""
        said = self.replace(replace_mail=self.picked.pk)
        self.assertReplaced(said, self.primary, self.picked)

    def test_a_server_without_a_company_can_take_over(self):
        self.picked.is_primary = True
        self.picked.save()  # the first server is now an ordinary one, without a company
        self.before = self.rows()
        said = self.replace(replace_mail=self.primary.pk, primary_mail=self.picked.pk)
        self.assertReplaced(said, self.picked, self.primary)

    def test_the_window_names_the_server_and_offers_only_the_others(self):
        response = self.client.post(
            f"{reverse('mail-server-delete')}?ids={self.primary.pk}", **HX
        )
        self.assertContains(
            response,
            f'<input type="hidden" name="primary_mail" value="{self.primary.pk}">',
            html=True,
        )
        self.assertCountEqual(response.context["mails"], [self.picked, self.other])
        self.assertEqual(self.rows(), self.before)

    def test_no_server(self):
        for data in ({}, {"replace_mail": ""}):
            with self.subTest(data):
                said = self.replace(primary_mail=self.primary.pk, **data)
                self.assertRefused(said, "Select the mail server")

    def test_a_server_that_does_not_exist(self):
        for value in ("999999999", "9" * 40, "abc"):
            with self.subTest(value):
                said = self.replace(replace_mail=value, primary_mail=self.primary.pk)
                self.assertRefused(said, "not found")

    def test_the_primary_itself(self):
        said = self.replace(replace_mail=self.primary.pk, primary_mail=self.primary.pk)
        self.assertRefused(said, "already the primary one")

    def test_a_window_whose_server_is_no_longer_the_primary(self):
        """The server that became primary meanwhile must not be deleted in its place."""
        self.other.is_primary = True
        self.other.save()
        self.before = self.rows()
        said = self.replace(replace_mail=self.picked.pk, primary_mail=self.primary.pk)
        self.assertRefused(said, "has changed")

    def test_no_primary_at_all(self):
        """What the old fault left behind."""
        DynamicEmailConfiguration.objects.update(is_primary=False)
        self.before = self.rows()
        said = self.replace(replace_mail=self.picked.pk)
        self.assertRefused(said, "has changed")

    def test_a_picked_server_that_cannot_be_saved(self):
        """Two servers without a company: save() refuses both."""
        DynamicEmailConfiguration.objects.filter(
            pk__in=[self.picked.pk, self.other.pk]
        ).update(company_id=None)
        self.before = self.rows()
        said = self.replace(replace_mail=self.picked.pk, primary_mail=self.primary.pk)
        self.assertRefused(said, "same company")

    def test_a_failure_halfway_changes_nothing(self):
        save, delete = DynamicEmailConfiguration.save, DynamicEmailConfiguration.delete

        def save_then_fail(server, *args, **kwargs):
            save(server, *args, **kwargs)
            raise RuntimeError("stopped halfway")

        def delete_then_fail(server, *args, **kwargs):
            delete(server, *args, **kwargs)
            raise RuntimeError("stopped halfway")

        self.client.raise_request_exception = False
        for name, broken in (("save", save_then_fail), ("delete", delete_then_fail)):
            with self.subTest(name), patch.object(
                DynamicEmailConfiguration, name, broken
            ):
                response = self.client.post(
                    reverse("replace-primary-mail"),
                    {"replace_mail": self.picked.pk, "primary_mail": self.primary.pk},
                )
                self.assertNotEqual(response.status_code, 302)
                self.assertEqual(self.rows(), self.before)

    def test_one_server_per_company_still_holds(self):
        self.replace(replace_mail=self.picked.pk, primary_mail=self.primary.pk)
        companies = [row["company_id_id"] for row in self.rows().values()]
        self.assertCountEqual(companies, [self.company_a.pk, self.company_b.pk])
        # a new server without a company is allowed again, a second one is not
        self.server("general")
        with self.assertRaises(ValidationError):
            self.server("second")
        names = [row["username"] for row in self.rows().values()]
        self.assertIn("general@example.com", names)
        self.assertNotIn("second@example.com", names)
