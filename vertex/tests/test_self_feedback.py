"""
vertex/tests/test_self_feedback.py

Self feedback (switches, who writes, who reads, sending back, the reminder) and the quarterly feedback forms by role:
their questions, how answers become the six competency scores, and Settings > Vertex > Quarterly Feedback.
"""

from datetime import date, datetime

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from base.models import Department, JobPosition
from employee.models import EmployeeWorkInformation
from vertex import access, feedback_forms, jobs, performance
from vertex.forms_performance import self_feedback_periods
from vertex.models import (
    Feedback,
    FeedbackAnswer,
    FeedbackFormTemplate,
    FeedbackStatus,
    SelfFeedback,
    SelfFeedbackStatus,
)
from vertex.tests.test_performance import CATEGORY_KEYS, feedback_post
from vertex.tests.test_projects import HX, VertexTestBase, grant, make_employee

SELF, MANAGER, RATING, TEXT = feedback_forms.SELF, feedback_forms.MANAGER, feedback_forms.RATING, feedback_forms.TEXT
Question = feedback_forms.Question
FIXED = [key for key in CATEGORY_KEYS if key != "client"]


def at(*parts):
    return timezone.make_aware(datetime(*parts))


def set_work(employee, manager=None, position=None):
    values = {"reporting_manager_id": manager}
    if position is not None:
        values.update(job_position_id=position, department_id=position.department_id)
    EmployeeWorkInformation.objects.update_or_create(employee_id=employee, defaults=values)


def save_form(role, variant, *questions):
    """A role's form from (name, type, competency, N/A allowed) tuples."""
    template = FeedbackFormTemplate.objects.create(role=role, variant=variant)
    for position, (name, kind, competency, allow_na) in enumerate(questions):
        template.questions.create(
            name=name, question_type=kind, competency=competency, allow_na=allow_na, position=position
        )
    return template


DEV_MANAGER_FORM = (
    ("Code quality", RATING, "technical", False),
    ("System design", RATING, "technical", True),
    ("Ships on time", RATING, "delivery", False),
    ("Helps the team", RATING, "collaboration", False),
    ("Owns the work", RATING, "accountability", False),
    ("Is reachable", RATING, "availability", False),
    ("One thing to try next quarter", TEXT, "", False),
)


class QuestionTests(SimpleTestCase):
    """Turning answers into the six scores."""

    questions = [
        Question("q0", "A", RATING, "technical", False, ""), Question("q1", "B", RATING, "technical", True, ""),
        Question("q2", "C", RATING, "delivery", False, ""), Question("q3", "D", TEXT, "", False, ""),
        Question("q4", "E", RATING, "client", True, ""),
    ]

    def scores(self, **answers):
        return {key: rest for key, *rest in feedback_forms.competency_scores(self.questions, answers)}

    def test_a_competency_is_the_average_of_its_questions(self):
        found = self.scores(q0=(5, False, "x"), q1=(2, False, "y"), q2=(3, False, ""), q4=(4, False, ""))
        self.assertEqual(found["technical"], [70, False, "x\ny"])
        self.assertEqual(found["delivery"], [60, False, ""])
        self.assertEqual(found["client"], [80, False, ""])
        self.assertNotIn("availability", found)  # nothing asked about it

    def test_not_applicable_questions_drop_out(self):
        found = self.scores(q0=(5, False, ""), q1=(None, True, ""), q2=(3, False, ""), q4=(None, True, ""))
        self.assertEqual(found["technical"], [100, False, ""])
        self.assertEqual(found["client"], [0, True, ""])

    def test_a_half_rated_competency_has_no_score_yet(self):
        self.assertNotIn("technical", self.scores(q0=(5, False, "")))

    def test_the_built_in_manager_form_is_the_six_competencies(self):
        self.assertEqual([q.key for q in feedback_forms.built_in(MANAGER)], CATEGORY_KEYS)
        self.assertEqual([q.key for q in feedback_forms.built_in(MANAGER) if q.allow_na], ["client"])

    def test_both_built_in_forms_pass_the_rules_of_the_editor(self):
        for variant in (SELF, MANAGER):
            self.assertEqual(feedback_forms.form_errors(feedback_forms.built_in(variant), variant), [])

    def test_quarters(self):
        self.assertEqual(performance.previous_quarter(date(2026, 12, 24)), "2026-Q3")
        self.assertEqual(performance.previous_quarter(date(2027, 1, 1)), "2026-Q4")
        self.assertEqual(performance.quarter_of("2026-10"), "2026-Q4")
        self.assertEqual(performance.quarter_of("2026-q2"), "2026-Q2")
        self.assertIsNone(performance.quarter_of("junk"))


