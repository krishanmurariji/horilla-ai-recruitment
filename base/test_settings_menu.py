"""
What Settings shows and what its pages accept are the same thing.

Menu entries, sections and buttons used to check one permission and the view behind them another,
or a permission that does not exist, which nobody but a superuser can ever pass.
"""

import importlib
import re
from pathlib import Path
from types import SimpleNamespace

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_permission_codename
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from base.models import Company, Tags
from employee.models import EmployeeGeneralSetting
from horilla.isolated_testcase import IsolatedTestCase
from horilla.menu.settings_menu import settings_registry
from horilla.test_access_control import grant, make_employee
from horilla_audit.models import AuditTag, HistoryTrackingFields
from horilla_views.generic.cbv.views import (
    CACHE,
    class_path,
    dynamic_create_cache_key,
    session_key_of,
)
from pms.models import BonusPointSetting
from recruitment.cbv.recruitment_view import RecruitmentNewSkillForm
from recruitment.models import Platform, Recruitment, Skill
from whatsapp.models import WhatsappCredientials

HX = {"HTTP_HX_REQUEST": "true"}
# a full page names static files that only exist after collectstatic
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# What each corrected entry shows for: the permission its page asks for, and nothing else.
ENTRIES = {
    "leave-rules-view": "leave.view_leavegeneralsetting",
    "user-accessibility": "auth.change_permission",
    "outlook_view_records": "outlook_auth.view_azureapi",
    "gmail_view_records": "gmail_auth.view_googleapi",
    "gdrive": "horilla_backup.add_googledrivebackup",
    "ldap-settings": "horilla_ldap.change_ldapsettings",
    "exit-settings": "offboarding.change_offboardinggeneralsetting",
    "bonus-point-setting": "pms.view_bonuspointsetting",
    "encashment-settings-view": "payroll.change_encashmentgeneralsettings",
    "whatsapp-credential-view": "whatsapp.view_whatsappcredientials",
    "helpdesk-tag-view": "base.view_tags",
}

# Pages in the menu that open for any signed-in person who types the address. Nothing may join them.
OPEN_TO_ANYONE = {
    "system-preferences-view",
}

# Permissions that do not exist, in code outside Settings (and the list of allowed IP addresses,
# whose right permission is still to be decided). Only ever make this shorter.
UNKNOWN_ELSEWHERE = set(
    """
    attendance.chanage_penaltyaccount attendance.change_attendancegeneralsettings
    attendance.change_overtime attendance.change_penaltyaccounts
    attendance.delete_AttendanceOverTime attendance.delete_attendanceoverTime
    attendance.delete_leaverequest attendance.view_attendanceallowedip
    attendance.view_penaltyaccount attendance.view_shiftrequest auth.view_permissions
    base.add_disciplinaryaction base.add_worktypereqeust base.chanage_penaltyaccounts
    base.view_employeebankdetails candidate.change_candidate dynamic_fields.add_dynamicfield
    dynamic_fields.change_dynamicfield dynamic_fields.change_mailautomation
    dynamic_fields.delete_dynamicfield employee.change_profile employee.view_enployee
    employee.view_profile helpdesk.add_tickets
    horilla_document.change_documentrequest horilla_documents.add_documentrequests
    horilla_documents.change_documentrequests horilla_documnets.change_documentrequest
    instance.change_attendance instance.delete_attendance leave.add_companyleave
    leave.add_holiday leave.add_holidays leave.chanage_leaverequest leave.change_companyleave
    leave.change_holiday leave.create_leaverequest leave.delete_companyleave
    leave.delete_holiday leave.view_companyleave leave.view_holiday
    offboarding.create_offboarding offboarding.delete_offboardingNote
    offboarding.edit_offboardingtask payroll.change_disciplinaryaction
    payroll.delete_disciplinaryaction payroll.delete_reimbursmentfile payroll.view_keyresult
    pms.add_key_result pms.add_objectives pms.change_project pms.delete_key_result
    pms.update_employeekeyresult pms.view_employeeeobjective recruitment.add_interview
    recruitment.chanage_candidate recruitment.change_attendanceovertime
    recruitment.change_candidates recruitment.delete_candidates view.view_worktyperequest
    """.split()
)
IN_PYTHON = re.compile(
    r"""["']([a-z_]+)\.((?:view|add|change|chanage|delete|update|create|edit)_\w+)["']"""
)
IN_TEMPLATE = re.compile(r"\bperms\.(\w+)\.(\w+)")


