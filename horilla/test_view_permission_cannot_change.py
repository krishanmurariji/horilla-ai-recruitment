"""
Holding only the permission to view something must never be enough to change it.

Each action is tried twice: by somebody with only the view permission, who is refused and changes
nothing, and by somebody with the permission the change needs, who still can.
"""

from datetime import date
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import Client, RequestFactory
from django.urls import reverse

from asset.models import Asset, AssetCategory
from attendance.models import AttendanceValidationCondition
from base.models import (
    Company,
    Department,
    EmployeeShift,
    IntegrationApps,
    JobPosition,
    RotatingShift,
    RotatingShiftAssign,
)
from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee
from horilla_auth.models import HorillaUser
from leave.models import EmployeePastLeaveRestrict, LeaveType
from offboarding.cbv import accessibility
from offboarding.models import Offboarding, OffboardingEmployee, OffboardingStage
from payroll.models.models import LoanAccount
from payroll.models.tax_models import PayrollSettings
from pms.models import KeyResult
from recruitment.models import Recruitment

HX = {"HTTP_HX_REQUEST": "true"}


class ViewPermissionTestCase(IsolatedTestCase):
    made = 0

    def user_with(self, *permissions, manager=None):
        ViewPermissionTestCase.made += 1
        user, self.employee = make_employee(
            f"view_perm_{ViewPermissionTestCase.made}", manager
        )
        for permission in permissions:
            app_label, codename = permission.split(".")
            grant(user, app_label, codename)
        return HorillaUser.objects.get(pk=user.pk)

    def client_for(self, *permissions):
        client = Client()
        client.force_login(self.user_with(*permissions))
        return client

    def assertRefused(self, response):
        """The project's usual refusal: a message, and back to where the user was."""
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertIn("You don't have permission.", messages)

    def assertRefusedInPage(self, response):
        """The same refusal for a request made from inside a page."""
        self.assertTemplateUsed(response, "decorator_404.html")

    def render(self, template, context, *permissions):
        request = RequestFactory().get("/")
        request.user = self.user_with(*permissions)
        request.session = Client().session
        return render_to_string(template, context, request=request)


    def create_in_request(self, model, **values):
        """For models whose save reads the company from the current request."""
        request = RequestFactory().get("/")
        request.user = self.user_with()
        request.session = Client().session
        previous = getattr(_thread_locals, "request", None)
        _thread_locals.request = request
        try:
            return model.objects.create(**values)
        finally:
            _thread_locals.request = previous

    def make_loan(self, amount, installments):
        _, borrower = make_employee(f"view_perm_borrower_{installments}")
        return self.create_in_request(
            LoanAccount,
            title="View perm loan",
            employee_id=borrower,
            type="loan",
            loan_amount=amount,
            provided_date=date(2027, 1, 1),
            installment_start_date=date(2027, 2, 1),
            installments=installments,
            installment_amount=amount / installments,
            description="x",
        )