class SelfFeedbackBase(VertexTestBase):
    """A developer who may write self feedback, their manager, HR, and people who should see nothing."""

    def setUp(self):
        super().setUp()
        self.dev = make_employee("Deva", "deva@sf.example", "9500000001")
        self.manager = make_employee("Mira", "mira@sf.example", "9500000002")
        self.hr = make_employee("Hema", "hema@sf.example", "9500000003")
        self.other = make_employee("Omar", "omar@sf.example", "9500000004")
        self.colleague = make_employee("Cody", "cody@sf.example", "9500000005")
        department = Department.objects.create(department="SF Engineering")
        self.position = JobPosition.objects.create(job_position="SF Developer", department_id=department)
        set_work(self.dev, self.manager, self.position)
        set_work(self.colleague, self.other)
        grant(self.dev, "view_selffeedback", "add_selffeedback", "view_myperformance")
        grant(self.manager, "view_feedback", "add_feedback", "change_feedback")
        grant(self.hr, "view_feedback", "change_feedbackapproval")
        self.quarter = performance.current_quarter()
        feedback_forms.save_switches(True, True)

    def post_data(self, questions=None, **extra):
        """A complete self feedback for the built-in form (or ``questions``)."""
        questions = questions or feedback_forms.built_in(SELF)
        data = {"period": self.quarter, "summary": "A good quarter.", "form_token": feedback_forms.token(questions)}
        for q in questions:
            data.update({f"score_{q.key}": 3, f"comment_{q.key}": "note"} if q.type == RATING else {f"text_{q.key}": "words"})
        data.update(extra)
        return data

    def write(self, employee=None, **extra):
        return self.login(employee or self.dev).post(reverse("vertex-self-feedback-new"), self.post_data(**extra), **HX)

    def submitted(self, employee=None, period=None, stars=3):
        item = SelfFeedback.objects.create(
            employee=employee or self.dev, period=period or self.quarter, status=SelfFeedbackStatus.SUBMITTED,
            summary="My own words", submitted_at=timezone.now(),
        )
        questions = feedback_forms.built_in(SELF)
        feedback_forms.store_answers(item.answers, questions, {q.key: (stars, False, "") for q in questions if q.type == RATING})
        return item

    def status_of(self, employee, url):
        return self.login(employee).get(url).status_code

    def assertRefused(self, client, url):
        """A modal nobody may open answers with the "no permission" page, not with the form."""
        page = client.get(url, **HX)
        self.assertTemplateUsed(page, "decorator_404.html")
        self.assertNotContains(page, "form_token")

    def told(self, employee):
        return [n.verb for n in Notification.objects.filter(recipient=employee.employee_user_id)]


