"""
horilla_audit/tests.py

Who a history record names as having saved it (history_updated_by), as
get_diff reports it in "updated_by" to every history view; and which models
the audit log follows as the app starts.
"""

from types import SimpleNamespace

from auditlog.registry import auditlog
from django.test import override_settings

from base.models import Department, JobPosition
from employee.models import Employee
from horilla.isolated_testcase import IsolatedTestCase
from horilla_audit import registry
from horilla_audit.methods import Bot, HistoryUser, history_updated_by
from horilla_audit.models import AuditModelConfig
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


class StartupConfigurationTests(IsolatedTestCase):
    """
    Which models the audit log follows is set in Settings (AuditModelConfig rows) and read as the app starts. A
    test run starts from the built-in defaults: --parallel workers start up against the real database before
    they move to their test copies, and used to keep its settings, so tests passed alone and failed in parallel.
    """

    def setUp(self):
        super().setUp()
        self.addCleanup(self.restore)
        # saving a row re-applies the configuration, so the Settings page takes effect at once
        AuditModelConfig.objects.create(app_label="base", model_name="Department", is_enabled=True)

    def restore(self):
        # the test's rows leave with its transaction, which sends no signal: register what the database holds
        AuditModelConfig.objects.all().delete()
        registry.apply_audit_configuration()

    def test_a_settings_change_takes_effect_at_once(self):
        self.assertTrue(auditlog.contains(Department))
        self.assertFalse(auditlog.contains(Employee))  # a configuration replaces the defaults

    def test_the_app_starting_for_real_reads_the_settings(self):
        registry.apply_audit_configuration(from_database=False)
        registry.apply_at_startup(["manage.py", "runserver"])
        self.assertTrue(auditlog.contains(Department))
        self.assertFalse(auditlog.contains(Employee))

    def test_a_test_run_starts_from_the_defaults(self):
        registry.apply_at_startup(["manage.py", "test", "--parallel", "4"])
        self.assertFalse(auditlog.contains(Department))
        self.assertTrue(auditlog.contains(Employee))
        # a settings change made during the run still takes effect
        AuditModelConfig.objects.create(app_label="base", model_name="JobPosition", is_enabled=True)
        self.assertTrue(auditlog.contains(JobPosition))