class AskedUser:
    """Holds the permissions it is given and remembers every one it is asked for."""

    is_authenticated = True
    is_active = True
    is_superuser = False

    def __init__(self, *held):
        self.held = set(held)
        self.asked = set()

    def has_perm(self, permission, obj=None):
        self.asked.add(permission)
        return permission in self.held


def shown(item, *held):
    """Whether the entry shows to someone with these permissions, and which ones it asked for."""
    user = AskedUser(*held)
    return settings_registry._item_visible(item, SimpleNamespace(user=user)), user.asked


def menu_items():
    for (
        app
    ) in settings.SIDEBARS:  # each app adds its entries when its sidebar is loaded
        if apps.is_installed(app):
            importlib.import_module(f"{app}.sidebar")
    return [item for section in settings_registry._entries for item in section.items]


def existing_permissions():
    names = set()
    for model in apps.get_models(include_auto_created=True):
        opts = model._meta
        codenames = [get_permission_codename(a, opts) for a in opts.default_permissions]
        codenames += [codename for codename, _name in opts.permissions]
        names.update(f"{opts.app_label}.{codename}" for codename in codenames)
    return names


class PermissionNameTests(SimpleTestCase):
    def test_every_permission_the_menu_asks_for_exists(self):
        asked = set()
        for item in menu_items():
            asked |= shown(item)[1]
        self.assertGreater(len(asked), 30)
        self.assertEqual(asked - existing_permissions(), set())

    def test_every_permission_named_in_views_and_templates_exists(self):
        root = Path(settings.BASE_DIR)
        exists = existing_permissions()
        unknown = {}
        for app in sorted(p for p in root.iterdir() if p.is_dir() and p.name[0] != "."):
            if app.name in ("static", "staticfiles", "media", "e2e_tests"):
                continue
            for path in [*app.rglob("*.py"), *app.rglob("*.html")]:
                where = path.relative_to(root).as_posix()
                if "/migrations/" in where or "/test" in where:
                    continue
                pattern = IN_PYTHON if path.suffix == ".py" else IN_TEMPLATE
                for line in path.read_text(encoding="utf-8").splitlines():
                    if path.suffix == ".py" and line.lstrip().startswith("#"):
                        continue
                    for found in pattern.findall(line):
                        name = ".".join(found)
                        if name not in exists and name not in UNKNOWN_ELSEWHERE:
                            unknown.setdefault(name, set()).add(where)
        self.assertEqual(unknown, {})

    def test_the_permission_screen_lists_the_audit_permissions(self):
        self.assertIn("horilla_audit", settings.APPS)
        self.assertNotIn("historytrackingfields", settings.NO_PERMISSION_MODALS)


class SettingsTestCase(IsolatedTestCase):
    people = 0

    def sign_in(self, *permissions):
        SettingsTestCase.people += 1
        user, _employee = make_employee(f"settings_{SettingsTestCase.people}")
        for permission in permissions:
            grant(user, *permission.split("."))
        self.client.force_login(user)
        return user

    def opens(self, url, **headers):
        response = self.client.get(url, **headers)
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        return response.status_code == 200 and "decorator_404.html" not in [
            t.name for t in response.templates
        ]