class ArchiveAndExitProcessTests(ViewPermissionTestCase):
    def setUp(self):
        self.leaver_user, self.leaver = make_employee("view_perm_leaver")
        offboarding = Offboarding.objects.create(title="Exit", description="x")
        self.notice = OffboardingStage.objects.create(
            title="Notice", type="notice_period", offboarding_id=offboarding
        )
        self.archived = OffboardingStage.objects.create(
            title="Archived", type="archived", offboarding_id=offboarding
        )
        self.row = OffboardingEmployee.objects.create(
            employee_id=self.leaver,
            stage_id=self.notice,
            notice_period_starts=date(2026, 1, 1),
        )
        self.url = f"{reverse('get-manager-in')}?employee_id={self.leaver.pk}"
        self.list_url = f"{self.url}&offboarding=True"

    def give_the_leaver_a_team(self):
        make_employee("view_perm_report", manager=self.leaver)

    def state(self):
        return (
            Employee.objects.entire().get(pk=self.leaver.pk).is_active,
            HorillaUser.objects.get(pk=self.leaver_user.pk).is_active,
        )

    def test_view_permission_does_not_archive(self):
        client = self.client_for("employee.view_employee")
        self.assertRefused(client.post(self.url))
        self.assertRefusedInPage(client.post(self.url, **HX))
        self.assertEqual(self.state(), (True, True))

    def test_view_permission_does_not_archive_a_superuser(self):
        HorillaUser.objects.filter(pk=self.leaver_user.pk).update(is_superuser=True)
        client = self.client_for("employee.view_employee")
        self.assertRefused(client.post(self.url))
        client.post(self.list_url)
        self.assertEqual(self.state(), (True, True))

    def test_delete_permission_archives_and_unarchives(self):
        client = self.client_for("employee.delete_employee")
        client.post(self.url)
        self.assertEqual(self.state(), (False, False))
        client.post(self.url)
        self.assertEqual(self.state(), (True, True))

    def test_exit_process_lists_the_records_with_the_view_permission(self):
        self.give_the_leaver_a_team()
        response = self.client_for("employee.view_employee").post(self.list_url, **HX)
        self.assertTemplateUsed(response, "related_models.html")
        self.assertContains(response, "Change the Designations")
        self.assertEqual(self.state(), (True, True))

    def test_exit_process_list_changes_nothing_when_there_are_no_records(self):
        for permission in ("employee.view_employee", "employee.delete_employee"):
            self.client_for("employee.view_employee", permission).post(self.list_url)
            self.assertEqual(self.state(), (True, True))

    def test_exit_process_list_does_not_unarchive(self):
        Employee.objects.filter(pk=self.leaver.pk).update(is_active=False)
        self.client_for("employee.view_employee").post(self.list_url)
        self.assertFalse(self.state()[0])

    def test_exit_process_list_needs_the_view_permission(self):
        self.give_the_leaver_a_team()
        self.assertRefused(self.client_for().post(self.list_url))

    def test_archive_from_the_exit_process(self):
        self.row.stage_id = self.archived
        self.row.save()
        url = self.row.get_archive_url()
        self.assertEqual(
            url, reverse("employee-archive", kwargs={"obj_id": self.leaver.pk})
        )
        self.assertRefusedInPage(
            self.client_for("employee.view_employee").post(url, **HX)
        )
        self.assertEqual(self.state(), (True, True))
        self.client_for("employee.delete_employee").post(url, **HX)
        self.assertEqual(self.state(), (False, False))

    def buttons(self, stage, *permissions):
        return self.render(
            "cbv/exit_process/pipeline_action_col.html",
            {"employee": self.row, "stage": stage},
            "offboarding.change_offboarding",
            *permissions,
        )

    def test_list_buttons_follow_the_permissions(self):
        self.give_the_leaver_a_team()
        archive = reverse("employee-archive", kwargs={"obj_id": self.leaver.pk})
        records = reverse("get-manager-in")
        html = self.buttons(self.archived)
        self.assertNotIn(archive, html)
        self.assertNotIn(records, html)
        html = self.buttons(self.archived, "employee.view_employee")
        self.assertNotIn(archive, html)
        self.assertIn(records, html)
        html = self.buttons(self.archived, "employee.delete_employee")
        self.assertIn(archive, html)

    def test_board_buttons_follow_the_permissions(self):
        def shown(check, *permissions):
            user = self.user_with(*permissions)
            self.notice.managers.add(user.employee_get)
            request = SimpleNamespace(user=user)
            return bool(check(request, self.row, None))

        records = accessibility.managing_records_accessibility
        archive = accessibility.archive_employee_accessibility
        # nobody to hand over: nothing to list
        self.assertFalse(shown(records, "employee.view_employee"))
        self.give_the_leaver_a_team()
        self.assertTrue(shown(records, "employee.view_employee"))
        self.assertFalse(shown(records))
        self.row.stage_id = self.archived
        self.assertFalse(shown(archive, "employee.view_employee"))
        self.assertTrue(shown(archive, "employee.delete_employee"))


