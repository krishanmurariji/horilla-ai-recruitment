"""
Forms that used to open and save for anybody signed in need the permission their button checks.

Each one is tried by somebody with no permissions, who is refused and stores nothing, and by
somebody holding the permission, who still can.
"""

from datetime import date
from types import SimpleNamespace

from django.test import Client
from django.urls import reverse

from asset.models import Asset, AssetCategory
from base.models import (
    Company,
    CompanyLeaves,
    Department,
    Holidays,
    MultipleApprovalCondition,
)
from horilla.test_view_permission_cannot_change import HX, ViewPermissionTestCase
from payroll.models.models import LoanAccount
from pms.cbv.objectives import may_save_employee_objective
from pms.models import EmployeeObjective, KeyResult, Meetings, Objective


class FormPermissionTestCase(ViewPermissionTestCase):
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(
            company="Form Co", address="a", country="c", state="s", city="c", zip="1"
        )

    def client_of(self, user):
        client = Client()
        client.force_login(user)
        return client

    def someone(self):
        self.user_with()
        return self.employee

    def assertNeeds(self, permission, url, data, stored):
        """Without ``permission`` the form neither opens nor saves; with it, it does both."""
        nobody, holder = self.client_for(), self.client_for(permission)
        before = stored()
        self.assertRefusedInPage(nobody.get(url, **HX))
        self.assertRefusedInPage(nobody.post(url, data, **HX))
        self.assertRefused(nobody.post(url, data))
        self.assertEqual(stored(), before)
        self.assertTemplateNotUsed(holder.get(url, **HX), "decorator_404.html")
        holder.post(url, data, **HX)
        self.assertNotEqual(stored(), before)


class SettingsFormsTests(FormPermissionTestCase):
    def test_weekly_off_day(self):
        day = CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="1")
        data = {
            "based_on_week": "2",
            "based_on_week_day": "3",
            "company_id": self.company.pk,
        }
        self.assertNeeds(
            "base.change_companyleaves",
            reverse("company-leave-update", args=[day.pk]),
            data,
            lambda: CompanyLeaves.objects.get(pk=day.pk).based_on_week,
        )
        data["based_on_week"] = "3"
        self.assertNeeds(
            "base.add_companyleaves",
            reverse("company-leave-creation"),
            data,
            CompanyLeaves.objects.count,
        )

    def test_holiday(self):
        holiday = Holidays.objects.create(name="Old", start_date=date(2027, 5, 5))
        data = {
            "name": "New",
            "start_date": "2027-06-06",
            "end_date": "2027-06-06",
            "company_id": self.company.pk,
        }
        self.assertNeeds(
            "base.change_holidays",
            reverse("holiday-update", args=[holiday.pk]),
            data,
            lambda: Holidays.objects.get(pk=holiday.pk).name,
        )
        data.update(name="Newer", start_date="2027-07-07", end_date="2027-07-07")
        self.assertNeeds(
            "base.add_holidays",
            reverse("holiday-creation"),
            data,
            Holidays.objects.count,
        )

    def test_multiple_approval_rule(self):
        one = Department.objects.create(department="Form dep 1")
        two = Department.objects.create(department="Form dep 2")
        rule = MultipleApprovalCondition.objects.create(
            department=one,
            condition_field="requested_days",
            condition_operator="equal",
            condition_value="3",
        )
        data = {
            "department": one.pk,
            "condition_field": "requested_days",
            "condition_operator": "equal",
            "condition_value": "5",
            "multi_approval_manager": self.someone().pk,
            "company_id": self.company.pk,
        }
        self.assertNeeds(
            "base.change_multipleapprovalcondition",
            reverse("multiple-level-approval-edit", args=[rule.pk]),
            data,
            lambda: MultipleApprovalCondition.objects.get(pk=rule.pk).condition_value,
        )
        data["department"] = two.pk
        self.assertNeeds(
            "base.add_multipleapprovalcondition",
            reverse("multiple-level-approval-create"),
            data,
            MultipleApprovalCondition.objects.count,
        )

    def test_a_reporting_manager_sees_no_approval_rule_buttons_that_refuse(self):
        rule = MultipleApprovalCondition.objects.create(
            department=Department.objects.create(department="Form dep 3"),
            condition_field="requested_days",
            condition_operator="equal",
            condition_value="3",
        )
        edit = reverse("multiple-level-approval-edit", args=[rule.pk])
        delete = reverse("multiple-level-approval-delete", args=[rule.pk])
        manager = self.user_with("base.view_multipleapprovalcondition")
        self.user_with(manager=manager.employee_get)
        client = self.client_of(manager)
        page = client.get(reverse("hx-multiple-approval-condition"), **HX)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, edit)
        self.assertNotContains(page, delete)
        self.assertRefusedInPage(client.get(edit, **HX))
        for template in ("actions", "detail_action"):
            path = f"cbv/multiple_approval_condition/{template}.html"
            shown = self.render(
                path, {"instance": rule}, "base.change_multipleapprovalcondition"
            )
            self.assertIn(edit, shown)
            self.assertNotIn(delete, shown)


