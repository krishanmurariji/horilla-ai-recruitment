"""
Onboarding stepper findings from the end-to-end run: the Job Profile step starts with the job position's
department and counts probation from the joining date; finished steps keep their ticks when reopened;
Finalize lists the optional documents too; the checklist step says so when no task group exists; and
someone given a checklist task gets the Onboarding menu for My Tasks.
"""

import datetime

from dateutil.relativedelta import relativedelta
from django.test import override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.test_access_control import HX, AccessTestCase, grant, make_employee
from onboarding.models import CandidateChecklistTask, OnboardingCandidateDetail
from onboarding.sidebar import menu_accessibilty
from recruitment.models import Candidate, CandidateDocumentRequest, Recruitment, RecruitmentGeneralSetting

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class StepperFindingTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(company="Step Co", address="x", country="x", state="x", city="x", zip="0")
        self.department = Department.objects.create(department="Engineering")
        job = JobPosition.objects.create(job_position="Dev", department_id=self.department)
        recruitment = Recruitment.objects.create(title="Dev", company_id=self.company, job_position_id=job)
        recruitment.open_positions.add(job)
        self.joining = datetime.date.today() + datetime.timedelta(days=32)
        self.candidate = Candidate.objects.create(
            name="Riya Test", email="riya.test@example.com", recruitment_id=recruitment, job_position_id=job,
            joining_date=self.joining,
        )
        RecruitmentGeneralSetting.objects.update_or_create(company_id=self.company, defaults={"default_probation_period": 6})
        grant(self.hr_user, "recruitment", "change_candidate")
        self.client = self.client_for(self.hr_user)

    def step(self, key):
        return self.client.get(reverse("onboarding-stepper-step", args=[self.candidate.pk, key]), **HX)

    def detail(self, **fields):
        detail, _ = OnboardingCandidateDetail.objects.get_or_create(candidate_id=self.candidate)
        OnboardingCandidateDetail.objects.filter(pk=detail.pk).update(**fields)
        return detail

    def test_job_profile_starts_with_the_department_and_probation_from_joining(self):
        # a probation end counted from the hiring day, as hiring fills it in
        Candidate.objects.filter(pk=self.candidate.pk).update(
            probation_end=datetime.date.today() + relativedelta(months=6)
        )
        self.detail(furthest_step_key="details")
        form = self.step("details").context["form"]
        self.assertEqual(form.initial["department_id"], self.department.pk)
        self.assertEqual(form.initial["probation_end"], self.joining + relativedelta(months=6))

    def test_once_saved_the_saved_probation_end_stays(self):
        saved = self.joining + relativedelta(months=3)
        Candidate.objects.filter(pk=self.candidate.pk).update(probation_end=saved)
        self.detail(furthest_step_key="post_joining")
        self.assertEqual(self.step("details").context["form"].initial["probation_end"], saved)

    def test_reopening_keeps_the_ticks_of_finished_steps(self):
        self.detail(furthest_step_key="roles")
        page = self.step("documents")
        self.assertEqual(page.context["done_index"], 4)
        self.assertEqual(page.content.decode().count("checkmark-outline"), 4)

    def test_finalize_lists_optional_documents_too(self):
        self.detail(furthest_step_key="finalize")
        for title, mandatory in (("Aadhaar Card", True), ("Relieving Letter", False)):
            request = CandidateDocumentRequest.objects.create(title=title, format="pdf", is_mandatory=mandatory)
            request.candidate_id.add(self.candidate)
        page = self.step("finalize")
        self.assertContains(page, "Aadhaar Card")
        self.assertContains(page, "Relieving Letter")
        self.assertContains(page, "(optional)")

    def test_checklist_step_says_when_no_task_group_exists(self):
        self.detail(furthest_step_key="post_joining")
        page = self.step("post_joining")
        self.assertContains(page, "No task groups exist for this phase yet")
        self.assertNotContains(page, "Select one or more task groups above")
        rows = self.client.get(
            reverse("onboarding-stepper-checklist-task-rows", args=[self.candidate.pk, "post_joining"]), **HX
        )
        self.assertNotContains(rows, "Select one or more task groups above")

    def test_a_task_assignee_gets_the_onboarding_menu(self):
        user, employee = make_employee("panel_with_task")

        class Req:
            pass

        request = Req()
        request.user = user
        self.assertFalse(menu_accessibilty(request, user_perms=[]))
        CandidateChecklistTask.objects.create(
            candidate_id=self.candidate, title="Verify offer acceptance", phase="pre_joining", assignee_id=employee
        )
        self.assertTrue(menu_accessibilty(request, user_perms=[]))