@override_settings(STORAGES=PLAIN_STATIC)
class SettingsMenuTests(SettingsTestCase):
    def test_every_entry_opens_for_whoever_it_is_shown_to(self):
        refused, tried = [], 0
        for item in menu_items():
            _, asked = shown(item)
            self.assertTrue(asked, f"{item['label']} shows without a permission")
            for permission in sorted(asked):
                if shown(item, permission)[0]:
                    tried += 1
                    self.sign_in(permission)
                    if not self.opens(str(item["url"])):
                        refused.append(f"{item['label']}: {permission}")
        self.assertEqual(refused, [])
        self.assertGreater(tried, 40)

    def test_the_corrected_entries_show_for_the_permission_of_their_page_only(self):
        items = {str(item["url"]): item for item in menu_items()}
        for name, permission in ENTRIES.items():
            with self.subTest(name):
                item = items[reverse(name)]
                self.assertEqual(shown(item)[1], {permission})
                self.assertTrue(shown(item, permission)[0])

    def test_no_page_opens_without_a_permission(self):
        self.sign_in()
        opened = {str(i["url"]) for i in menu_items() if self.opens(str(i["url"]))}
        self.assertLessEqual(opened, {reverse(name) for name in OPEN_TO_ANYONE})

    def test_the_settings_icon_shows_only_with_a_menu_behind_it(self):
        icon = f'href="{reverse("settings")}"'
        for permission, expected in {
            "base.view_worktype": False,  # used to show the icon and an empty menu
            "vertex.view_expensesetting": True,  # used to have an entry and no icon
            "base.view_tags": True,
        }.items():
            with self.subTest(permission):
                self.sign_in(permission)
                body = self.client.get(reverse("view-my-attendance")).content.decode()
                self.assertIn("</html>", body)
                self.assertEqual(icon in body, expected)


@override_settings(STORAGES=PLAIN_STATIC)
class SystemPreferencesTests(SettingsTestCase):
    def page(self, *permissions):
        self.sign_in(*permissions)
        response = self.client.get(reverse("system-preferences-view"))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def tag(self, body, start, mark):
        """The one ``start`` tag of the page that contains ``mark``."""
        found = [t for t in re.findall(rf"<{start}\b[^>]*>", body) if mark in t]
        self.assertEqual(len(found), 1, f"{mark}: {found}")
        return found[0]

    def form(self, body, action):
        return next(
            f for f in re.findall(r"<form\b.*?</form>", body, re.S) if action in f
        )

    def test_the_announcement_expiry_has_its_button(self):
        body = self.page("base.change_announcementexpire")
        form = next(
            f
            for f in re.findall(r"<form\b.*?</form>", body, re.S)
            if 'name="days"' in f
        )
        self.assertIn('type="submit"', form)

    def test_history_tracking_can_be_changed_with_the_change_permission_only(self):
        HistoryTrackingFields._base_manager.all().delete()
        HistoryTrackingFields.objects.create(
            tracking_fields={"tracking_fields": []}, work_info_track=True
        )
        for action, may_change in (("view", False), ("change", True)):
            with self.subTest(action):
                body = self.page(f"horilla_audit.{action}_historytrackingfields")
                switch = self.tag(body, "input", 'data-target="#limitFields"')
                fields = self.tag(body, "select", 'name="tracking_fields"')
                self.assertEqual("disabled" not in switch, may_change)
                self.assertEqual("disabled" not in fields, may_change)
                section = body[body.index('id="historyTrackingSection"') :]
                self.assertEqual('<button class="btn' in section, may_change)

    def test_account_restrictions_can_be_changed_with_their_own_permissions_only(self):
        view, change = (
            f"horilla_audit.{a}_accountblockunblock" for a in ("view", "change")
        )
        for held, login, profile in (
            ([view], False, False),
            ([change], True, False),
            ([view, "employee.change_employee"], False, True),
        ):
            with self.subTest(held):
                body = self.page(*held)
                for name, may in (
                    ("enableBlockUnblock", login),
                    ("enableProfileEditUnblock", profile),
                ):
                    tag = self.tag(body, "input", f'id="{name}"')
                    self.assertEqual("disabled" not in tag, may)

    def test_the_formats_can_be_changed_with_the_company_permission_only(self):
        for action, may_change in (("view", False), ("change", True)):
            with self.subTest(action):
                body = self.page(f"base.{action}_company")
                for name in ("Date", "Time"):
                    select = self.tag(body, "select", f'id="{name.lower()}Format"')
                    self.assertEqual("disabled" not in select, may_change)
                    self.assertEqual(
                        f'onclick="save{name}Format()"' in body, may_change
                    )

    def test_the_badge_prefix_saves_with_the_permission_it_shows_for(self):
        EmployeeGeneralSetting._base_manager.all().delete()
        company = Company.objects.create(
            company="Prefix Co", address="a", country="c", state="s", city="c", zip="1"
        )
        data = {"company_id": company.pk}
        body = self.page("employee.change_employeegeneralsetting")
        self.assertIn('type="submit"', self.form(body, reverse("initial-prefix")))
        self.client.post(
            reverse("initial-prefix"), {**data, "badge_id_prefix": "ZQX"}, **HX
        )
        self.assertEqual(EmployeeGeneralSetting.objects.first().badge_id_prefix, "ZQX")

        self.sign_in("employee.view_employeegeneralsetting")
        self.client.post(
            reverse("initial-prefix"), {**data, "badge_id_prefix": "NO"}, **HX
        )
        self.assertEqual(EmployeeGeneralSetting.objects.first().badge_id_prefix, "ZQX")