class MeetingFormTests(FormPermissionTestCase):
    def setUp(self):
        super().setUp()
        self.meeting = self.create_in_request(
            Meetings, title="Old", date="2027-01-01T10:00Z"
        )
        self.url = reverse("update-meeting", args=[self.meeting.pk])
        guest = self.someone()
        self.data = {
            "title": "New",
            "date": "2027-02-02T10:00",
            "employee_id": [guest.pk],
            "manager": [guest.pk],
        }

    def title(self):
        return Meetings.objects.get(pk=self.meeting.pk).title

    def test_meeting(self):
        self.assertNeeds("pms.change_meetings", self.url, self.data, self.title)
        self.assertNeeds(
            "pms.add_meetings",
            reverse("create-meeting"),
            self.data,
            Meetings.objects.count,
        )

    def test_a_manager_of_the_meeting_may_edit_only_that_meeting(self):
        user = self.user_with()
        self.meeting.manager.add(self.employee)
        other = self.create_in_request(
            Meetings, title="Other", date="2027-01-01T10:00Z"
        )
        client = self.client_of(user)
        self.assertRefusedInPage(
            client.post(reverse("update-meeting", args=[other.pk]), self.data, **HX)
        )
        self.assertRefusedInPage(
            client.post(reverse("create-meeting"), self.data, **HX)
        )
        client.post(self.url, self.data, **HX)
        self.assertEqual(self.title(), "New")
        self.assertEqual(Meetings.objects.get(pk=other.pk).title, "Other")