class LoanTests(ViewPermissionTestCase):
    def setUp(self):
        self.loan = self.make_loan(900, 3)
        self.first = self.loan.deduction_ids.order_by("one_time_date").first()
        self.assertIsNotNone(self.first)
        self.url = (
            f"{reverse('edit-installment-amount')}"
            f"?loan_id={self.loan.pk}&ded_id={self.first.pk}"
        )

    def amounts(self):
        return list(
            self.loan.deduction_ids.order_by("one_time_date").values_list(
                "amount", flat=True
            )
        )

    def test_view_permission_does_not_change_an_installment(self):
        before = self.amounts()
        client = self.client_for("payroll.view_loanaccount")
        self.assertRefused(client.post(self.url, {"amount": "900"}))
        self.assertRefusedInPage(client.post(self.url, {"amount": "900"}, **HX))
        self.assertEqual(self.amounts(), before)

    def test_change_permission_changes_an_installment(self):
        client = self.client_for("payroll.view_loanaccount", "payroll.change_loanaccount")
        client.post(self.url, {"amount": "500"}, **HX)
        self.assertEqual(self.amounts(), [500, 200, 200])

    def test_amount_field_only_for_those_who_may_change_it(self):
        pages = (
            f"{reverse('view-installments')}?loan_id={self.loan.pk}",
            reverse("loan-detail-view", kwargs={"pk": self.loan.pk}),
        )
        viewer = self.client_for("payroll.view_loanaccount")
        editor = self.client_for("payroll.view_loanaccount", "payroll.change_loanaccount")
        for page in pages:
            html = viewer.get(page, **HX).content.decode()
            self.assertIn("300.00", html)
            self.assertNotIn('name="amount"', html)
            self.assertIn('name="amount"', editor.get(page, **HX).content.decode())

    def test_the_older_loan_form_asks_for_the_same_permissions(self):
        create = reverse("create-loan")
        edit = f"{create}?instance_id={self.loan.pk}"
        viewer = self.client_for("payroll.view_loanaccount")
        for url in (create, edit):
            self.assertRefusedInPage(viewer.post(url, {"title": "Car"}, **HX))
        editor = self.client_for("payroll.change_loanaccount")
        self.assertTemplateUsed(editor.get(edit, **HX), "payroll/loan/form.html")
        self.assertRefusedInPage(editor.get(create, **HX))

    def test_create_button_needs_the_add_permission(self):
        url, create = reverse("loan-navbar-view"), reverse("loan-create-form")
        viewer = self.client_for("payroll.view_loanaccount")
        self.assertNotContains(viewer.get(url, **HX), create)
        adder = self.client_for("payroll.view_loanaccount", "payroll.add_loanaccount")
        self.assertContains(adder.get(url, **HX), create)


class PayrollSettingsTests(ViewPermissionTestCase):
    def setUp(self):
        PayrollSettings.objects.all().delete()
        self.settings = PayrollSettings.objects.create(
            currency_symbol="$", position="prefix"
        )
        self.url = reverse("payroll-settings")
        company = Company.objects.create(
            company="View perm Co", address="x", country="x", state="x", city="x", zip="0"
        )
        self.data = {
            "currency_symbol": "€",
            "position": "postfix",
            "company_id": company.pk,
        }

    def symbol(self):
        return PayrollSettings.objects.get(pk=self.settings.pk).currency_symbol

    def test_view_permission_does_not_save_the_currency(self):
        client = self.client_for("payroll.view_payrollsettings")
        self.assertRefused(client.post(self.url, self.data))
        self.assertRefusedInPage(client.post(self.url, self.data, **HX))
        self.assertEqual(self.symbol(), "$")

    def test_change_permission_saves_the_currency(self):
        client = self.client_for(
            "payroll.view_payrollsettings", "payroll.change_payrollsettings"
        )
        client.post(self.url, self.data, **HX)
        self.assertEqual(self.symbol(), "€")

    def test_save_button_needs_the_change_permission(self):
        template = "payroll/settings/payroll_settings.html"
        html = self.render(template, {}, "payroll.view_payrollsettings")
        self.assertIn('name="currency_symbol"', html)
        self.assertNotIn('type="submit"', html)
        html = self.render(template, {}, "payroll.change_payrollsettings")
        self.assertIn('type="submit"', html)


