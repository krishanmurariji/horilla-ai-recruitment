"""
Findings of the hiring flow test of 29 December 2026: the suggested welcome note never greets the new hire
with somebody else's name, probation dates match the days the reviews are sent, assignees and HR are told
about tasks, documents and a finished portal, and pre-joining tasks are due before the person joins.
"""

import datetime
from types import SimpleNamespace

from dateutil.relativedelta import relativedelta
from django.core import mail
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from base.models import Company, Department, JobPosition, JobRole
from horilla.test_access_control import HX, AccessTestCase, grant, make_employee
from notifications.models import Notification
from onboarding import document_mails, mailers
from onboarding.models import CandidateChecklistTask, OnboardingCandidateDetail, TaskTemplate, TaskTemplateTask
from onboarding.stepper import _default_due_date, _last_saved_welcome_message, _save_checklist_tasks
from pms.models import Answer, Feedback, ProbationFeedbackCycle, Question, QuestionTemplate
from recruitment.models import Candidate, CandidateDocument, CandidateDocumentRequest, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class HiringFlowTestCase(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(company="Flow Co", address="x", country="x", state="x", city="x", zip="0")
        self.job = JobPosition.objects.create(
            job_position="Dev", department_id=Department.objects.create(department="Engineering")
        )
        self.recruitment = self.opening(self.company)
        self.today = timezone.localdate()
        self.neel = self.candidate("Neel Kapoor", joining_date=self.today + datetime.timedelta(days=5))
        grant(self.hr_user, "recruitment", "change_candidate", "view_candidate")

    def opening(self, company, **fields):
        recruitment = Recruitment.objects.create(title=f"Dev {company}", company_id=company, job_position_id=self.job, **fields)
        recruitment.open_positions.add(self.job)
        return recruitment

    def candidate(self, name, recruitment=None, **fields):
        return Candidate.objects.create(
            name=name, email=f"{name.replace(' ', '.').lower()}@example.com",
            recruitment_id=recruitment or self.recruitment, job_position_id=self.job, **fields,
        )

    def note(self, candidate, text):
        return OnboardingCandidateDetail.objects.create(
            candidate_id=candidate, welcome_message=text, welcome_message_updated_at=timezone.now()
        )

    def bells(self, user):
        return [n.verb for n in Notification.objects.filter(recipient=user)]


class WelcomeMessageTests(HiringFlowTestCase):
    def test_the_other_persons_name_becomes_this_one(self):
        self.note(self.candidate("Meera Nair"), "Welcome to the team, Meera! Meera Nair, we are glad.")
        self.assertEqual(
            _last_saved_welcome_message(self.neel), "Welcome to the team, Neel! Neel Kapoor, we are glad."
        )

    def test_a_note_still_naming_someone_else_is_not_suggested(self):
        self.note(self.candidate("Meera Nair"), "Welcome, Meera!")
        self.note(self.candidate("Karan Shah"), "Welcome, Meera!")
        self.assertEqual(_last_saved_welcome_message(self.neel), "")

    def test_a_note_without_a_name_is_kept(self):
        self.note(self.candidate("Meera Nair"), "Welcome aboard.\nSee you soon.")
        self.assertEqual(_last_saved_welcome_message(self.neel), "Welcome aboard.\nSee you soon.")

    def test_a_note_with_somebody_elses_date_is_not_suggested(self):
        for number, date in enumerate(("4 January", "Jan 4", "the 4th of January", "04/01/2027")):
            self.note(self.candidate(f"Hire{number} Nair"), f"We are glad you join us on {date}.")
            self.assertEqual(_last_saved_welcome_message(self.neel), "", date)

    def test_another_companys_note_is_not_used(self):
        other = Company.objects.create(company="Other", address="x", country="x", state="x", city="x", zip="0")
        self.note(self.candidate("Meera Nair", self.opening(other, start_date=self.today + datetime.timedelta(days=1))), "Welcome to Other.")
        self.assertEqual(_last_saved_welcome_message(self.neel), "")


class DueDateTests(SimpleTestCase):
    def due(self, phase, joins_in, days):
        today = timezone.localdate()
        joining = None if joins_in is None else today + datetime.timedelta(days=joins_in)
        due = _default_due_date(SimpleNamespace(joining_date=joining), phase, days)
        return None if due is None else (due - today).days

    def test_pre_joining_is_never_after_the_joining_date(self):
        self.assertEqual(self.due("pre_joining", 20, 7), 7)
        self.assertEqual(self.due("pre_joining", 5, 7), 5)
        self.assertEqual(self.due("pre_joining", None, 7), 7)
        self.assertEqual(self.due("pre_joining", -3, 7), 0)

    def test_later_phases_count_from_joining(self):
        self.assertEqual(self.due("post_joining", 5, 7), 12)
        self.assertIsNone(self.due("post_joining", 5, None))


class TaskNoticeTests(HiringFlowTestCase):
    def setUp(self):
        super().setUp()
        self.it_user, self.it = make_employee("flow.it")
        self.group = TaskTemplate.objects.create(title="Flow kit", phase="post_joining", company_id=self.company)
        self.tasks = [TaskTemplateTask.objects.create(template_id=self.group, title=t) for t in ("Laptop", "Badge")]
        OnboardingCandidateDetail.objects.create(candidate_id=self.neel, furthest_step_key="finalize")

    def save(self, assignee):
        data = {"task_id": [str(t.pk) for t in self.tasks]}
        data.update({f"assignee_{t.pk}": str(assignee.pk) for t in self.tasks})
        from django.http import QueryDict

        post = QueryDict(mutable=True)
        for key, value in data.items():
            post.setlist(key, value if isinstance(value, list) else [value])
        _save_checklist_tasks(SimpleNamespace(POST=post), self.neel, "post_joining")

    def test_finishing_the_configuration_sends_one_notice_per_person(self):
        self.save(self.it)
        self.assertEqual((self.bells(self.it_user), mail.outbox), ([], []))
        client = self.client_for(self.hr_user)
        url = reverse("onboarding-stepper-finalize", args=[self.neel.pk])
        client.post(url)
        client.post(url)  # finishing again tells nobody twice
        self.assertEqual(self.bells(self.it_user), ["You have 2 onboarding tasks for Neel Kapoor"])
        self.assertEqual(len(mail.outbox), 1)
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("Laptop", html)
        self.assertIn("Badge", html)

    def test_afterwards_only_a_new_assignee_is_told(self):
        self.save(self.it)
        OnboardingCandidateDetail.objects.filter(candidate_id=self.neel).update(configuration_finalized_at=timezone.now())
        self.neel = Candidate.objects.get(pk=self.neel.pk)
        self.save(self.it)
        self.assertEqual(self.bells(self.it_user), [])
        other_user, other = make_employee("flow.other")
        self.save(other)
        self.assertEqual(self.bells(self.it_user), [])
        self.assertEqual(self.bells(other_user), ["You have 2 onboarding tasks for Neel Kapoor"])


class HrNoticeTests(HiringFlowTestCase):
    def test_a_submitted_document_rings_the_requesters_bell(self):
        request = CandidateDocumentRequest.objects.create(title="PAN", format="any")
        CandidateDocumentRequest.objects.filter(pk=request.pk).update(created_by=self.hr_user)
        request.refresh_from_db()
        document = CandidateDocument(title="PAN", candidate_id=self.neel, document_request_id=request)
        document_mails.notify_document_submitted(document, "https://hr.test/onboarding/")
        bell = Notification.objects.get(recipient=self.hr_user)
        self.assertEqual(bell.verb, "Neel Kapoor has submitted PAN")
        self.assertEqual((bell.data["label"], bell.data["redirect"]), ("Neel Kapoor", "/onboarding/"))

    def test_a_finished_portal_tells_who_set_it_up_and_the_heads_once_each(self):
        detail = OnboardingCandidateDetail.objects.create(candidate_id=self.neel)
        OnboardingCandidateDetail.objects.filter(pk=detail.pk).update(created_by=self.hr_user)
        head_user, head = make_employee("flow.head")
        self.recruitment.recruitment_heads.add(head, self.hr_user.employee_get)
        mailers.notify_portal_completed(Candidate.objects.get(pk=self.neel.pk), "https://hr.test/employee/1/")
        for user in (self.hr_user, head_user):
            self.assertEqual(self.bells(user), ["Neel Kapoor has completed the onboarding portal"])
        self.assertEqual(len(mail.outbox), 2)


class ProbationTests(HiringFlowTestCase):
    def setUp(self):
        super().setUp()
        self.neel.probation_end = self.neel.joining_date + relativedelta(months=3)
        self.neel.save()
        self.dates = [self.neel.joining_date + relativedelta(months=i) for i in (1, 2, 3)]
        self.questions = QuestionTemplate.objects.create(question_template="Flow probation")
        Question.objects.create(question="How is it going?", question_type="1", template_id=self.questions)
        self.buddy_user, self.buddy = make_employee("flow.buddy")
        self.lead_user, self.lead = make_employee("flow.lead")

    def test_the_promised_dates_are_the_days_reviews_are_sent(self):
        client = self.client_for(self.hr_user)
        OnboardingCandidateDetail.objects.create(candidate_id=self.neel, portal_sent_at=timezone.now())
        url = reverse("onboarding-probation-feedback-setup", args=[self.neel.pk])
        self.assertEqual(client.get(url, **HX).context["cycle_dates"], self.dates)
        page = client.post(url, {
            "reporting_manager_id": self.lead.pk, "buddy_id": self.buddy.pk, "question_template_id": self.questions.pk,
            "employee_question_template_id": self.questions.pk, "search_url": "/onboarding/x/", "view_id": "cards",
        }, **HX).content.decode()
        cycle = ProbationFeedbackCycle.objects.get(candidate_id=self.neel)
        self.assertEqual(cycle.cycle_dates(), self.dates)
        self.assertIn(self.dates[0].strftime("%b %d, %Y"), mail.outbox[0].alternatives[0][0])
        # one refresh of the list, not two racing each other
        self.assertEqual(page.count("htmx.ajax("), 1)
        self.assertIn("else {", page)

    def feedback(self):
        neel_user, neel = make_employee("flow.neel")
        feedback = Feedback.objects.create(
            review_cycle="Probation Review - Month 1", employee_id=neel, manager_id=self.lead,
            question_template_id=self.questions, employee_question_template_id=self.questions,
            start_date=self.today, end_date=self.today + datetime.timedelta(days=7),
        )
        return feedback, neel_user

    def test_a_review_closes_with_the_last_answer_and_not_before(self):
        feedback, neel_user = self.feedback()
        question = self.questions.question.get()
        for user, status in ((self.lead_user, "On Track"), (neel_user, "Closed")):
            client = self.client_for(user)
            client.get(reverse("feedback-answer-get", args=[feedback.pk]))
            client.post(reverse("feedback-answer-post", args=[feedback.pk]), {f"answer{question.pk}": "Well"})
            feedback.refresh_from_db()
            self.assertEqual(feedback.status, status)
        self.assertEqual(Answer.objects.filter(feedback_id=feedback).count(), 2)

    def test_opening_the_questions_changes_nothing(self):
        feedback, _neel_user = self.feedback()
        before = feedback.status
        self.client_for(self.lead_user).get(reverse("feedback-answer-get", args=[feedback.pk]))
        feedback.refresh_from_db()
        self.assertEqual(feedback.status, before)


class BasicDetailsTests(HiringFlowTestCase):
    def percent(self):
        page = self.client_for(self.hr_user).get(reverse("onboarding-candidate-card-view"), **HX)
        return next(c for c in page.context["queryset"] if c.pk == self.neel.pk).basic_details_pct

    def test_a_job_role_only_counts_where_there_are_roles(self):
        grant(self.hr_user, "onboarding", "view_onboardingstage", "view_candidatestage")
        self.hr_user.is_superuser = True
        self.hr_user.save()
        Candidate.objects.filter(pk=self.neel.pk).update(hired=True)
        OnboardingCandidateDetail.objects.create(candidate_id=self.neel)
        without_roles = self.percent()  # 2 of 9
        self.assertEqual(without_roles, 22)
        JobRole.objects.create(job_position_id=self.job, job_role="Backend")
        self.assertEqual(self.percent(), 20)  # 2 of 10
