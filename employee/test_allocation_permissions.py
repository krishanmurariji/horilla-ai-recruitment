"""
Who may do the steps of the allocation page of a new hire.

Each step needs its own permission. The managers of a new hire may do them for that hire without
it, apart from putting people in groups and switching their sign-in, which nobody gets by managing.
"""

from datetime import date, timedelta
from types import SimpleNamespace

from django.contrib.auth.models import Group, Permission
from django.core.paginator import Paginator
from django.db import models
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from asset.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetReport,
    AssetRequest,
)
from base.models import Department, JobPosition
from employee.cbv.allocations import allocations_accessibility
from employee.models import (
    Employee,
    EmployeeBankDetails,
    EmployeeEmergencyContact,
    EmployeeWorkInformation,
)
from horilla.test_access_control import make_employee
from horilla.test_view_permission_cannot_change import HX, ViewPermissionTestCase
from horilla_auth.models import HorillaUser
from leave.models import AvailableLeave, LeaveType
from onboarding.models import (
    CandidateStage,
    CandidateTask,
    OnboardingStage,
    OnboardingTask,
)
from payroll.models.models import Allowance, Deduction
from recruitment.models import Candidate, Recruitment

VIEW = "recruitment.view_recruitment"


class AllocationTestCase(ViewPermissionTestCase):
    def setUp(self):
        super().setUp()
        self.department = Department.objects.create(department="Alloc perm dept")
        self.position = JobPosition.objects.create(
            job_position="Alloc perm position", department_id=self.department
        )
        self.candidate = self.make_candidate("hire")
        self.hire = self.new_employee(self.candidate)

    def make_candidate(self, name, recruitment=None):
        if recruitment is None:
            recruitment = Recruitment.objects.create(
                title=f"Rec {name}", description="d"
            )
            recruitment.open_positions.add(self.position)
        candidate = Candidate.objects.create(
            name=name,
            email=f"{name}@example.com",
            recruitment_id=recruitment,
            job_position_id=self.position,
            hired=True,
        )
        CandidateStage.objects.create(
            candidate_id=candidate,
            onboarding_stage_id=recruitment.onboarding_stage.first(),
        )
        return candidate

    def new_employee(self, candidate):
        """An employee created after they applied, linked to the candidate."""
        self.user_with()
        Candidate.objects.filter(pk=candidate.pk).update(
            converted_employee_id=self.employee
        )
        candidate.refresh_from_db()
        return self.employee

    def client_of(self, user):
        client = Client()
        client.force_login(user)
        return client

    def managers(self, candidate):
        """Somebody holding no permission for each way of managing a candidate's onboarding."""
        stage = candidate.recruitment_id.onboarding_stage.first()
        recruitment_manager = self.user_with()
        candidate.recruitment_id.recruitment_managers.add(self.employee)
        stage_manager = self.user_with()
        stage.employee_id.add(self.employee)
        task_manager = self.user_with()
        task = OnboardingTask.objects.create(task_title="t", stage_id=stage)
        task.employee_id.add(self.employee)
        CandidateTask.objects.create(
            candidate_id=candidate, stage_id=stage, onboarding_task_id=task
        )
        return {
            "recruitment manager": recruitment_manager,
            "stage manager": stage_manager,
            "task manager": task_manager,
        }

    def steps(self, hire):
        """Every saving step: the permission it needs, its URL, what to send and what it stores."""
        pk = hire.pk
        self.made_steps = getattr(self, "made_steps", 0) + 1
        unique = f"{pk}-{self.made_steps}"
        leave_type = self.create_in_request(LeaveType, name=f"Leave {unique}")
        category = AssetCategory.objects.create(
            asset_category_name=f"Cat {unique}", asset_category_description="x"
        )
        pay = {}
        for model in (Allowance, Deduction):
            pay[model] = model(
                title="p", include_active_employees=False, is_fixed=True, amount=1
            )
            models.Model.save(pay[model])

        def ids(record):
            return {"ids": f"[{record.pk}]", "instance_id": pk}

        def personal():
            return {
                "instance_id": pk,
                "employee_first_name": "Changed",
                "email": hire.email,
                "phone": "9999999999",
                "gender": "male",
            }

        return {
            "personal": (
                "employee.change_employee",
                reverse("personal-form"),
                personal(),
                lambda: Employee.objects.entire().get(pk=pk).employee_first_name,
            ),
            "emergency": (
                "employee.change_employee",
                reverse("emergency-form"),
                {
                    "instance_id": pk,
                    "emergency-TOTAL_FORMS": 1,
                    "emergency-INITIAL_FORMS": 0,
                    "emergency-0-name": "Aunt",
                    "emergency-0-phone": "9999999999",
                    "emergency-0-relation": "Aunt",
                },
                EmployeeEmergencyContact.objects.filter(employee_id=pk).count,
            ),
            "work": (
                "employee.change_employeeworkinformation",
                reverse("work-form"),
                {"instance_id": pk, "basic_salary": 99, "salary_hour": 1},
                lambda: EmployeeWorkInformation.objects.entire()
                .get(employee_id=pk)
                .basic_salary,
            ),
            "bank": (
                "employee.change_employeebankdetails",
                reverse("bank-form"),
                {
                    "instance_id": pk,
                    "bank_name": "B",
                    "account_number": f"12300{pk}",
                    "branch": "x",
                    "address": "a",
                    "country": "India",
                    "state": "Goa",
                    "any_other_code1": "HDFC0001234",
                    "pan_number": f"ABCDE{pk % 10000:04}F",
                    "uan_number": f"{pk:012}",
                },
                EmployeeBankDetails.objects.filter(employee_id=pk).count,
            ),
            "leave": (
                "leave.add_availableleave",
                reverse("allocation-leave-type-list"),
                ids(leave_type),
                AvailableLeave.objects.filter(employee_id=pk).count,
            ),
            "asset": (
                "asset.add_assetrequest",
                reverse("allocation-asset-list"),
                ids(category),
                AssetRequest.objects.filter(requested_employee_id=pk).count,
            ),
            "allowance": (
                "payroll.change_allowance",
                reverse("allocation-allowance-list"),
                ids(pay[Allowance]),
                pay[Allowance].specific_employees.count,
            ),
            "deduction": (
                "payroll.change_deduction",
                reverse("allocation-deduction-list"),
                ids(pay[Deduction]),
                pay[Deduction].specific_employees.count,
            ),
        }

    def try_step(self, client, hire, url, data):
        return client.post(f"{url}?instance_id={hire.pk}", data, **HX)