class PastLeaveRestrictionTests(ViewPermissionTestCase):
    url = "/leave/employee-past-leave-restriction/"

    def setUp(self):
        EmployeePastLeaveRestrict.objects.all().delete()

    def client_for(self, *permissions):
        client = super().client_for(*permissions)
        session = client.session
        session["selected_company"] = "all"
        session.save()
        return client

    def test_view_permission_does_not_switch_it(self):
        rule = EmployeePastLeaveRestrict.objects.create(enabled=True)
        client = self.client_for("leave.view_leavegeneralsetting")
        self.assertRefused(client.post(self.url))
        self.assertRefusedInPage(client.post(self.url, **HX))
        rule.refresh_from_db()
        self.assertTrue(rule.enabled)

    def test_refusal_does_not_create_the_rule(self):
        self.client_for("leave.view_leavegeneralsetting").post(self.url)
        self.assertFalse(EmployeePastLeaveRestrict.objects.exists())

    def test_add_permission_switches_it(self):
        rule = EmployeePastLeaveRestrict.objects.create(enabled=True)
        client = self.client_for(
            "leave.view_leavegeneralsetting", "leave.add_leavegeneralsetting"
        )
        client.post(self.url)
        rule.refresh_from_db()
        self.assertFalse(rule.enabled)
        client.post(self.url, {"enabled": "on"})
        rule.refresh_from_db()
        self.assertTrue(rule.enabled)


