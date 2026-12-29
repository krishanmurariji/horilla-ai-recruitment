"""
The job details chosen in Configure Onboarding reach the new employee's work information, whichever way the
employee record is created, and never replace what HR has already set there.
"""

import datetime
import importlib

from django.apps import apps
from django.contrib.auth.hashers import make_password
from django.test import Client, override_settings
from django.urls import reverse

from base.models import Company, Department, EmployeeShift, EmployeeType, JobPosition, JobRole, WorkType
from employee.models import Employee, EmployeeWorkInformation
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import make_employee
from onboarding.job_details import copy_job_details
from onboarding.models import OnboardingCandidateDetail, OnboardingPortal
from onboarding.test_personal_details_form import VALID
from onboarding.views import PENDING_USER_SESSION_KEY
from recruitment.models import Candidate, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
FIELDS = ("department_id", "job_role_id", "reporting_manager_id", "shift_id", "work_type_id", "employee_type_id")


@override_settings(STORAGES=PLAIN_STATIC)
class JobDetailsTests(IsolatedTestCase):
    TOKEN = "job-details-tok"
    JOINING = datetime.date(2027, 1, 4)

    def setUp(self):
        self.company = Company.objects.create(company="JD Co", address="x", country="x", state="x", city="x", zip="0")
        department = Department.objects.create(department="JD Eng")
        self.job = JobPosition.objects.create(job_position="JD Dev", department_id=department)
        recruitment = Recruitment.objects.create(title="JD", company_id=self.company, job_position_id=self.job)
        recruitment.open_positions.add(self.job)
        self.candidate = Candidate.objects.create(
            name="Jo Dee", email="jo.dee@example.com", recruitment_id=recruitment, job_position_id=self.job
        )
        Candidate.objects.filter(pk=self.candidate.pk).update(joining_date=self.JOINING)
        self.candidate = Candidate.objects.get(pk=self.candidate.pk)
        _user, self.manager = make_employee("jd_manager")
        self.chosen = {
            "department_id": department,
            "job_role_id": JobRole.objects.create(job_role="JD Senior", job_position_id=self.job),
            "reporting_manager_id": self.manager,
            "shift_id": EmployeeShift.objects.create(employee_shift="JD Shift"),
            "work_type_id": WorkType.objects.create(work_type="JD Hybrid"),
            "employee_type_id": EmployeeType.objects.create(employee_type="JD Permanent"),
        }
        self.detail = OnboardingCandidateDetail.objects.create(candidate_id=self.candidate, **self.chosen)

    def work_info(self, employee):
        return EmployeeWorkInformation.objects.entire().get(employee_id=employee)

    def assert_all_copied(self, employee):
        work_info = self.work_info(employee)
        for field in FIELDS:
            self.assertEqual(getattr(work_info, field), self.chosen[field], field)
        self.assertEqual(work_info.job_position_id, self.job)
        self.assertEqual(work_info.date_joining, self.JOINING)

    def hr_client(self):
        user, _employee = make_employee("jd_hr")
        user.is_superuser = True
        user.save()
        client = Client()
        client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        return client

    def submit_personal_details(self):
        OnboardingPortal.objects.create(candidate_id=self.candidate, token=self.TOKEN, count=4)
        client = Client()
        session = client.session
        session[PENDING_USER_SESSION_KEY] = {"username": self.candidate.email, "password": make_password("x")}
        session.save()
        data = {
            **VALID,
            "marital_status": "single",
            "emergency-TOTAL_FORMS": "1", "emergency-INITIAL_FORMS": "0",
            "emergency-MIN_NUM_FORMS": "0", "emergency-MAX_NUM_FORMS": "1000",
            "emergency-0-name": "Mum", "emergency-0-phone": "9123405670", "emergency-0-relation": "Mother",
        }
        return client.post(reverse("employee-creation", args=[self.TOKEN]), data)

    def test_the_portal_copies_everything(self):
        response = self.submit_personal_details()
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        employee = Employee.objects.entire().get(email=self.candidate.email)
        self.assert_all_copied(employee)
        work_info = self.work_info(employee)
        self.assertEqual(work_info.company_id, self.company)
        self.assertEqual(work_info.email, self.candidate.email)

    def test_the_portal_works_without_a_job_position(self):
        Candidate.objects.filter(pk=self.candidate.pk).update(job_position_id=None)
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).delete()
        self.assertEqual(self.submit_personal_details().status_code, 302)

    def test_convert_to_employee_copies_everything(self):
        response = self.hr_client().post(reverse("candidate-conversion", args=[self.candidate.pk]))
        self.assertLess(response.status_code, 400)
        self.candidate.refresh_from_db()
        self.assertIsNotNone(self.candidate.converted_employee_id)
        self.assert_all_copied(self.candidate.converted_employee_id)

    def test_details_saved_after_the_employee_exists_reach_them(self):
        _user, employee = make_employee("jd_new")
        Candidate.objects.filter(pk=self.candidate.pk).update(converted_employee_id=employee)
        # the details step is reachable, with nothing chosen yet
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).update(
            furthest_step_key="details", **{field: None for field in FIELDS}
        )
        data = {field: value.pk for field, value in self.chosen.items()}
        data.update(job_position_id=self.job.pk, date_of_joining=self.JOINING.isoformat(), action="next")
        response = self.hr_client().post(
            reverse("onboarding-stepper-step", args=[self.candidate.pk, "details"]), data, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        self.assert_all_copied(employee)

    def test_what_hr_already_set_stays(self):
        _user, other = make_employee("jd_other")
        _user, employee = make_employee("jd_set", manager=other)
        copy_job_details(self.candidate, employee)
        work_info = self.work_info(employee)
        self.assertEqual(work_info.reporting_manager_id, other)
        self.assertEqual(work_info.shift_id, self.chosen["shift_id"])

    def test_a_manager_who_left_is_not_copied(self):
        Employee.objects.filter(pk=self.manager.pk).update(is_active=False)
        _user, employee = make_employee("jd_left")
        copy_job_details(self.candidate, employee)
        work_info = self.work_info(employee)
        self.assertIsNone(work_info.reporting_manager_id)
        self.assertEqual(work_info.shift_id, self.chosen["shift_id"])

    def test_the_migration_fills_only_the_gaps(self):
        _user, other = make_employee("jd_other")
        _user, employee = make_employee("jd_old", manager=other)
        _user, unrelated = make_employee("jd_unrelated")
        Candidate.objects.filter(pk=self.candidate.pk).update(converted_employee_id=employee)
        importlib.import_module("onboarding.migrations.0030_fill_missing_job_details").fill_missing(apps, None)
        work_info = self.work_info(employee)
        self.assertEqual(work_info.reporting_manager_id, other)
        for field in ("department_id", "job_role_id", "shift_id", "work_type_id", "employee_type_id"):
            self.assertEqual(getattr(work_info, field), self.chosen[field], field)
        self.assertIsNone(self.work_info(unrelated).shift_id)