class StepTests(AllocationTestCase):
    def test_a_step_needs_its_own_permission(self):
        for name, (permission, url, data, stored) in self.steps(self.hire).items():
            with self.subTest(step=name):
                before = stored()
                for client in (self.client_for(), self.client_for(VIEW)):
                    self.assertRefusedInPage(
                        self.try_step(client, self.hire, url, data)
                    )
                    self.assertRefusedInPage(
                        client.get(f"{url}?instance_id={self.hire.pk}", **HX)
                    )
                self.assertEqual(stored(), before)
                holder = self.client_for(permission)
                self.try_step(holder, self.hire, url, data)
                self.assertNotEqual(stored(), before)

    def test_managers_may_do_the_steps_for_their_own_hire(self):
        for who in self.managers(self.candidate):
            candidate = self.make_candidate(f"own.{who.split()[0]}")
            hire = self.new_employee(candidate)
            client = self.client_of(self.managers(candidate)[who])
            for name, (_, url, data, stored) in self.steps(hire).items():
                with self.subTest(who=who, step=name):
                    before = stored()
                    self.try_step(client, hire, url, data)
                    self.assertNotEqual(stored(), before)

    def test_managers_may_not_touch_anybody_else(self):
        other = self.new_employee(self.make_candidate("other"))
        for who, user in self.managers(self.candidate).items():
            client = self.client_of(user)
            for name, (_, url, data, stored) in self.steps(other).items():
                with self.subTest(who=who, step=name):
                    before = stored()
                    self.assertRefusedInPage(self.try_step(client, other, url, data))
                    # naming their own hire in the URL and somebody else in the form
                    self.assertRefusedInPage(
                        self.try_step(client, self.hire, url, data)
                    )
                    self.assertEqual(stored(), before)

    def test_somebody_who_already_worked_here_is_not_a_new_hire(self):
        user = self.managers(self.candidate)["recruitment manager"]
        HorillaUser.objects.filter(pk=self.hire.employee_user_id_id).update(
            date_joined=timezone.now() - timedelta(days=400)
        )
        for name, (_, url, data, stored) in self.steps(self.hire).items():
            with self.subTest(step=name):
                before = stored()
                self.assertRefusedInPage(
                    self.try_step(self.client_of(user), self.hire, url, data)
                )
                self.assertEqual(stored(), before)


