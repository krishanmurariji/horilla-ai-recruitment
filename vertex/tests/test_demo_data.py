"""
`manage.py vertex_demo_data` fills every area of Vertex with realistic demo records in every state, never sends
a mail, can be run twice safely, and --remove / --reset delete only the demo records.
"""

from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals, set_selected_company
from horilla.isolated_testcase import IsolatedTestCase
from vertex.models import (
    Appraisal,
    AppraisalCycle,
    CodeReview,
    Expense,
    ExpenseSetting,
    Feedback,
    Goal,
    MeetingMinute,
    PerformanceReport,
    Pip,
    Project,
    ProjectCall,
    ProjectComment,
    ProjectDocument,
    ProjectMember,
    ProjectReview,
    Promotion,
    PromotionStep,
    ResourceRequest,
    ResourceRequestComment,
    ReviewMeeting,
    ReviewRequest,
    StatusUpdate,
    TrainingRecommendation,
)

PASSWORD = "Demo-Seed-Test-1!"


def seed(*flags):
    call_command("vertex_demo_data", *flags, "--password", PASSWORD, verbosity=0)


def values(queryset, field):
    return set(queryset.values_list(field, flat=True))


class DemoDataContentTests(IsolatedTestCase):
    @classmethod
    def setUpTestData(cls):
        # a request left over from an earlier test names a user that no longer exists
        _thread_locals.request = None
        set_selected_company(None)
        mail.outbox.clear()
        seed()
        cls.mails_sent_by_the_seed = len(mail.outbox)

    def test_no_mail_is_sent_by_the_seed(self):
        self.assertEqual(self.mails_sent_by_the_seed, 0)

    def test_projects_cover_every_status_and_health(self):
        projects = Project.objects.filter(code__endswith="-DEMO")
        self.assertEqual(values(projects, "status"), {"planning", "active", "on_hold", "completed"})
        self.assertEqual(values(projects, "health"), {"green", "amber", "red"})
        self.assertGreaterEqual(projects.count(), 6)

    def test_every_project_has_a_team_and_the_roles_are_varied(self):
        for project in Project.objects.filter(code__endswith="-DEMO"):
            self.assertGreater(project.members.count(), 0, project.code)
        roles = values(ProjectMember.objects, "role_on_project")
        self.assertTrue({"project_manager", "technical_lead", "developer", "qa", "business_person"} <= roles)

    def test_project_workspace_content_exists(self):
        self.assertGreaterEqual(ProjectDocument.objects.count(), 8)
        self.assertEqual(values(ProjectDocument.objects, "visibility"), {0, 1, 2})
        self.assertGreaterEqual(ProjectComment.objects.count(), 6)
        calls = ProjectCall.objects.all()
        self.assertEqual(values(calls, "call_type"), {"customer", "internal"})
        self.assertTrue(calls.filter(follow_up_action_items__gt="").exists())

    def test_status_updates_have_every_status(self):
        self.assertEqual(values(StatusUpdate.objects, "status"), {"on_track", "at_risk", "blocked", "completed"})
        self.assertGreater(StatusUpdate.objects.count(), 40)

    def test_hiring_requests_cover_every_stage(self):
        self.assertEqual(
            values(ResourceRequest.objects, "status"),
            {"open", "under_review", "need_more_information", "approved", "in_hiring_process", "candidate_shared",
             "fulfilled", "rejected", "closed"},
        )
        self.assertGreater(ResourceRequestComment.objects.count(), 3)

    def test_reviews_cover_every_status_and_have_outcomes(self):
        self.assertEqual(
            values(ReviewRequest.objects, "status"), {"open", "scheduled", "in_progress", "completed", "cancelled"}
        )
        self.assertEqual(values(ReviewRequest.objects, "review_type"), {"project_review", "code_review", "general_feedback"})
        self.assertGreater(ReviewMeeting.objects.count(), 2)
        self.assertGreater(ProjectReview.objects.count(), 2)
        self.assertGreater(CodeReview.objects.count(), 1)

    def test_minutes_cover_every_stage(self):
        self.assertEqual(values(MeetingMinute.objects, "status"), {"draft", "preview", "approved", "sent"})

    def test_feedback_covers_all_five_stages_with_scores(self):
        self.assertEqual(
            values(Feedback.objects, "status"), {"draft", "submitted", "revision_requested", "approved", "published"}
        )
        for feedback in Feedback.objects.all():
            self.assertEqual(feedback.category_scores.count(), 6, feedback)

    def test_reports_exist_for_two_quarters_published_and_draft(self):
        reports = PerformanceReport.objects.all()
        self.assertGreaterEqual(len(values(reports, "period")), 2)
        self.assertEqual(values(reports, "is_published"), {True, False})
        for report in reports:
            self.assertEqual(report.category_scores.count(), 6, report)
            self.assertTrue(report.data_sources)

    def test_improvement_plans_cover_every_status(self):
        self.assertEqual(values(Pip.objects, "status"), {"open", "in_progress", "completed", "closed"})
        self.assertEqual(values(Pip.objects, "outcome"), {"pending", "improved", "not_improved"})
        self.assertTrue(Pip.objects.filter(is_auto=True).exists())

    def test_appraisals_and_goals_cover_every_state(self):
        self.assertEqual(values(AppraisalCycle.objects, "status"), {"draft", "active", "closed"})
        self.assertEqual(
            values(Appraisal.objects, "stage"), {"self_pending", "self_submitted", "manager_completed", "released"}
        )
        self.assertEqual(values(Goal.objects, "status"), {"not_started", "in_progress", "completed", "cancelled"})

    def test_every_submitted_appraisal_stage_has_per_area_answers_that_match_its_rating(self):
        from vertex import appraisal_forms
        from vertex.models import AppraisalAreaScore

        pending = Appraisal.objects.filter(stage="self_pending")
        self.assertTrue(pending.exists())
        for appraisal in Appraisal.objects.all():
            for variant, rating in (("self", appraisal.self_rating), ("manager", appraisal.manager_rating)):
                rows = appraisal.area_scores.filter(variant=variant)
                self.assertEqual(rows.exists(), rating is not None, (appraisal.pk, variant))
                if rating is not None:
                    score = appraisal_forms.stage_score(appraisal, variant)
                    self.assertEqual(appraisal_forms.to_five_point(score), rating, (appraisal.pk, variant))
                    # a form with written areas has them answered (some forms have rated areas only)
                    self.assertFalse(rows.filter(area_type="text", text="").exists(), (appraisal.pk, variant))
        self.assertTrue(AppraisalAreaScore.objects.filter(not_applicable=True).exists())  # the N/A case is shown once

    def test_every_appraisal_has_its_reporting_manager_who_can_evaluate_it(self):
        from vertex import access

        reporting = {a.employee.employee_user_id.username: a for a in Appraisal.objects.filter(stage="self_submitted")}
        self.assertTrue(reporting)
        for appraisal in Appraisal.objects.select_related("employee__employee_work_info"):
            expected = appraisal.employee.get_reporting_manager()
            self.assertEqual(appraisal.manager, expected, appraisal)
        pm = Employee.objects.get(employee_user_id__username="vx.pm").employee_user_id
        waiting = Appraisal.objects.filter(stage="self_submitted", manager__employee_user_id=pm)
        self.assertTrue(waiting.exists())
        self.assertTrue(all(access.can_evaluate(pm, appraisal) for appraisal in waiting))

    def test_goal_weights_never_exceed_100_in_a_cycle(self):
        from collections import defaultdict

        totals = defaultdict(int)
        for goal in Goal.objects.exclude(status="cancelled"):
            totals[(goal.employee_id, goal.cycle_id)] += goal.weightage
        self.assertTrue(all(total <= 100 for total in totals.values()), totals)

    def test_goal_categories_are_the_ones_suggest_training_knows(self):
        from vertex import learning

        self.assertTrue(values(Goal.objects, "category") <= set(learning.mapping()["goal"]))

    def test_promotions_cover_every_stage_with_a_history(self):
        self.assertEqual(
            values(Promotion.objects, "stage"), {"recommended", "hr_validated", "approved", "completed", "rejected"}
        )
        for promotion in Promotion.objects.all():
            self.assertGreater(promotion.steps.count(), 0, promotion)
        self.assertGreater(PromotionStep.objects.count(), 8)

    def test_training_covers_every_status_and_both_sources(self):
        self.assertEqual(values(TrainingRecommendation.objects, "status"), {"recommended", "in_progress", "completed"})
        self.assertEqual(values(TrainingRecommendation.objects, "source"), {"manual", "suggested"})

    def test_expenses_cover_every_status_and_no_summary_recipients_are_set(self):
        self.assertEqual(values(Expense.objects, "status"), {"payment_requested", "approved", "rejected", "paid"})
        self.assertGreaterEqual(len(values(Expense.objects, "category")), 6)
        setting = ExpenseSetting.current()
        self.assertEqual((setting.daily_recipients, setting.weekly_recipients, setting.teams_webhook_url), ("", "", ""))

    def test_demo_people_can_sign_in_with_the_chosen_password(self):
        client = Client()
        self.assertTrue(client.login(username="vx.hr", password=PASSWORD))

    def test_the_bell_has_some_notifications_for_the_demo_people(self):
        from notifications.models import Notification

        self.assertGreater(Notification.objects.filter(recipient__username="vx.dev2").count(), 0)

    def test_every_vertex_page_opens_for_the_people_who_may_see_it(self):
        pages = [
            "vertex-overview", "vertex-projects", "vertex-status", "vertex-hiring", "vertex-resources", "vertex-reviews",
            "vertex-minutes", "vertex-feedback", "vertex-performance", "vertex-pip", "vertex-cycles", "vertex-appraisals",
            "vertex-goals", "vertex-promotions", "vertex-training", "vertex-expenses", "vertex-analytics", "vertex-reports",
            "vertex-my-performance",
        ]
        user = Employee.objects.get(employee_user_id__username="vx.hr").employee_user_id
        user.is_superuser = True
        user.save()
        client = Client()
        client.force_login(user)
        for name in pages:
            self.assertEqual(client.get(reverse(name)).status_code, 200, name)
        project = Project.objects.filter(code__endswith="-DEMO").first()
        self.assertEqual(client.get(project.get_absolute_url()).status_code, 200)
        for obj in (Feedback.objects.first(), PerformanceReport.objects.first(), Promotion.objects.first(), Expense.objects.first(),
                    ReviewRequest.objects.first()):
            self.assertEqual(client.get(obj.get_absolute_url()).status_code, 200, obj)