class WritingTests(SelfFeedbackBase):
    def test_a_draft_is_kept_with_every_question_and_nobody_is_told(self):
        response = self.write(score_q0="", summary="")
        self.assertContains(response, "window.location.href")
        item = SelfFeedback.objects.get()
        self.assertEqual((item.employee, item.period, item.status), (self.dev, self.quarter, "draft"))
        self.assertEqual(item.answers.count(), 9)  # six ratings and three written answers
        self.assertIsNone(item.answers.first().rating)
        self.assertEqual(self.told(self.manager) + self.told(self.hr), [])

    def test_submitting_needs_every_rating_and_the_summary(self):
        response = self.write(score_q1="", summary=" ", submit_now="on")
        self.assertContains(response, "Rate every applicable competency before submitting.")
        self.assertContains(response, "Write a few words about your quarter before submitting.")
        self.assertFalse(SelfFeedback.objects.exists())

    def test_submitting_tells_the_manager_and_hr_and_locks_it(self):
        self.write(submit_now="on", score_q3="", na_q3="on")  # client communication does not apply
        item = SelfFeedback.objects.get()
        self.assertEqual(item.status, SelfFeedbackStatus.SUBMITTED)
        self.assertIsNotNone(item.submitted_at)
        self.assertTrue(item.answers.get(position=3).not_applicable)
        self.assertEqual(len(self.told(self.manager)), 1)
        self.assertEqual(len(self.told(self.hr)), 1)
        self.assertEqual(self.told(self.other), [])
        client = self.login(self.dev)
        self.assertRefused(client, item.get_update_url())
        client.post(item.get_update_url(), self.post_data(summary="Changed"), **HX)
        item.refresh_from_db()
        self.assertEqual(item.summary, "A good quarter.")

    def test_the_manager_is_not_told_when_managers_may_not_read(self):
        feedback_forms.save_switches(True, False)
        self.write(submit_now="on")
        self.assertEqual(self.told(self.manager), [])
        self.assertEqual(len(self.told(self.hr)), 1)

    def test_one_per_quarter(self):
        self.write()
        again = self.write(summary="A second one")  # from a second tab: this quarter is no longer in the list
        self.assertContains(again, "You already have self feedback for this quarter")
        self.assertContains(again, "A second one")
        self.assertRegex(again.content.decode(), r'<option value=""\s+selected')  # the other quarter is not picked instead
        self.assertEqual(SelfFeedback.objects.count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SelfFeedback.objects.create(employee=self.dev, period=self.quarter)

    def test_only_this_quarter_and_the_last_can_be_written(self):
        self.write(period="2020-Q1")
        self.assertFalse(SelfFeedback.objects.exists())
        self.write(period=performance.previous_quarter())
        self.write()
        self.assertEqual(SelfFeedback.objects.count(), 2)
        self.assertRefused(self.login(self.dev), reverse("vertex-self-feedback-new"))

    def test_a_new_quarter_first_offers_the_one_that_just_ended(self):
        for today, expected in (
            (date(2026, 12, 31), ["2026-Q4", "2026-Q3"]), (date(2027, 1, 1), ["2026-Q4", "2027-Q1"]),
            (date(2027, 1, 31), ["2026-Q4", "2027-Q1"]), (date(2027, 2, 1), ["2027-Q1", "2026-Q4"]),
        ):
            self.assertEqual(self_feedback_periods(self.dev, today), expected, today)
        SelfFeedback.objects.create(employee=self.dev, period="2026-Q4")
        self.assertEqual(self_feedback_periods(self.dev, date(2027, 1, 1)), ["2027-Q1"])

    def test_the_manager_and_report_forms_first_suggest_the_quarter_that_just_ended(self):
        from unittest import mock

        grant(self.hr, "add_performancereport", "view_performancereport")
        for today, expected in (
            (date(2026, 12, 31), "2026-Q4"), (date(2027, 1, 1), "2026-Q4"), (date(2027, 1, 31), "2026-Q4"),
            (date(2027, 2, 1), "2027-Q1"), (date(2027, 4, 1), "2027-Q1"),
        ):
            with mock.patch("vertex.performance.timezone.localdate", return_value=today):
                for employee, url in ((self.manager, "vertex-feedback-new"), (self.hr, "vertex-performance-generate")):
                    page = self.login(employee).get(reverse(url), **HX)
                    self.assertEqual(page.context["form"]["period"].value(), expected, (url, today))
                # opened from a self feedback, the quarter of that one wins
                page = self.login(self.manager).get(reverse("vertex-feedback-new") + "?period=2026-Q2", **HX)
                self.assertEqual(page.context["form"]["period"].value(), "2026-Q2")

    def test_the_quarter_shows_its_months_and_can_be_corrected_until_it_is_submitted(self):
        self.write()
        item, client = SelfFeedback.objects.get(), self.login(self.dev)
        page = client.get(item.get_update_url(), **HX)
        self.assertEqual(page.context["form"]["period"].value(), self.quarter)  # its own, whatever today suggests
        self.assertRegex(page.content.decode(), rf"{self.quarter} \([A-Z][a-z]+ - [A-Z][a-z]+\)")
        client.post(item.get_update_url(), self.post_data(period=performance.previous_quarter(), submit_now="on"), **HX)
        item.refresh_from_db()
        self.assertEqual((item.period, item.status, item.answers.count()), (performance.previous_quarter(), "submitted", 9))
        self.login(self.hr).post(reverse("vertex-self-feedback-send-back", args=[item.pk]), {"reason": "Wrong quarter"})
        client.post(item.get_update_url(), self.post_data(submit_now="on"), **HX)
        item.refresh_from_db()
        self.assertEqual((item.period, item.status), (self.quarter, "submitted"))

    def test_it_cannot_be_moved_to_a_quarter_that_is_taken(self):
        taken = self.submitted(period=performance.previous_quarter())
        self.write()
        item = SelfFeedback.objects.exclude(pk=taken.pk).get()
        page = self.login(self.dev).post(item.get_update_url(), self.post_data(period=taken.period), **HX)
        self.assertTrue(page.context["form"].errors["period"])
        item.refresh_from_db()
        self.assertEqual(item.period, self.quarter)

    def test_the_draft_can_be_changed_and_submitted_from_its_page(self):
        self.write(score_q0="")
        item, client = SelfFeedback.objects.get(), self.login(self.dev)
        client.post(reverse("vertex-self-feedback-submit", args=[item.pk]))
        item.refresh_from_db()
        self.assertEqual(item.status, "draft")  # one rating is missing
        client.post(item.get_update_url(), self.post_data(score_q0=5), **HX)
        client.post(reverse("vertex-self-feedback-submit", args=[item.pk]))
        item.refresh_from_db()
        self.assertEqual((item.status, item.answers.first().rating), ("submitted", 5))

    def test_the_average_is_rounded_once(self):
        self.write(score_q0=4, score_q1=4, score_q2=4, score_q3=3, score_q4=4, score_q5=4)
        item = SelfFeedback.objects.get()
        self.assertEqual(item.get_average_display(), "3.8 / 5")  # 3.83; rounding to 77% first would show 3.9
        self.assertContains(self.login(self.dev).get(item.get_absolute_url()), "3.8 / 5")

    def test_the_permission_is_needed_to_write(self):
        self.write(self.other)
        grant(self.other, "view_selffeedback")  # may open the page, not write
        self.write(self.other)
        self.assertFalse(SelfFeedback.objects.exists())
        self.assertEqual(self.status_of(self.other, reverse("vertex-my-self-feedback")), 200)

    def test_nobody_writes_for_someone_else(self):
        self.write()
        item = SelfFeedback.objects.get()
        grant(self.colleague, "add_selffeedback")
        for person in (self.colleague, self.manager, self.hr):
            client = self.login(person)
            client.post(item.get_update_url(), self.post_data(summary="Mine now"), **HX)
            client.post(reverse("vertex-self-feedback-submit", args=[item.pk]))
        item.refresh_from_db()
        self.assertEqual((item.summary, item.status), ("A good quarter.", "draft"))

    def test_switched_off_nothing_can_be_written_but_the_old_ones_stay_readable(self):
        draft = SelfFeedback.objects.create(employee=self.dev, period=self.quarter, summary="Draft")
        old = self.submitted(period="2026-Q1")
        feedback_forms.save_switches(False, True)
        client = self.login(self.dev)
        self.assertRefused(client, reverse("vertex-self-feedback-new"))
        self.assertRefused(client, draft.get_update_url())
        client.post(reverse("vertex-self-feedback-submit", args=[draft.pk]))
        draft.refresh_from_db()
        self.assertEqual(draft.status, "draft")
        self.assertEqual(client.get(old.get_absolute_url()).status_code, 200)
        self.assertContains(client.get(reverse("vertex-my-self-feedback")), "switched off")

    def test_a_form_that_hr_changed_while_it_was_open_is_asked_again(self):
        stale = self.post_data()
        save_form("SF Developer", SELF, ("What went well?", TEXT, "", False), ("My code", RATING, "technical", False))
        response = self.login(self.dev).post(reverse("vertex-self-feedback-new"), stale, **HX)
        self.assertContains(response, "The questions of this form have changed")
        self.assertContains(response, "What went well?")
        self.assertFalse(SelfFeedback.objects.exists())

    def test_a_draft_keeps_its_questions_when_hr_changes_the_form(self):
        self.write()
        save_form("SF Developer", SELF, ("Brand new question", RATING, "", False))
        item = SelfFeedback.objects.get()
        page = self.login(self.dev).get(item.get_update_url(), **HX)
        self.assertNotContains(page, "Brand new question")
        self.assertContains(page, "Key achievements this quarter")


class ReadingTests(SelfFeedbackBase):
    def test_a_draft_is_private(self):
        item = SelfFeedback.objects.create(employee=self.dev, period=self.quarter, summary="Private words")
        self.assertEqual(self.status_of(self.dev, item.get_absolute_url()), 200)
        for person in (self.manager, self.hr, self.other):
            self.assertEqual(self.status_of(person, item.get_absolute_url()), 404)

    def test_a_submitted_one_is_read_by_hr_and_the_reporting_manager_only(self):
        item = self.submitted()
        reader = make_employee("Rita", "rita@sf.example", "9500000006")
        grant(reader, "view_allselffeedback")  # on its own, without any other permission
        for person in (self.dev, self.manager, self.hr, reader):
            self.assertEqual(self.status_of(person, item.get_absolute_url()), 200, person)
        for person in (self.other, self.colleague):  # another team's manager, and a colleague
            self.assertEqual(self.status_of(person, item.get_absolute_url()), 404, person)

    def test_the_second_switch_closes_it_to_managers(self):
        item = self.submitted()
        feedback_forms.save_switches(True, False)
        self.assertEqual(self.status_of(self.manager, item.get_absolute_url()), 404)
        self.assertNotEqual(self.status_of(self.manager, reverse("vertex-self-feedback")), 200)
        self.assertEqual(self.status_of(self.hr, item.get_absolute_url()), 200)
        self.assertEqual(self.status_of(self.dev, item.get_absolute_url()), 200)

    def test_reloading_the_page_after_it_was_closed_ends_on_the_home_page(self):
        url, client = reverse("vertex-self-feedback"), self.login(self.manager)
        reload = {"HTTP_REFERER": f"https://testserver{url}"}  # https outside, http behind the proxy
        self.assertEqual(client.get(url, **reload).status_code, 200)
        feedback_forms.save_switches(True, False)
        self.assertEqual(client.get(url, **reload).url, "/")  # not to the same page again, without end
        goals = "http://testserver/vertex/goals/"
        self.assertEqual(client.get(url, HTTP_REFERER=goals).url, goals)

    def test_the_lists(self):
        self.submitted()
        self.submitted(self.colleague)
        url = reverse("vertex-self-feedback-list")
        page = self.login(self.manager).get(url, **HX)
        self.assertContains(page, "Deva")
        self.assertNotContains(page, "Cody")
        page = self.login(self.hr).get(url, **HX)
        self.assertContains(page, "Deva")
        self.assertContains(page, "Cody")
        self.assertNotEqual(self.status_of(self.dev, url), 200)
        mine = self.login(self.dev).get(reverse("vertex-my-self-feedback-list"), **HX)
        self.assertContains(mine, self.quarter)

    def test_every_page_opens_for_whoever_it_is_for(self):
        self.submitted()
        for person, names in (
            (self.dev, ("vertex-my-self-feedback", "vertex-my-self-feedback-nav", "vertex-my-self-feedback-list")),
            (self.hr, ("vertex-self-feedback", "vertex-self-feedback-nav", "vertex-self-feedback-list")),
        ):
            client = self.login(person)
            for name in names:
                self.assertEqual(client.get(reverse(name), **HX).status_code, 200, name)

    def test_hr_sends_it_back_and_the_person_submits_again(self):
        item, hr = self.submitted(), self.login(self.hr)
        url = reverse("vertex-self-feedback-send-back", args=[item.pk])
        hr.post(url, {"reason": " "})
        item.refresh_from_db()
        self.assertEqual(item.status, "submitted")
        hr.post(url, {"reason": "Add an example"})
        item.refresh_from_db()
        self.assertEqual((item.status, item.revision_reason), ("revision_requested", "Add an example"))
        self.assertIn("Add an example", self.told(self.dev)[0])
        self.assertEqual(self.status_of(self.manager, item.get_absolute_url()), 404)  # until it is back
        self.login(self.dev).post(item.get_update_url(), self.post_data(submit_now="on"), **HX)
        item.refresh_from_db()
        self.assertEqual((item.status, item.revision_reason), ("submitted", ""))

    def test_only_hr_sends_back_and_never_their_own(self):
        item, own = self.submitted(), self.submitted(self.hr)
        self.login(self.manager).post(reverse("vertex-self-feedback-send-back", args=[item.pk]), {"reason": "No"})
        self.login(self.hr).post(reverse("vertex-self-feedback-send-back", args=[own.pk]), {"reason": "No"})
        for found in (item, own):
            found.refresh_from_db()
            self.assertEqual(found.status, "submitted")

    def test_opening_an_action_link_changes_nothing(self):
        item = self.submitted()
        self.login(self.hr).get(reverse("vertex-self-feedback-send-back", args=[item.pk]))
        item.refresh_from_db()
        self.assertEqual(item.status, "submitted")


class NeverAScoreTests(SelfFeedbackBase):
    """Self ratings never change a score, and the manager's side never leaks through them."""

    def manager_feedback(self, **extra):
        return Feedback.objects.create(
            author=self.manager, subject=self.dev, period=self.quarter, constructive_summary="S",
            internal_notes="Hidden note", **extra,
        )

    def test_a_report_is_the_same_with_and_without_self_feedback(self):
        feedback = self.manager_feedback(status=FeedbackStatus.PUBLISHED)
        for key in CATEGORY_KEYS:
            feedback.category_scores.create(category=key, score=80)
        before = performance.generate_report(self.dev, "quarterly", self.quarter)
        numbers = [(c.category, c.score) for c in before.category_scores.order_by("category")]
        score = before.overall_score
        self.submitted(stars=1)
        after = performance.generate_report(self.dev, "quarterly", self.quarter)
        self.assertEqual([(c.category, c.score) for c in after.category_scores.order_by("category")], numbers)
        self.assertEqual(after.overall_score, score)

    def test_low_self_ratings_start_no_improvement_plan(self):
        from vertex.models import Pip

        self.write(submit_now="on", **{f"score_q{i}": 1 for i in range(6)})
        self.assertEqual(SelfFeedback.objects.get().status, "submitted")
        self.assertFalse(Pip.objects.exists())
        self.assertFalse(Feedback.objects.exists())

    def test_the_feedback_page_shows_both_ratings_to_those_who_may_read_them(self):
        feedback = self.manager_feedback(status=FeedbackStatus.SUBMITTED)
        self.assertContains(self.login(self.manager).get(feedback.get_absolute_url()), "Not submitted for this quarter.")
        self.submitted()
        for person in (self.manager, self.hr):
            page = self.login(person).get(feedback.get_absolute_url())
            self.assertContains(page, "own rating")
            self.assertContains(page, "My own words")
        feedback_forms.save_switches(True, False)
        page = self.login(self.manager).get(feedback.get_absolute_url())
        self.assertNotContains(page, "own rating")
        self.assertNotContains(page, "My own words")
        self.assertNotContains(page, "Not submitted for this quarter.")

    def test_the_employee_sees_nothing_of_the_managers_side(self):
        feedback, item = self.manager_feedback(status=FeedbackStatus.SUBMITTED), self.submitted()
        client = self.login(self.dev)
        self.assertNotEqual(client.get(feedback.get_absolute_url()).status_code, 200)
        page = client.get(item.get_absolute_url())
        self.assertNotContains(page, "Hidden note")
        self.assertNotContains(page, reverse("vertex-feedback-new"))

    def test_write_feedback_opens_the_form_about_that_person_and_quarter(self):
        item, client = self.submitted(), self.login(self.manager)
        page = client.get(item.get_absolute_url())
        self.assertContains(page, "Write feedback")
        form = client.get(page.context["feedback_url"], **HX).context["form"]
        self.assertEqual(str(form["subject"].value()), str(self.dev.pk))
        self.assertEqual(form["period"].value(), self.quarter)


class ManagerFormTests(SelfFeedbackBase):
    """Feedback on the manager form of a role."""

    def setUp(self):
        super().setUp()
        self.template = save_form("sf developer", MANAGER, *DEV_MANAGER_FORM)  # the role's case does not matter
        self.questions = feedback_forms.resolve_form("SF Developer", MANAGER)["questions"]
        self.client_ = self.login(self.manager)

    def data(self, **extra):
        data = feedback_post(self.dev, form_token=feedback_forms.token(self.questions))
        for key in CATEGORY_KEYS:
            del data[f"score_{key}"], data[f"comment_{key}"]
        data.update({f"score_q{i}": 4 for i in range(6)}, text_q6="Mentor a junior")
        data.update(extra)
        return data

    def test_its_questions_are_asked_and_become_the_competency_scores(self):
        page = self.client_.get(reverse("vertex-feedback-new"), {"subject": self.dev.pk}, **HX)
        self.assertContains(page, "System design")
        self.client_.post(reverse("vertex-feedback-new"), self.data(score_q0=5, score_q1=2, submit_now="on"), **HX)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.status, FeedbackStatus.SUBMITTED)
        scores = {c.category: c.score for c in feedback.category_scores.all()}
        self.assertEqual(scores, {"technical": 70, **{k: 80 for k in FIXED if k != "technical"}})
        self.assertEqual(feedback.answers.count(), 7)
        page = self.client_.get(feedback.get_absolute_url())
        self.assertContains(page, "System design")
        self.assertContains(page, "Mentor a junior")

    def test_every_applicable_rating_is_needed_to_submit(self):
        self.client_.post(reverse("vertex-feedback-new"), self.data(score_q2="", submit_now="on"), **HX)
        self.assertFalse(Feedback.objects.exists())
        self.client_.post(reverse("vertex-feedback-new"), self.data(score_q2=""), **HX)
        feedback = Feedback.objects.get()
        self.client_.post(reverse("vertex-feedback-submit", args=[feedback.pk]))
        feedback.refresh_from_db()
        self.assertEqual(feedback.status, FeedbackStatus.DRAFT)
        self.assertContains(self.client_.get(feedback.get_absolute_url()), "Ships on time")

    def test_a_started_feedback_keeps_its_questions(self):
        self.client_.post(reverse("vertex-feedback-new"), self.data(), **HX)
        feedback = Feedback.objects.get()
        self.template.questions.filter(name="System design").delete()
        page = self.client_.get(reverse("vertex-feedback-edit", args=[feedback.pk]), **HX)
        self.assertContains(page, "System design")
        self.client_.post(reverse("vertex-feedback-edit", args=[feedback.pk]), self.data(score_q1=1), **HX)
        self.assertEqual(feedback.category_scores.get(category="technical").score, 50)

    def test_people_of_other_roles_keep_the_built_in_form(self):
        self.client_.post(reverse("vertex-feedback-new"), feedback_post(self.other), **HX)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.category_scores.count(), 6)
        self.assertFalse(FeedbackAnswer.objects.exists())

    def test_picking_a_person_with_another_form_shows_its_questions_and_saves_nothing(self):
        built_in = feedback_forms.token(feedback_forms.built_in(MANAGER))
        url = reverse("vertex-feedback-new") + "?questions=1"
        typed = feedback_post(self.dev, form_token=built_in, constructive_summary="Typed before")
        page = self.client_.post(url, typed, **HX)
        self.assertContains(page, "System design")
        self.assertContains(page, "Typed before")
        # saving posts to the plain address: with "questions" still in it, it would only show the questions again
        self.assertContains(page, f'hx-post="{reverse("vertex-feedback-new")}?"')
        same = self.client_.post(url, feedback_post(self.other, form_token=built_in), **HX)
        self.assertEqual(same.status_code, 204)  # the right questions are on the screen already
        self.assertFalse(Feedback.objects.exists())

    def test_answers_to_another_roles_questions_are_never_saved(self):
        built_in = feedback_forms.token(feedback_forms.built_in(MANAGER))
        page = self.client_.post(reverse("vertex-feedback-new"), feedback_post(self.dev, form_token=built_in), **HX)
        self.assertContains(page, "The questions of this form have changed")
        self.assertFalse(Feedback.objects.exists())

    def test_moving_a_draft_to_another_role_swaps_the_questions(self):
        self.client_.post(reverse("vertex-feedback-new"), self.data(), **HX)
        feedback = Feedback.objects.get()
        moved = feedback_post(self.other, form_token=feedback_forms.token(feedback_forms.built_in(MANAGER)))
        self.client_.post(reverse("vertex-feedback-edit", args=[feedback.pk]), moved, **HX)
        feedback.refresh_from_db()
        self.assertEqual(feedback.subject, self.other)
        self.assertEqual((feedback.answers.count(), feedback.category_scores.count()), (0, 6))

    def test_the_report_uses_the_competency_scores(self):
        self.client_.post(reverse("vertex-feedback-new"), self.data(period=self.quarter), **HX)
        Feedback.objects.update(status=FeedbackStatus.PUBLISHED)
        report = performance.generate_report(self.dev, "quarterly", self.quarter)
        self.assertEqual(report.category_scores.count(), 6)