class SignInAndGroupTests(AllocationTestCase):
    def setUp(self):
        super().setUp()
        self.account = self.hire.employee_user_id
        self.switch = (
            f"{reverse('toggle-user-dashboard-access')}?instance_id={self.hire.pk}"
        )
        self.assign = reverse("allocation-assign-group-user")
        self.small = Group.objects.create(name="Small")
        self.small.permissions.add(
            Permission.objects.get(codename="view_companyleaves")
        )
        self.large = Group.objects.create(name="Large")
        self.large.permissions.add(Permission.objects.get(codename="delete_employee"))

    def signed_in(self):
        return HorillaUser.objects.get(pk=self.account.pk).is_active

    def groups(self):
        return set(self.account.groups.values_list("name", flat=True))

    def put_in(self, client, *groups):
        return client.post(
            self.assign,
            {"employee": self.hire.pk, "group": [group.pk for group in groups]},
            **HX,
        )

    def test_neither_is_for_managers_or_viewers(self):
        clients = [self.client_of(u) for u in self.managers(self.candidate).values()]
        for client in (*clients, self.client_for(VIEW)):
            self.assertRefusedInPage(client.post(self.switch, **HX))
            self.assertRefusedInPage(self.put_in(client, self.small))
            for name in ("allocation-user-group-view", "allocation-user-groups"):
                self.assertRefusedInPage(client.get(reverse(name), **HX))
        self.assertTrue(self.signed_in())
        self.assertEqual(self.groups(), set())

    def test_the_sign_in_switch(self):
        self.client_for("employee.change_employee").post(self.switch, **HX)
        self.assertFalse(self.signed_in())

    def test_nobody_gives_out_more_than_they_hold(self):
        client = self.client_for("auth.add_group", "base.view_companyleaves")
        page = client.get(self.assign, {"employee": self.hire.pk}, **HX)
        self.assertContains(page, "Small")
        self.assertNotContains(page, "Large")
        self.put_in(client, self.large)
        self.put_in(client, self.small, self.large)
        self.assertEqual(self.groups(), set())
        self.put_in(client, self.small)
        self.assertEqual(self.groups(), {"Small"})

    def test_groups_the_employee_is_in_already_can_stay(self):
        self.account.groups.add(self.large)
        client = self.client_for("auth.add_group", "base.view_companyleaves")
        self.put_in(client, self.small, self.large)
        self.assertEqual(self.groups(), {"Small", "Large"})