@override_settings(STORAGES=PLAIN_STATIC)
class SettingsPageControlTests(SettingsTestCase):
    """The buttons inside the pages above follow the permission of what they do."""

    def test_leave_rules_shows_both_rules_to_whoever_may_open_it(self):
        self.sign_in("leave.view_leavegeneralsetting")
        body = self.client.get(reverse("leave-rules-view")).content.decode()
        for name in ("compensatory_leave", "enabled"):
            self.assertRegex(body, rf'<input[^>]*name="{name}"')

    def test_encashment_opens_and_saves_with_the_same_permission(self):
        self.sign_in("payroll.change_encashmentgeneralsettings")
        body = self.client.get(reverse("encashment-settings-view")).content.decode()
        save = reverse("encashment-condition-create")
        self.assertIn(save, body)
        self.assertTrue(self.opens(save))

    def test_the_fallback_notice_period_is_accepted_from_whoever_sees_it(self):
        url = reverse("initial-notice-period")
        self.sign_in("payroll.change_payrollgeneralsetting")
        self.client.post(f"{url}?notice_period=41", **HX)
        PayrollGeneralSetting = apps.get_model("payroll", "PayrollGeneralSetting")
        self.assertEqual(PayrollGeneralSetting.objects.first().notice_period, 41)
        self.sign_in("payroll.view_payrollgeneralsetting")
        self.client.post(f"{url}?notice_period=9", **HX)
        self.assertEqual(PayrollGeneralSetting.objects.first().notice_period, 41)

    def assertForms(self, model, create, update):
        """Creating needs the add permission and editing the change one, each on its own."""
        app_label, name = model.split(".")
        for action, may_create, may_update in (
            ("add", True, False),
            ("change", False, True),
            ("view", False, False),
        ):
            with self.subTest(model=model, action=action):
                self.sign_in(f"{app_label}.{action}_{name}")
                # refused or not; what the form then does with an empty request is its own matter
                self.assertEqual(self.opens(update, **HX), may_update)
                if create:
                    self.assertEqual(self.opens(create, **HX), may_create)

    def test_helpdesk_tags(self):
        tag = Tags.objects.create(title="Settings test", color="#112233")
        update = reverse("update-helpdesk-tag", args=[tag.pk])
        create = reverse("create-helpdesk-tag")
        self.assertForms("base.tags", create, update)
        for held, buttons in (
            (["base.view_tags"], set()),
            (["base.view_tags", "base.change_tags"], {update}),
            (["base.view_tags", "base.delete_tags"], {f"/tag-delete/{tag.pk}/"}),
        ):
            with self.subTest(held):
                self.sign_in(*held)
                body = self.client.get(
                    reverse("helpdesk-tag-list"), **HX
                ).content.decode()
                self.assertIn("Settings test", body)
                shown_ = {b for b in (update, f"/tag-delete/{tag.pk}/") if b in body}
                self.assertEqual(shown_, buttons)
                nav = self.client.get(
                    reverse("helpdesk-tag-nav"), **HX
                ).content.decode()
                self.assertNotIn(create, nav)
        self.sign_in("base.view_tags", "base.add_tags")
        nav = self.client.get(reverse("helpdesk-tag-nav"), **HX).content.decode()
        self.assertIn(create, nav)

    def test_bonus_point_settings(self):
        setting = BonusPointSetting.objects.create(
            model="project.models.Task",
            applicable_for="members",
            bonus_for="completed",
            points=5,
        )
        self.assertForms(
            "pms.bonuspointsetting",
            None,
            reverse("update-bonus-point-setting", args=[setting.pk]),
        )
        self.sign_in("pms.change_bonuspointsetting")
        self.client.post(
            reverse("update-isactive-bonuspoint-setting", args=[setting.pk]), {}, **HX
        )
        setting.refresh_from_db()
        self.assertFalse(setting.is_active)

    def test_whatsapp_credentials(self):
        apps.get_model("base", "IntegrationApps").objects.update_or_create(
            app_label="whatsapp", company=None, defaults={"is_enabled": True}
        )
        row = WhatsappCredientials.objects.create(
            meta_phone_number="123", meta_phone_number_id="1", meta_business_id="1"
        )
        update = reverse("whatsapp-credential-update", args=[row.pk])
        create = reverse("whatsapp-credential-create")
        self.assertForms("whatsapp.whatsappcredientials", create, update)
        delete = reverse("whatsapp-credential-delete")
        templates = reverse("generic-template-creation", args=[row.pk])
        for held, buttons in (
            (["view"], set()),
            (["view", "change"], {update, templates}),
            (["view", "delete"], {delete}),
        ):
            with self.subTest(held):
                self.sign_in(*(f"whatsapp.{a}_whatsappcredientials" for a in held))
                body = self.client.get(
                    reverse("whatsapp-credential-list"), **HX
                ).content.decode()
                self.assertIn("123", body)
                self.assertEqual(
                    {b for b in (update, delete, templates) if b in body}, buttons
                )