class SettingsPageTests(SelfFeedbackBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("vertex-feedback-settings")

    def rows(self, questions, **extra):
        data = {"action": "save", "role": "SF Developer", "variant": MANAGER}
        for i, (name, kind, competency, allow_na) in enumerate(questions):
            data.update({f"name_{i}": name, f"type_{i}": str(kind), f"competency_{i}": competency})
            if allow_na:
                data[f"na_{i}"] = "on"
        data.update(extra)
        return data

    def person(self, *codenames):
        number = 9510000000 + SettingsPageTests.made
        SettingsPageTests.made += 1
        employee = make_employee(f"Set{number}", f"s{number}@sf.example", str(number))
        if codenames:
            grant(employee, *codenames)
        return self.login(employee)

    made = 0

    def test_only_the_two_permissions_open_it(self):
        self.assertNotEqual(self.person("change_feedbackapproval", "add_feedbackformtemplate").get(self.url).status_code, 200)
        self.assertEqual(self.person("change_feedbacksetting").get(self.url).status_code, 200)
        self.assertEqual(self.person("view_feedbackformtemplate").get(self.url).status_code, 200)

    def test_the_switches(self):
        client = self.person("change_feedbacksetting")
        client.post(self.url, {"action": "switches"})
        self.assertEqual((feedback_forms.self_feedback_on(), feedback_forms.manager_reads_self()), (False, False))
        client.post(self.url, {"action": "switches", "self_on": "on", "manager_reads": "on"})
        self.assertEqual((feedback_forms.self_feedback_on(), feedback_forms.manager_reads_self()), (True, True))
        page = f"http://testserver{self.url}"
        refused = self.person("view_feedbackformtemplate").post(self.url, {"action": "switches"}, HTTP_REFERER=page)
        self.assertEqual(refused.url, page)  # a refused button goes back to the page it is on
        self.assertTrue(feedback_forms.self_feedback_on())

    def test_it_starts_switched_off_and_readable_by_managers(self):
        from vertex.models import VertexSetting

        VertexSetting.objects.all().delete()
        self.assertEqual((feedback_forms.self_feedback_on(), feedback_forms.manager_reads_self()), (False, True))

    def test_one_permission_per_action(self):
        self.person("view_feedbackformtemplate", "change_feedbackformtemplate").post(self.url, self.rows(DEV_MANAGER_FORM))
        self.assertFalse(FeedbackFormTemplate.objects.exists())  # a first save adds
        self.person("view_feedbackformtemplate", "add_feedbackformtemplate").post(self.url, self.rows(DEV_MANAGER_FORM))
        template = FeedbackFormTemplate.objects.get()
        self.assertEqual(
            [(q.name, q.question_type, q.competency, q.allow_na) for q in template.questions.all()],
            [(n, str(t), c, na) for n, t, c, na in DEV_MANAGER_FORM],
        )
        fewer = DEV_MANAGER_FORM[:1] + DEV_MANAGER_FORM[2:]
        self.person("view_feedbackformtemplate", "add_feedbackformtemplate").post(self.url, self.rows(fewer))
        self.assertEqual(template.questions.count(), 7)  # a later save changes
        self.person("view_feedbackformtemplate", "change_feedbackformtemplate").post(self.url, self.rows(fewer))
        self.assertEqual(template.questions.count(), 6)
        reset = {"action": "reset", "role": "SF Developer", "variant": MANAGER}
        self.person("view_feedbackformtemplate", "change_feedbackformtemplate").post(self.url, reset)
        self.assertTrue(FeedbackFormTemplate.objects.exists())
        self.person("view_feedbackformtemplate", "delete_feedbackformtemplate").post(self.url, reset)
        self.assertFalse(FeedbackFormTemplate.objects.exists())

    def test_a_manager_form_must_cover_the_competencies(self):
        client = self.person("view_feedbackformtemplate", "add_feedbackformtemplate")
        page = client.post(self.url, self.rows(DEV_MANAGER_FORM[2:]))
        self.assertContains(page, "Performance reports need a score for each competency")
        only_na = (("Design", RATING, "technical", True),) + DEV_MANAGER_FORM[2:]
        self.assertContains(client.post(self.url, self.rows(only_na)), "Performance reports need a score for each competency")
        unlinked = DEV_MANAGER_FORM + (("Loose question", RATING, "", False),)
        self.assertContains(client.post(self.url, self.rows(unlinked)), "Choose the competency")
        self.assertFalse(FeedbackFormTemplate.objects.exists())

    def test_a_self_form_only_needs_a_question(self):
        client = self.person("view_feedbackformtemplate", "add_feedbackformtemplate")
        client.post(self.url, self.rows((), variant=SELF))
        self.assertFalse(FeedbackFormTemplate.objects.exists())
        client.post(self.url, self.rows((("How was it?", TEXT, "", False),), variant=SELF))
        self.assertEqual(FeedbackFormTemplate.objects.get().variant, "self")

    def test_awkward_input(self):
        client = self.person("view_feedbackformtemplate", "add_feedbackformtemplate")
        bad = [
            self.rows((("Same", RATING, "", False), ("same", TEXT, "", False)), variant=SELF),
            self.rows((("x" * 201, TEXT, "", False),), variant=SELF),
            self.rows([(f"Q{i}", TEXT, "", False) for i in range(31)], variant=SELF),
            self.rows((("Fine", TEXT, "", False),), variant=SELF, role="r" * 151),
        ]
        for data in bad:
            self.assertEqual(client.post(self.url, data).status_code, 200)
        self.assertFalse(FeedbackFormTemplate.objects.exists())
        client.post(self.url, self.rows((("Nul\x00 | pipe", RATING, "made-up", False),), variant=SELF, role="Ro\x00le"))
        question = FeedbackFormTemplate.objects.get(role="Role").questions.get()
        self.assertEqual((question.name, question.competency), ("Nul | pipe", ""))
        self.assertEqual(client.get(self.url, {"role": "a\x00b", "variant": "junk"}).status_code, 200)

    def test_script_in_a_question_is_escaped(self):
        save_form("SF Developer", SELF, ("<script>alert(1)</script>", RATING, "", False))
        page = self.person("view_feedbackformtemplate", "change_feedbackformtemplate").get(self.url, {"role": "SF Developer"})
        self.assertNotContains(page, "<script>alert(1)")
        self.assertNotContains(self.login(self.dev).get(reverse("vertex-self-feedback-new"), **HX), "<script>alert(1)")


class ReminderTests(SelfFeedbackBase):
    def test_everyone_with_the_permission_who_has_not_submitted_is_reminded(self):
        grant(self.colleague, "add_selffeedback")
        admin = make_employee("Root", "root@sf.example", "9500000009")
        admin.employee_user_id.is_superuser = True
        admin.employee_user_id.save()
        self.submitted(self.colleague, "2027-Q1")
        SelfFeedback.objects.create(employee=self.dev, period="2027-Q1")  # only a draft
        self.assertEqual(jobs.self_feedback_reminders(date(2027, 3, 25)), {"quarter": "2027-Q1", "reminded": 1})
        self.assertEqual(len(self.told(self.dev)), 1)
        self.assertEqual(self.told(self.colleague) + self.told(admin) + self.told(self.manager), [])

    def test_only_in_the_last_week_of_a_quarter_once_and_only_while_it_is_on(self):
        feedback_forms.save_switches(False, True)
        self.assertNotIn("self_feedback", jobs.run_due(at(2027, 3, 25, 10)))
        self.assertEqual(jobs.self_feedback_reminders(date(2027, 3, 25))["reminded"], 0)
        feedback_forms.save_switches(True, True)  # switched on in the same week: the turn was not used up
        self.assertNotIn("self_feedback", jobs.run_due(at(2027, 3, 20, 10)))
        self.assertIn("self_feedback", jobs.run_due(at(2027, 3, 26, 10)))
        self.assertNotIn("self_feedback", jobs.run_due(at(2027, 3, 27, 10)))


class MenuTests(SelfFeedbackBase):
    def sees(self, employee, name):
        from django.test import RequestFactory

        from vertex import sidebar

        request = RequestFactory().get("/")
        request.user = type(employee.employee_user_id).objects.get(pk=employee.employee_user_id.pk)
        return bool(getattr(sidebar, name)(request, {}, []))

    def test_my_self_feedback(self):
        self.assertTrue(self.sees(self.dev, "my_self_feedback_accessibility"))
        self.assertFalse(self.sees(self.other, "my_self_feedback_accessibility"))
        feedback_forms.save_switches(False, True)
        self.assertFalse(self.sees(self.dev, "my_self_feedback_accessibility"))
        self.submitted()
        self.assertTrue(self.sees(self.dev, "my_self_feedback_accessibility"))  # there is something to read

    def test_the_team_page(self):
        for person, expected in ((self.hr, True), (self.manager, True), (self.dev, False)):
            self.assertEqual(self.sees(person, "self_feedback_accessibility"), expected, person)
        feedback_forms.save_switches(True, False)
        self.assertFalse(self.sees(self.manager, "self_feedback_accessibility"))
        feedback_forms.save_switches(False, True)
        self.assertFalse(self.sees(self.hr, "self_feedback_accessibility"))  # off, and nothing to read

    def test_a_manager_gets_the_team_page_only_when_the_team_takes_part(self):
        self.assertFalse(self.sees(self.other, "self_feedback_accessibility"))  # has a team, but nobody in it writes
        grant(self.colleague, "add_selffeedback")
        self.assertTrue(self.sees(self.other, "self_feedback_accessibility"))
        feedback_forms.save_switches(False, True)
        self.assertFalse(self.sees(self.other, "self_feedback_accessibility"))
        self.submitted(self.colleague)
        self.assertTrue(self.sees(self.other, "self_feedback_accessibility"))  # off, but there is some to read

    def test_the_settings_link_is_shown_to_whoever_has_a_vertex_setting_to_open(self):
        from django.test import RequestFactory

        from base.templatetags.basefilters import show_section

        def linked(employee):
            request = RequestFactory().get("/")
            request.user = type(employee.employee_user_id).objects.get(pk=employee.employee_user_id.pk)
            return show_section({"request": request})

        self.assertFalse(linked(self.hr))
        grant(self.hr, "change_feedbacksetting")
        self.assertTrue(linked(self.hr))
        self.assertFalse(linked(self.dev))

    def test_the_permission_table_lists_only_what_can_be_given(self):
        from django.conf import settings

        hidden = set(settings.NO_PERMISSION_MODALS)
        self.assertLessEqual({"feedbackformquestion", "feedbackanswer", "selffeedbackanswer"}, hidden)
        self.assertFalse({"selffeedback", "allselffeedback", "feedbacksetting", "feedbackformtemplate"} & hidden)

    def test_the_dashboard_lists_an_unfinished_one(self):
        from vertex.dashboard import pending_actions

        grant(self.dev, "view_vertexdashboard")
        SelfFeedback.objects.create(employee=self.dev, period=self.quarter)
        user = type(self.dev.employee_user_id).objects.get(pk=self.dev.employee_user_id.pk)
        self.assertIn("Self feedback to finish", [str(a["label"]) for a in pending_actions(user)])
        self.assertTrue(access.can_write_self_feedback(user))
