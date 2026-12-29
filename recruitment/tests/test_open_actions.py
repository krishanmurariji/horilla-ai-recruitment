"""
recruitment/tests/test_open_actions.py

Actions that once needed only a sign-in, so any employee could use them: adding
a candidate, reading a candidate's contact details, asking for documents,
changing the order of survey questions. Each now follows the rule of the button
or page it belongs to.
"""

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from horilla.isolated_testcase import IsolatedTestCase
from recruitment.factories import CompanyFactory, EmployeeFactory, RecruitmentFactory
from recruitment.models import (
    Candidate,
    CandidateDocumentRequest,
    RecruitmentSurvey,
    Stage,
)

HX = {"HTTP_HX_REQUEST": "true"}
REFUSED = "decorator_404.html"


class OpenActionsTests(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.company = CompanyFactory()
        self.recruitment = RecruitmentFactory(company_id=self.company, title="Open")
        self.stage = Stage.objects.filter(recruitment_id=self.recruitment).first()
        self.position = self.recruitment.job_position_id
        self.recruitment.open_positions.add(self.position)
        self.candidate = Candidate.objects.create(
            name="Asha Private",
            email="asha.private@example.com",
            mobile="9811122233",
            recruitment_id=self.recruitment,
            job_position_id=self.position,
            stage_id=self.stage,
        )
        # saving a candidate sets this from the stage
        Candidate.objects.filter(pk=self.candidate.pk).update(hired=True)
        self.plain = EmployeeFactory(company=self.company)

    def client_of(self, employee, *perms):
        user = employee.employee_user_id
        for perm in perms:
            app, codename = perm.split(".")
            user.user_permissions.add(
                Permission.objects.get(content_type__app_label=app, codename=codename)
            )
        client = Client()
        client.force_login(user)
        return client

    def add_candidate(self, client, stage=None):
        stage = stage or self.stage
        return client.post(
            f"{reverse('add-candidate-to-stage')}?stage_id={stage.pk}",
            {
                "name": "New Person",
                "email": "new.person@example.com",
                "mobile": "9800000001",
                "gender": "female",
                "stage_id": stage.pk,
                "job_position_id": self.position.pk,
                "resume": SimpleUploadedFile("cv.pdf", b"%PDF-1.4 cv", "application/pdf"),
            },
            **HX,
        )

    def added(self):
        return Candidate.objects.entire().filter(email="new.person@example.com").exists()

    def assertRefused(self, response):
        self.assertTemplateUsed(response, REFUSED)

    # adding a candidate -------------------------------------------------
    def test_plain_employee_cannot_add_a_candidate(self):
        client = self.client_of(self.plain)
        self.assertRefused(self.add_candidate(client))
        self.assertFalse(self.added())

    def test_permission_holder_can_add_a_candidate(self):
        client = self.client_of(self.plain, "recruitment.add_candidate")
        self.assertEqual(self.add_candidate(client).status_code, 200)
        self.assertTrue(self.added())

    def test_manager_of_the_stage_can_add_a_candidate(self):
        self.stage.stage_managers.add(self.plain)
        self.add_candidate(self.client_of(self.plain))
        self.assertTrue(self.added())

    def test_manager_of_another_opening_cannot_add_a_candidate_here(self):
        other = RecruitmentFactory(company_id=self.company, title="Other")
        other.recruitment_managers.add(self.plain)
        self.assertRefused(self.add_candidate(self.client_of(self.plain)))
        self.assertFalse(self.added())

    def test_form_without_a_stage_is_refused_not_an_error(self):
        client = self.client_of(self.plain, "recruitment.add_candidate")
        for query in ("", "?stage_id=", "?stage_id=x", "?stage_id=987654"):
            self.assertRefused(client.get(reverse("add-candidate-to-stage") + query, **HX))

    # reading candidates -------------------------------------------------
    def test_contact_card_is_for_those_who_may_see_candidates(self):
        url = reverse("candidate-single-view", kwargs={"pk": self.candidate.pk})
        response = self.client_of(self.plain).get(url, **HX)
        self.assertRefused(response)
        self.assertNotContains(response, "9811122233")
        allowed = self.client_of(self.plain, "recruitment.view_candidate").get(url, **HX)
        self.assertContains(allowed, "asha.private@example.com")

    def test_candidate_lists_for_select_all(self):
        for name in ("candidate-select", "candidate-select-filter", "candidate-select-onboarding"):
            with self.subTest(name):
                url = reverse(name) + "?page=all"
                self.assertRefused(self.client_of(EmployeeFactory(company=self.company)).get(url, **HX))
                reader = EmployeeFactory(company=self.company)
                allowed = self.client_of(reader, "recruitment.view_candidate").get(url, **HX)
                self.assertIn(str(self.candidate.pk), allowed.json()["employee_ids"])

    def test_mail_preview_does_not_reveal_a_candidate(self):
        url = f"{reverse('get-mail-preview')}?candidate_id={self.candidate.pk}"
        body = {"body": "{{ instance.email }}"}
        refused = self.client_of(self.plain).post(url, body, **HX)
        self.assertRefused(refused)
        sender = self.client_of(self.plain, "recruitment.change_candidate")
        self.assertEqual(sender.post(url, body, **HX).status_code, 200)

    # changing things ----------------------------------------------------
    def test_document_request_needs_its_permission(self):
        url = reverse("candidate-document-request")
        data = {"title": "PAN", "candidate_id": [self.candidate.pk], "format": "any", "max_size": 5}
        self.assertRefused(self.client_of(self.plain).post(url, data, **HX))
        self.assertFalse(CandidateDocumentRequest.objects.entire().filter(title="PAN").exists())
        hr = self.client_of(self.plain, "recruitment.add_candidatedocumentrequest")
        hr.post(url, data, **HX)
        self.assertTrue(CandidateDocumentRequest.objects.entire().filter(title="PAN").exists())

    def test_question_order_needs_permission_to_change_the_survey(self):
        question = RecruitmentSurvey.objects.create(question="Why?", type="text", sequence=1)
        name = "update-question-order"
        data = {"question_id": question.pk, "new_position": 5}
        self.assertRefused(self.client_of(self.plain).post(reverse(name), data, **HX))
        question.refresh_from_db()
        self.assertEqual(question.sequence, 1)
        self.client_of(self.plain, "recruitment.change_recruitmentsurvey").post(reverse(name), data, **HX)
        question.refresh_from_db()
        self.assertNotEqual(question.sequence, 1)

    # a page left open --------------------------------------------------
    def test_pipeline_list_still_answers_after_its_kept_list_ran_out(self):
        client = self.client_of(
            self.plain, "recruitment.view_recruitment", "recruitment.view_candidate"
        )
        url = reverse(
            "candidate-lists-cbv",
            kwargs={"stage_id": self.stage.pk, "rec_id": self.recruitment.pk},
        )
        cache.clear()
        response = client.get(url, **HX)
        self.assertContains(response, "Asha Private")