@override_settings(STORAGES=PLAIN_STATIC)
class ClosedPagesTests(SettingsTestCase):
    """The four pages that opened for any signed-in person, and what each of them loads and saves."""

    def body(self, name, *args):
        response = self.client.get(reverse(name, args=args), **HX)
        return response.content.decode()

    def test_nobody_without_a_permission_gets_in(self):
        self.sign_in()
        for name in (
            "audit-history-view",
            "attendance-rule-view",
            "skills-view",
            "platforms-view",
            "skills-list-view",
            "platforms-list-view",
            "create-skills",
        ):
            with self.subTest(name):
                self.assertFalse(self.opens(reverse(name), **HX))

    def test_history_tags(self):
        tag = AuditTag.objects.create(title="Tagged")
        create = reverse("settings-audit-tag-create")
        update = reverse("settings-audit-tag-update", args=[tag.pk])
        delete = reverse("audit-tag-delete", args=[tag.pk])
        for held, shown_links in (
            ((), set()),
            (("add",), {create}),
            (("change",), {update}),
            (("delete",), {delete}),
        ):
            with self.subTest(held):
                self.sign_in(*(f"horilla_audit.{a}_audittag" for a in ("view", *held)))
                body = self.body("audit-tag-navbar") + self.body("audit-tag-list")
                self.assertIn("Tagged", body)
                links = {u for u in (create, update, delete) if u in body}
                self.assertEqual(links, shown_links)
                opened = {u for u in (create, update) if self.opens(u, **HX)}
                self.assertEqual(opened, shown_links - {delete})

    def test_skills_and_sources_work_with_the_permission_of_their_entry(self):
        for model, prefix, may_delete in (
            (Skill, "skills", "recruitment.delete_rejectreason"),
            (Platform, "platforms", "recruitment.delete_recruitment"),
        ):
            row = model.objects.create(title="Listed here")
            update = reverse(f"settings-update-{prefix}", args=[row.pk])
            delete = f'hx-post="{reverse(f"delete-{prefix}")}'
            with self.subTest(prefix):
                self.sign_in("recruitment.add_recruitment")
                page = self.body(f"{prefix}-view")
                self.assertIn(reverse(f"{prefix}-nav-view"), page)
                self.assertIn(
                    reverse(f"settings-create-{prefix}"),
                    self.body(f"{prefix}-nav-view"),
                )
                listed = self.body(f"{prefix}-list-view")
                self.assertIn("Listed here", listed)
                self.assertIn(update, listed)
                self.assertNotIn(delete, listed)
                self.assertTrue(self.opens(update, **HX))
                self.sign_in("recruitment.add_recruitment", may_delete)
                self.assertIn(delete, self.body(f"{prefix}-list-view"))

    def switch(self, name):
        found = re.search(
            rf'<input[^>]*name="{name}"[^>]*>', self.body("attendance-rule-view")
        )
        self.assertTrue(found, f"no {name} switch")
        return "disabled" not in found[0]

    def test_attendance_rule_switches_work_only_for_whoever_may_save_them(self):
        for name, view, save in (
            (
                "is_enable",
                "base.view_tracklatecomeearlyout",
                "base.change_tracklatecomeearlyout",
            ),
            (
                "is_installed",
                "base.view_biometricattendance",
                "base.add_biometricattendance",
            ),
            (
                "isChecked",
                "attendance.view_attendancegeneralsetting",
                "attendance.change_attendancegeneralsetting",
            ),
        ):
            with self.subTest(name):
                apps.get_model(
                    "attendance.AttendanceGeneralSetting"
                ).objects.get_or_create(company_id=None)
                self.sign_in(view)
                self.assertFalse(self.switch(name))
                self.sign_in(view, save)
                self.assertTrue(self.switch(name))

    def test_time_runner_saves_for_whoever_it_shows_to(self):
        self.sign_in("attendance.change_attendancegeneralsetting")
        self.assertIn('name="time_runner"', self.body("attendance-rule-view"))
        response = self.client.post(reverse("enable-timerunner"), **HX)
        self.assertEqual(response.content, b"success")

    def test_geofencing_form_loads_for_whoever_the_section_shows_to(self):
        self.sign_in("geofencing.add_geofencing")
        self.assertIn(reverse("geo-config"), self.body("attendance-rule-view"))
        self.assertTrue(self.opens(reverse("geo-config"), **HX))