class DemoDataLifecycleTests(IsolatedTestCase):
    def test_running_it_twice_does_not_duplicate_anything(self):
        seed()
        first = (Project.objects.count(), Feedback.objects.count(), Employee.objects.count())
        seed()
        self.assertEqual((Project.objects.count(), Feedback.objects.count(), Employee.objects.count()), first)

    def test_remove_deletes_the_demo_records_and_accounts_and_nothing_else(self):
        from datetime import date

        real_employee = Employee.objects.create(
            employee_first_name="Real", employee_last_name="Person", email="real.person@company.example", phone="9000000001"
        )
        real_project = Project.objects.create(code="REAL-1", name="A real project", start_date=date(2026, 1, 1))
        seed()
        self.assertTrue(Project.objects.filter(code__endswith="-DEMO").exists())
        seed("--remove")
        self.assertFalse(Project.objects.filter(code__endswith="-DEMO").exists())
        self.assertFalse(Employee.objects.filter(email__endswith="@vertex-demo.example").exists())
        from vertex.models import AppraisalAreaScore

        for model in (Feedback, PerformanceReport, Pip, Goal, Promotion, TrainingRecommendation, Appraisal, Expense, MeetingMinute,
                      StatusUpdate, ReviewRequest, ResourceRequest, AppraisalCycle, AppraisalAreaScore):
            self.assertEqual(model.objects.count(), 0, model.__name__)
        self.assertTrue(Employee.objects.filter(pk=real_employee.pk).exists())
        self.assertTrue(Project.objects.filter(pk=real_project.pk).exists())

    def test_reset_rebuilds_the_demo_data(self):
        seed()
        Project.objects.filter(code="MBP-DEMO").update(name="Changed by hand")
        seed("--reset")
        self.assertEqual(Project.objects.get(code="MBP-DEMO").name, "Meridian Digital Banking Portal")
        self.assertEqual(Project.objects.filter(code__endswith="-DEMO").count(), 6)
