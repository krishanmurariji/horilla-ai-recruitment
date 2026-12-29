"""
Settings that any signed-in employee could change by sending the request themselves.

System Preferences hid the announcement expiry from people without the permission, but the view
behind it only asked for a login. The history tracking section of the same page and the window
that replaces the primary mail server had the same gap.
"""

from django.contrib.messages import get_messages
from django.test import override_settings
from django.urls import reverse

from base.models import AnnouncementExpire, Company, DynamicEmailConfiguration
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee
from horilla_audit.models import HistoryTrackingFields

HX = {"HTTP_HX_REQUEST": "true"}
# a full page names static files that only exist after collectstatic
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# Each permission that opens System Preferences, with something only its own section contains.
SECTIONS = {
    "base.change_announcementexpire": 'name="days"',
    "base.view_dynamicpagination": 'name="pagination"',
    "employee.change_employeegeneralsetting": 'action="/employee/initial-prefix/"',
    "payroll.view_payrollsettings": 'action="/payroll/settings/"',
    "base.view_company": "setInitialFormatValues",
    "horilla_audit.view_accountblockunblock": 'hx-post="/enable-account-block-unblock/"',
}
HISTORY_SECTION = 'hx-post="/history-field-settings/"'


class SettingsTestCase(IsolatedTestCase):
    def sign_in(self, username, *permissions, superuser=False):
        user, _employee = make_employee(username)
        for permission in permissions:
            grant(user, *permission.split("."))
        if superuser:
            user.is_superuser = True
            user.save()
        self.client.force_login(user)

    def assertRefused(self, response):
        """The project's usual refusal, given to someone who is signed in (not the login page)."""
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertIn(
            "You don't have permission.",
            [str(m) for m in get_messages(response.wsgi_request)],
        )

    def assertRefusedInPage(self, response):
        """The same refusal for a request made by htmx."""
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertTemplateUsed(response, "decorator_404.html")


class AnnouncementExpiryTests(SettingsTestCase):
    def setUp(self):
        AnnouncementExpire.objects.all().delete()
        AnnouncementExpire.objects.create(days=30)
        self.url = reverse("system-preferences-view")

    def days(self):
        return list(AnnouncementExpire.objects.values_list("days", flat=True))

    def test_an_ordinary_employee_cannot_change_it(self):
        self.sign_in("expiry_plain")
        self.assertRefused(self.client.post(self.url, {"days": 5}))
        self.assertRefusedInPage(self.client.post(self.url, {"days": 5}, **HX))
        self.assertEqual(self.days(), [30])

    def test_a_refused_request_does_not_create_the_setting(self):
        AnnouncementExpire.objects.all().delete()
        self.sign_in("expiry_plain")
        self.client.post(self.url, {"days": 5})
        self.assertEqual(self.days(), [])

    def test_opening_the_page_is_not_enough_to_change_it(self):
        self.sign_in(
            "expiry_reader",
            *(p for p in SECTIONS if p != "base.change_announcementexpire"),
        )
        self.assertRefused(self.client.post(self.url, {"days": 5}))
        self.assertEqual(self.days(), [30])

    def test_the_permission_alone_is_enough_to_change_it(self):
        self.sign_in("expiry_editor", "base.change_announcementexpire")
        self.client.post(self.url, {"days": 5})
        self.assertEqual(self.days(), [5])
        self.client.post(self.url, {"days": 7}, **HX)  # as the page sends it
        self.assertEqual(self.days(), [7])