@override_settings(STORAGES=PLAIN_STATIC)
class SavingTests(SettingsTestCase):
    def test_time_runner_switches_off_and_on(self):
        setting = apps.get_model("attendance.AttendanceGeneralSetting")
        self.sign_in("attendance.change_attendancegeneralsetting")
        for posted, expected in (({}, False), ({"time_runner": "on"}, True)):
            with self.subTest(expected):
                self.client.post(reverse("enable-timerunner"), posted, **HX)
                self.assertEqual(setting.objects.first().time_runner, expected)

    def test_notice_period_keeps_what_was_typed(self):
        setting = apps.get_model("payroll.PayrollGeneralSetting")
        self.sign_in("payroll.change_payrollgeneralsetting")
        for typed, expected in (("45", 45), ("0", 0)):
            with self.subTest(typed):
                self.client.post(
                    reverse("initial-notice-period"), {"notice_period": typed}, **HX
                )
                self.assertEqual(setting.objects.first().notice_period, expected)


@override_settings(STORAGES=PLAIN_STATIC)
class CreatedFromAFormTests(SettingsTestCase):
    """History tags and skills made from inside another form: only by whoever may save that form."""

    def make_tag(self, title):
        self.client.post(reverse("horilla-audit-log"), {"title": title}, **HX)
        return AuditTag.objects.filter(title=title).exists()

    def make_skill(self, title):
        # the form that offers the window leaves its view in the cache for the session
        session = self.client.session
        session["checked"] = True
        session.save()
        CACHE.set(
            dynamic_create_cache_key(
                session_key_of(SimpleNamespace(session=session)), "skills"
            ),
            class_path(RecruitmentNewSkillForm),
        )
        url = reverse("dynamic-create", args=["skills"])
        self.client.post(f"{url}?dynamic_field=skills", {"title": title}, **HX)
        return Skill.objects.filter(title=title).exists()

    def test_history_tags(self):
        self.assertFalse(self.make_tag("Signed out"))
        self.sign_in()
        self.assertFalse(self.make_tag("No permission"))
        self.sign_in("employee.change_employee")
        self.assertTrue(self.make_tag("May edit"))
        manager, employee = make_employee("settings_tag_manager")
        make_employee("settings_tag_report", manager=employee)
        self.client.force_login(manager)
        self.assertTrue(self.make_tag("Manager"))

    def test_skills(self):
        self.sign_in()
        self.assertFalse(self.make_skill("Nobody"))
        self.sign_in("recruitment.view_recruitment")
        self.assertFalse(self.make_skill("Viewer"))
        for permission in ("add_recruitment", "change_recruitment"):
            self.sign_in(f"recruitment.{permission}")
            self.assertTrue(self.make_skill(permission.capitalize()))
        user = self.sign_in("recruitment.view_recruitment")
        recruitment = Recruitment.objects.create(title="Managed")
        recruitment.recruitment_managers.add(user.employee_get)
        self.assertTrue(self.make_skill("Manager"))