class ObjectiveFormTests(FormPermissionTestCase):
    def setUp(self):
        super().setUp()
        self.objective = self.create_in_request(Objective, title="Old", description="x")

    def test_objective(self):
        key_result = KeyResult.objects.create(
            title="k", description="x", target_value=1, duration=1
        )
        data = {
            "title": "New",
            "description": "x",
            "managers": [self.someone().pk],
            "start_date": "2027-01-01",
            "duration": 5,
            "duration_unit": "days",
            "key_result_id": [key_result.pk],
            "company_id": self.company.pk,
        }
        self.assertNeeds(
            "pms.change_objective",
            reverse("objective-update", args=[self.objective.pk]),
            data,
            lambda: Objective.objects.get(pk=self.objective.pk).title,
        )
        data["title"] = "Newer"
        self.assertNeeds(
            "pms.add_objective",
            reverse("objective-creation"),
            data,
            Objective.objects.count,
        )

    def test_assignees(self):
        url = reverse("add-assignees", args=[self.objective.pk])
        data = {"assignees": [self.someone().pk], "start_date": "2027-01-01"}
        assigned = lambda: EmployeeObjective.objects.filter(
            objective_id=self.objective
        ).count()
        self.assertNeeds("pms.add_employeeobjective", url, data, assigned)
        user = self.user_with()
        self.objective.managers.add(self.employee)
        data["assignees"] = [self.someone().pk]
        self.client_of(user).post(url, data, **HX)
        self.assertEqual(assigned(), 2)

    def test_editing_somebodys_objective(self):
        manager = self.user_with()
        owner = self.user_with(manager=self.employee)
        theirs = EmployeeObjective.objects.create(
            employee_id=self.employee,
            objective_id=self.objective,
            start_date=date(2027, 1, 1),
        )
        url = reverse("update-employee-objective", args=[theirs.pk])

        def save(user, day):
            """What saving stores, whoever ``user`` names as the employee."""
            answer = self.client_of(user).post(
                url,
                {
                    "employee_id": (
                        user.employee_get.pk
                        if user == stranger
                        else owner.employee_get.pk
                    ),
                    "objective_id": self.objective.pk,
                    "start_date": f"2027-03-{day:02}",
                    "status": "On Track",
                },
                **HX,
            )
            theirs.refresh_from_db()
            return answer, theirs.start_date.day

        # a stranger could take the objective over by naming themselves
        stranger = self.user_with()
        answer, stored = save(stranger, 2)
        self.assertRefusedInPage(answer)
        self.assertEqual((stored, theirs.employee_id), (1, owner.employee_get))
        self.assertRefusedInPage(self.client_of(stranger).get(url, **HX))
        self.assertEqual(save(owner, 3)[1], 3)
        self.assertEqual(save(manager, 4)[1], 4)
        # a manager of the objective is let in as well
        objective_manager = self.user_with()
        self.objective.managers.add(self.employee)
        for user, allowed in ((objective_manager, True), (stranger, False)):
            self.assertIs(
                may_save_employee_objective(SimpleNamespace(user=user), pk=theirs.pk),
                allowed,
            )
        # the employee list holds everybody only for someone who may also add
        holder = self.user_with(
            "pms.change_employeeobjective", "pms.add_employeeobjective"
        )
        self.assertEqual(save(holder, 5)[1], 5)

    def test_a_reporting_manager_may_add_one_for_themselves_and_their_team(self):
        manager = self.user_with()
        me = self.employee
        self.user_with(manager=me)
        member = self.employee
        outsider = self.someone()
        client = self.client_of(manager)
        url = reverse("create-employee-objective")
        page = client.get(url, **HX)
        self.assertEqual(page.status_code, 200)
        offered = page.context["form"].fields["employee_id"].queryset
        self.assertCountEqual(offered, [me, member])
        for employee in (me, member, outsider):
            client.post(
                url,
                {
                    "employee_id": employee.pk,
                    "objective_id": self.objective.pk,
                    "start_date": "2027-01-01",
                    "status": "On Track",
                },
                **HX,
            )
        self.assertCountEqual(
            [e.employee_id for e in EmployeeObjective.objects.all()], [me, member]
        )

    def test_anyone_may_add_an_objective_for_themselves_only(self):
        other = self.someone()
        user = self.user_with()
        me = self.employee
        for employee in (other, me):
            self.client_of(user).post(
                reverse("create-employee-objective"),
                {
                    "employee_id": employee.pk,
                    "objective_id": self.objective.pk,
                    "start_date": "2027-01-01",
                    "status": "On Track",
                },
                **HX,
            )
        self.assertEqual([e.employee_id for e in EmployeeObjective.objects.all()], [me])


class AssetFineFormTests(FormPermissionTestCase):
    def test_asset_fine(self):
        category = AssetCategory.objects.create(
            asset_category_name="c", asset_category_description="x"
        )
        asset = Asset.objects.create(
            asset_name="a",
            asset_tracking_id="form-1",
            asset_category_id=category,
            asset_purchase_date=date(2026, 1, 1),
            asset_purchase_cost=1,
        )
        url = f"{reverse('asset-fine')}?asset_id={asset.pk}&employee_id={self.someone().pk}"
        data = {
            "title": "Broken",
            "loan_amount": 10,
            "installments": 1,
            "installment_amount": 10,
            "installment_start_date": "2027-02-01",
            "provided_date": "2027-01-01",
            "description": "x",
        }
        self.assertNeeds(
            "payroll.add_loanaccount", url, data, LoanAccount.objects.count
        )
