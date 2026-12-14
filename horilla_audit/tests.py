"""
horilla_audit/tests.py

Who a history record names as having saved it (history_updated_by), as
get_diff reports it in "updated_by" to every history view.
"""

from types import SimpleNamespace

from django.test import override_settings

from employee.models import Employee
from horilla.isolated_testcase import IsolatedTestCase
from horilla_audit.methods import Bot, HistoryUser, history_updated_by
from horilla_auth.models import HorillaUser

# The avatar of a user with no employee profile is a static file's URL; the
# hashed storage needs collectstatic output, which a test run doesn't have.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class HistoryUpdatedByTests(IsolatedTestCase):
    def record(self, user):
        return SimpleNamespace(history_user=user)

    def test_no_user_is_the_bot(self):
        updated_by = history_updated_by(self.record(None))
        self.assertIsInstance(updated_by, Bot)
        self.assertEqual(str(updated_by), "Ariel Bot")

    def test_user_with_an_employee_profile_is_the_employee(self):
        user = HorillaUser.objects.create_user(username="emp", password="Pass123!")
        employee = Employee.objects.create(
            employee_user_id=user,
            employee_first_name="Asha",
            employee_last_name="Verma",
            email="asha@example.com",
        )
        self.assertEqual(history_updated_by(self.record(user)), employee)

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_user_without_an_employee_profile_is_named(self):
        user = HorillaUser.objects.create_user(
            username="plain", password="Pass123!", first_name="Pat", last_name="Lee"
        )
        updated_by = history_updated_by(self.record(user))
        self.assertIsInstance(updated_by, HistoryUser)
        # What the history templates read: the name, str() and the avatar.
        self.assertEqual(updated_by.get_full_name(), "Pat Lee")
        self.assertEqual(str(updated_by), "Pat Lee")
        self.assertTrue(
            updated_by.get_avatar().endswith("images/ui/default_avatar.jpg")
        )

    def test_user_without_a_name_is_named_by_username(self):
        user = HorillaUser.objects.create_user(username="plain", password="Pass123!")
        updated_by = history_updated_by(self.record(user))
        self.assertEqual(updated_by.get_full_name(), "plain")
        self.assertEqual(str(updated_by), "plain")