class FormsThatSaveTests(ViewPermissionTestCase):
    """Forms that opened and saved for anyone with the view permission."""

    def setUp(self):
        department = Department.objects.create(department="View perm dept")
        self.job = JobPosition.objects.create(
            job_position="View perm job", department_id=department
        )
        self.category = AssetCategory.objects.create(
            asset_category_name="View perm laptops", asset_category_description="x"
        )
        self.asset = Asset.objects.create(
            asset_name="View perm laptop",
            asset_tracking_id="VP-1",
            asset_category_id=self.category,
            asset_purchase_date=date(2026, 1, 1),
            asset_purchase_cost=1,
        )
        self.key_result = KeyResult.objects.create(
            title="View perm KR", description="x", target_value=10, duration=5
        )
        self.recruitment = Recruitment.objects.create(title="View perm rec")
        self.condition = AttendanceValidationCondition.objects.create(
            validation_at_work="09:00",
            minimum_overtime_to_approve="00:30",
            overtime_cutoff="02:00",
        )
        self.leave_type = self.create_in_request(
            LeaveType, name="View perm leave"
        )
        self.loan = self.make_loan(100, 1)

    def forms(self):
        """(route, its arguments, the view permission, the permission it needs)"""
        change = {"pk": self.category.pk}
        category, asset = "asset.view_assetcategory", "asset.view_asset"
        condition = "attendance.{}_attendancevalidationcondition"
        return [
            ("asset-category-creation", {}, category, "asset.add_assetcategory"),
            ("asset-category-update", change, category, "asset.change_assetcategory"),
            ("asset-category-duplicate", {"obj_id": self.category.pk}, category, "asset.add_assetcategory"),
            ("duplicate-asset", {"obj_id": self.asset.pk}, asset, "asset.add_asset"),
            ("break-point-create-form", {}, condition.format("view"), condition.format("add")),
            ("break-point-update-form", {"pk": self.condition.pk}, condition.format("view"), condition.format("change")),
            ("job-position-create-form", {}, "base.view_jobposition", "base.add_jobposition"),
            ("job-position-update-form", {"pk": self.job.pk}, "base.view_jobposition", "base.change_jobposition"),
            ("loan-create-form", {}, "payroll.view_loanaccount", "payroll.add_loanaccount"),
            ("loan-edit-form", {"pk": self.loan.pk}, "payroll.view_loanaccount", "payroll.change_loanaccount"),
            ("assign-one", {"pk": self.leave_type.pk}, "leave.view_leavetype", "leave.add_availableleave"),
            ("recruitment-create", {}, "recruitment.view_recruitment", "recruitment.add_recruitment"),
            ("recruitment-update", {"pk": self.recruitment.pk}, "recruitment.view_recruitment", "recruitment.change_recruitment"),
            ("recruitment-duplicate", {"pk": self.recruitment.pk}, "recruitment.view_recruitment", "recruitment.add_recruitment"),
            ("create-key-result", {}, "pms.view_keyresult", "pms.add_keyresult"),
            ("update-key-result", {"pk": self.key_result.pk}, "pms.view_keyresult", "pms.change_keyresult"),
        ]

    def test_view_permission_neither_opens_nor_saves(self):
        for route, kwargs, view, _needed in self.forms():
            with self.subTest(route=route):
                url = reverse(route, kwargs=kwargs)
                client = self.client_for(view)
                self.assertRefusedInPage(client.get(url, **HX))
                self.assertRefusedInPage(client.post(url, {}, **HX))
                self.assertRefused(client.post(url, {}))

    def test_the_right_permission_opens(self):
        for route, kwargs, view, needed in self.forms():
            with self.subTest(route=route):
                url = reverse(route, kwargs=kwargs)
                response = self.client_for(view, needed).get(url, **HX)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateNotUsed(response, "decorator_404.html")
                self.assertContains(response, "<form")

    def test_add_and_change_do_not_stand_in_for_each_other(self):
        update = reverse("asset-category-update", kwargs={"pk": self.category.pk})
        create = reverse("asset-category-creation")
        self.assertRefusedInPage(self.client_for("asset.add_assetcategory").get(update, **HX))
        self.assertRefusedInPage(self.client_for("asset.change_assetcategory").get(create, **HX))

    def test_saving_an_edit(self):
        url = reverse("asset-category-update", kwargs={"pk": self.category.pk})
        data = {"asset_category_name": "Renamed", "asset_category_description": "y"}
        self.client_for("asset.view_assetcategory").post(url, data, **HX)
        self.category.refresh_from_db()
        self.assertEqual(self.category.asset_category_name, "View perm laptops")
        self.client_for("asset.change_assetcategory").post(url, data, **HX)
        self.category.refresh_from_db()
        self.assertEqual(self.category.asset_category_name, "Renamed")

    def test_saving_a_new_record(self):
        url = reverse("asset-category-creation")
        data = {"asset_category_name": "Fresh", "asset_category_description": "y"}
        fresh = AssetCategory.objects.filter(asset_category_name="Fresh")
        self.client_for("asset.view_assetcategory").post(url, data, **HX)
        self.assertFalse(fresh.exists())
        self.client_for("asset.add_assetcategory").post(url, data, **HX)
        self.assertTrue(fresh.exists())

    def test_a_manager_of_the_recruitment_still_edits_it_and_no_other(self):
        client = self.client_for("recruitment.view_recruitment")
        self.recruitment.recruitment_managers.add(self.employee)
        other = Recruitment.objects.create(title="View perm other")
        for route in ("recruitment-update", "recruitment-update-pipeline"):
            mine = client.get(reverse(route, kwargs={"pk": self.recruitment.pk}), **HX)
            self.assertContains(mine, "<form")
            self.assertRefusedInPage(client.get(reverse(route, kwargs={"pk": other.pk}), **HX))
        self.assertRefusedInPage(client.get(reverse("recruitment-create"), **HX))

    def test_reporting_managers_still_write_key_results(self):
        client = self.client_for()
        make_employee("view_perm_kr_report", manager=self.employee)
        edit = reverse("update-key-result", kwargs={"pk": self.key_result.pk})
        self.assertContains(client.get(edit, **HX), "<form")
        self.assertContains(client.get(reverse("create-key-result"), **HX), "<form")
        self.assertContains(client.get(reverse("filter-key-result"), **HX), edit)

    def test_buttons_only_for_those_who_may_use_them(self):
        loan_edit = reverse("loan-edit-form", kwargs={"pk": self.loan.pk})
        key_result = reverse("update-key-result", kwargs={"pk": self.key_result.pk})
        duplicate = reverse("recruitment-duplicate", kwargs={"pk": self.recruitment.pk})
        copy = reverse("duplicate-asset", kwargs={"obj_id": self.asset.pk})
        assign = reverse("assign-one", kwargs={"pk": self.leave_type.pk})
        rows = [
            ("cbv/loan/loan_actions.html", self.loan, loan_edit, "payroll.change_loanaccount"),
            ("cbv/key_results/actions.html", self.key_result, key_result, "pms.change_keyresult"),
            ("cbv/key_results/detail_view_actions.html", self.key_result, key_result, "pms.change_keyresult"),
            ("cbv/recruitment/actions.html", self.recruitment, duplicate, "recruitment.add_recruitment"),
            ("asset/action_column.html", self.asset, copy, "asset.add_asset"),
            ("cbv/leave_types/leave_type_list_actions.html", self.leave_type, assign, "leave.add_availableleave"),
        ]
        for template, instance, url, needed in rows:
            with self.subTest(template=template):
                self.assertNotIn(url, self.render(template, {"instance": instance}))
                self.assertIn(url, self.render(template, {"instance": instance}, needed))

    def test_create_buttons_need_the_add_permission(self):
        for page, form, view, add in (
            ("nav-recruitment", "recruitment-create", "recruitment.view_recruitment", "recruitment.add_recruitment"),
            ("key-result-navbar", "create-key-result", "pms.view_keyresult", "pms.add_keyresult"),
        ):
            with self.subTest(page=page):
                url, create = reverse(page), reverse(form)
                self.assertNotContains(self.client_for(view).get(url, **HX), create)
                self.assertContains(self.client_for(view, add).get(url, **HX), create)