class PageTests(AllocationTestCase):
    def open(self, client, candidate, method="post"):
        url = reverse("allocation-view", args=[candidate.pk])
        return getattr(client, method)(
            f"{url}?model=recruitment.models.Candidate", **HX
        )

    def test_converting_a_candidate(self):
        waiting = self.make_candidate("waiting")

        def converted():
            waiting.refresh_from_db()
            return waiting.converted_employee_id is not None

        stranger = self.managers(self.candidate)["task manager"]
        for user in (self.user_with(), self.user_with(VIEW), stranger):
            self.assertRefusedInPage(self.open(self.client_of(user), waiting))
            self.assertFalse(
                allocations_accessibility(SimpleNamespace(user=user), waiting)
            )
        self.assertFalse(converted())
        self.assertEqual(
            Employee.objects.entire().filter(email=waiting.email).count(), 0
        )
        own = self.managers(waiting)["task manager"]
        holder = self.user_with(VIEW, "recruitment.change_candidate")
        for user in (own, holder):
            self.assertTrue(
                allocations_accessibility(SimpleNamespace(user=user), waiting)
            )
        self.open(self.client_of(own), waiting)
        self.assertTrue(converted())
        second = self.make_candidate("second")
        self.open(self.client_of(holder), second)
        second.refresh_from_db()
        self.assertIsNotNone(second.converted_employee_id)

    def test_converting_does_not_let_a_manager_switch_off_an_existing_sign_in(self):
        for permission, stays_on in ((None, True), ("employee.change_employee", False)):
            candidate = self.make_candidate(f"again.{stays_on}".lower())
            self.user_with()
            account = self.employee.employee_user_id
            Employee.objects.filter(pk=self.employee.pk).update(email=candidate.email)
            user = self.managers(candidate)["recruitment manager"]
            if permission:
                user.user_permissions.add(
                    Permission.objects.get(
                        codename="change_employee", content_type__app_label="employee"
                    )
                )
            self.open(self.client_of(user), candidate)
            account.refresh_from_db()
            self.assertIs(account.is_active, stays_on)

    def test_the_menu_shows_only_the_steps_the_user_may_do(self):
        links = {
            "allocation-employee-forms": "employee.change_employeebankdetails",
            "allocation-leave-type": "leave.add_availableleave",
            "allocation-assets": "asset.add_assetrequest",
            "allocation-allowance": "payroll.change_allowance",
            "allocation-deduction": "payroll.change_deduction",
        }
        viewer = self.open(self.client_for(VIEW), self.candidate)
        self.assertContains(viewer, reverse("allocation-summary"))
        manager = self.open(
            self.client_of(self.managers(self.candidate)["stage manager"]),
            self.candidate,
        )
        for name, permission in links.items():
            self.assertNotContains(viewer, reverse(name))
            self.assertContains(manager, reverse(name))
            page = self.open(self.client_for(VIEW, permission), self.candidate)
            for other in links:
                check = self.assertContains if other == name else self.assertNotContains
                check(page, reverse(other))

    def test_the_employee_tabs_and_the_sign_in_switch(self):
        query = {"instance_id": self.hire.pk}
        client = self.client_for(VIEW, "employee.change_employeebankdetails")
        page = client.get(reverse("allocation-employee-forms"), query, **HX)
        self.assertContains(page, reverse("bank-form"))
        self.assertNotContains(page, reverse("work-form"))
        self.assertNotContains(page, reverse("personal-form"))
        switch = reverse("toggle-user-dashboard-access")
        summary = reverse("allocation-summary")
        self.assertNotContains(client.get(summary, query, **HX), switch)
        client = self.client_for(VIEW, "employee.change_employee")
        self.assertContains(client.get(summary, query, **HX), switch)
        for name in ("allocation-employee-forms", "allocation-summary"):
            self.assertRefusedInPage(self.client_for().get(reverse(name), query, **HX))


class AssetReportTests(ViewPermissionTestCase):
    def test_asset_report(self):
        asset = Asset.objects.create(
            asset_name="a",
            asset_tracking_id="alloc-report",
            asset_category_id=AssetCategory.objects.create(
                asset_category_name="c", asset_category_description="x"
            ),
            asset_purchase_date=date(2026, 1, 1),
            asset_purchase_cost=1,
        )
        url = reverse("add-asset-report", args=[asset.pk])
        data = {"title": "r", "asset_id": asset.pk}
        client = self.client_for("asset.view_asset")
        self.assertRefusedInPage(client.get(url, **HX))
        self.assertRefusedInPage(client.post(url, data, **HX))
        self.assertEqual(AssetReport.objects.count(), 0)
        self.client_for("asset.add_assetreport").post(url, data, **HX)
        self.assertEqual(AssetReport.objects.count(), 1)
        _, worker = make_employee("alloc_report_worker")
        AssetAssignment.objects.create(
            asset_id=asset,
            assigned_to_employee_id=worker,
            assigned_by_employee_id=worker,
        )
        for permission, check in (
            ("asset.change_asset", self.assertNotIn),
            ("asset.add_assetreport", self.assertIn),
        ):
            check(
                url,
                self.render(
                    "asset/asset_list.html",
                    {"assets": Paginator([asset], 10).page(1)},
                    permission,
                ),
            )