@override_settings(STORAGES=PLAIN_STATIC)
class SystemPreferencesPageTests(SettingsTestCase):
    def setUp(self):
        self.url = reverse("system-preferences-view")

    def sections(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        return {
            name
            for name, mark in {**SECTIONS, "history": HISTORY_SECTION}.items()
            if mark in body
        }

    def test_each_permission_opens_the_page_with_its_own_section(self):
        for number, permission in enumerate(SECTIONS):
            with self.subTest(permission):
                self.sign_in(f"prefs_{number}", permission)
                self.assertEqual(self.sections(), {permission})

    def test_a_superuser_sees_every_section(self):
        self.sign_in("prefs_root", superuser=True)
        self.assertEqual(self.sections(), {*SECTIONS, "history"})

    def test_someone_without_any_of_them_is_refused(self):
        self.sign_in("prefs_plain", "base.view_department")
        self.assertRefused(self.client.get(self.url))


@override_settings(STORAGES=PLAIN_STATIC)
class SettingsLandingTests(SettingsTestCase):
    """The Settings icon and the old general settings address, which both lead to System Preferences."""

    def open(self, name):
        return self.client.get(reverse(name), follow=True)

    def test_they_open_system_preferences_for_whoever_may_see_it(self):
        self.sign_in("landing_company", "base.view_company")
        for name in ("settings", "general-settings"):
            with self.subTest(name):
                response = self.open(name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.request["PATH_INFO"], reverse("system-preferences-view")
                )

    def test_someone_with_other_settings_only_still_gets_their_menu(self):
        self.sign_in("landing_department", "base.view_department")
        for name in ("settings", "general-settings"):
            with self.subTest(name):
                response = self.open(name)
                self.assertContains(response, f'href="{reverse("department-view")}"')
                self.assertTemplateNotUsed(
                    response, "base/settings/system_preferences.html"
                )


class HistoryTrackingTests(SettingsTestCase):
    def setUp(self):
        HistoryTrackingFields._base_manager.all().delete()
        HistoryTrackingFields.objects.create(
            pk=1,
            tracking_fields={"tracking_fields": ["job_position_id"]},
            work_info_track=True,
        )
        self.url = reverse("history-field-settings")

    def stored(self):
        row = HistoryTrackingFields._base_manager.get(pk=1)
        return row.tracking_fields["tracking_fields"], row.work_info_track

    def test_an_ordinary_employee_cannot_switch_it_off(self):
        self.sign_in("history_plain")
        self.assertRefused(self.client.post(self.url, {}))
        self.assertRefusedInPage(self.client.post(self.url, {}, **HX))
        self.assertEqual(self.stored(), (["job_position_id"], True))

    def test_the_view_permission_is_not_enough(self):
        self.sign_in("history_reader", "horilla_audit.view_historytrackingfields")
        self.assertRefused(self.client.post(self.url, {}))
        self.assertEqual(self.stored(), (["job_position_id"], True))

    def test_the_change_permission_is_enough(self):
        self.sign_in("history_editor", "horilla_audit.change_historytrackingfields")
        self.client.post(self.url, {"tracking_fields": ["department_id"]}, **HX)
        self.assertEqual(self.stored(), (["department_id"], False))


class ReplacePrimaryMailTests(SettingsTestCase):
    """The window offered instead of deleting the primary mail server: pick another one, delete it."""

    def setUp(self):
        DynamicEmailConfiguration._base_manager.all().delete()
        company = Company.objects.create(
            company="Mail Co", address="a", country="c", state="s", city="c", zip="1"
        )
        DynamicEmailConfiguration.objects.create(
            username="primary@example.com", is_primary=True
        )
        # a second mail server is kept only when it belongs to another company
        self.other = DynamicEmailConfiguration.objects.create(
            username="other@example.com", company_id=company
        )
        self.url = reverse("replace-primary-mail")

    def servers(self):
        return dict(
            DynamicEmailConfiguration._base_manager.values_list(
                "username", "is_primary"
            )
        )

    def test_an_ordinary_employee_cannot_use_it(self):
        self.sign_in("mail_plain")
        self.assertRefused(self.client.post(self.url, {"replace_mail": self.other.pk}))
        self.assertEqual(
            self.servers(), {"primary@example.com": True, "other@example.com": False}
        )

    def test_it_needs_the_permission_to_delete_a_mail_server(self):
        self.sign_in(
            "mail_editor",
            "base.view_dynamicemailconfiguration",
            "base.add_dynamicemailconfiguration",
            "base.change_dynamicemailconfiguration",
        )
        self.assertRefused(self.client.post(self.url, {"replace_mail": self.other.pk}))
        self.assertEqual(
            self.servers(), {"primary@example.com": True, "other@example.com": False}
        )

    def test_whoever_may_delete_a_mail_server_can_use_it(self):
        self.sign_in("mail_remover", "base.delete_dynamicemailconfiguration")
        response = self.client.post(self.url, {"replace_mail": self.other.pk})
        self.assertRedirects(
            response, reverse("mail-server-conf"), fetch_redirect_response=False
        )
        self.assertEqual(self.servers(), {"other@example.com": True})