class RotatingShiftDuplicateTests(ViewPermissionTestCase):
    def test_duplicate_needs_the_add_permission_or_their_manager(self):
        shifts = [EmployeeShift.objects.create(employee_shift=f"View perm {n}") for n in (1, 2)]
        rotation = RotatingShift.objects.create(
            name="View perm", shift1=shifts[0], shift2=shifts[1]
        )
        manager = self.client_for()
        _, member = make_employee("view_perm_member", manager=self.employee)
        assign = RotatingShiftAssign.objects.create(
            employee_id=member, rotating_shift_id=rotation, based_on="after", rotate_after_day=7
        )
        url = reverse("rotating-shift-assign-duplicate", kwargs={"pk": assign.pk})
        viewer = self.client_for("base.view_rotatingshiftassign")
        self.assertRefusedInPage(viewer.get(url, **HX))
        self.assertRefusedInPage(viewer.post(url, {}, **HX))
        other_manager = self.client_for()
        make_employee("view_perm_other_member", manager=self.employee)
        self.assertRefusedInPage(other_manager.get(url, **HX))
        self.assertContains(manager.get(url, **HX), "<form")
        self.assertContains(
            self.client_for("base.add_rotatingshiftassign").get(url, **HX), "<form"
        )


class GoogleMeetSwitchTests(ViewPermissionTestCase):
    def test_switch_needs_the_change_permission(self):
        IntegrationApps.objects.filter(app_label="horilla_meet").delete()
        meet = IntegrationApps.objects.filter(app_label="horilla_meet", is_enabled=True)
        url = f"{reverse('enable-integration')}?app_label=horilla_meet"
        view = "horilla_meet.view_googlecloudcredential"
        client = self.client_for(view)
        self.assertRefusedInPage(client.post(url, {"is_enabled": "on"}, **HX))
        self.assertFalse(meet.exists())
        client = self.client_for(view, "horilla_meet.change_googlecloudcredential")
        client.post(url, {"is_enabled": "on"}, **HX)
        self.assertTrue(meet.exists())
