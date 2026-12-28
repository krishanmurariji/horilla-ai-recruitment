"""
Features of the original Vertex "DEV" branch that Ariel HR gains here:

* status updates log billable and non-billable hours (24 in total at most) and can be Completed;
* a business person can log hours on a project comment;
* every evening a summary of the last 24 hours of comments and logged hours goes to the project's managers
  and business people.
"""

import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal

from django.apps import apps as django_apps
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from employee.models import EmployeeWorkInformation
from vertex import analytics, dashboard, jobs, notify_rules
from vertex.models import ProjectComment, ProjectRole, Promotion, PromotionStage, StatusUpdate, UpdateStatus
from vertex.tests.test_ops import OpsBase
from vertex.tests.test_promotions import PromotionBase
from vertex.tests.test_projects import HX, VertexTestBase, grant, join, make_employee, make_project


class StatusHoursTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.dev = make_employee("Dev", "dev@parity.example", "9400000001")
        self.project = make_project("PAR1")
        join(self.project, self.dev)
        grant(self.dev, "view_statusupdate", "add_statusupdate", "view_project")

    def data(self, **extra):
        data = {
            "project": self.project.pk, "update_date": timezone.localdate().isoformat(), "billable_hours": "6",
            "non_billable_hours": "1.5", "status": "on_track", "work_completed": "Built the thing",
        }
        data.update(extra)
        return data

    def submit(self, **extra):
        return self.login(self.dev).post(reverse("vertex-status-new"), self.data(**extra), **HX)

    def test_the_total_is_the_two_kinds_of_hours_together(self):
        self.submit()
        update = StatusUpdate.objects.get()
        self.assertEqual((update.billable_hours, update.non_billable_hours, update.hours_spent),
                         (Decimal("6.0"), Decimal("1.5"), Decimal("7.5")))
        self.assertEqual(update.get_hours_display(), "7.5h (6.0b / 1.5nb)")

    def test_the_total_follows_an_edit_of_either_kind(self):
        self.submit()
        update = StatusUpdate.objects.get()
        update.non_billable_hours = Decimal("4")
        update.save()
        update.refresh_from_db()
        self.assertEqual(update.hours_spent, Decimal("10.0"))
        update.billable_hours = Decimal("1")
        update.save(update_fields=["billable_hours"])
        update.refresh_from_db()
        self.assertEqual(update.hours_spent, Decimal("5.0"))

    def test_a_day_of_exactly_24_hours_is_allowed_and_25_is_not(self):
        self.submit(billable_hours="20", non_billable_hours="4")
        self.assertEqual(StatusUpdate.objects.count(), 1)
        response = self.submit(billable_hours="20", non_billable_hours="4.5")
        self.assertEqual(StatusUpdate.objects.count(), 1)
        self.assertContains(response, "cannot exceed 24")

    def test_each_kind_alone_stays_between_0_and_24(self):
        for bad in ({"billable_hours": "24.5"}, {"billable_hours": "-0.5"}, {"non_billable_hours": "30"},
                    {"non_billable_hours": "abc"}, {"billable_hours": ""}):
            self.submit(**bad)
        self.assertFalse(StatusUpdate.objects.exists())

    def test_zero_hours_of_both_kinds_is_a_valid_update(self):
        self.submit(billable_hours="0", non_billable_hours="0")
        self.assertEqual(StatusUpdate.objects.get().hours_spent, Decimal("0.0"))

    def test_completed_is_a_status_people_can_choose(self):
        self.assertIn("completed", UpdateStatus.values)
        self.submit(status="completed")
        self.assertEqual(StatusUpdate.objects.get().status, "completed")
        self.assertIn("Completed", str(StatusUpdate.objects.get().get_status_html()))

    def test_an_unknown_status_is_still_refused(self):
        self.submit(status="finished")
        self.assertFalse(StatusUpdate.objects.exists())

    def test_the_list_and_the_project_tab_show_both_kinds_of_hours(self):
        self.submit()
        client = self.login(self.dev)
        self.assertContains(client.get(reverse("vertex-status-list"), **HX), "7.5h (6.0b / 1.5nb)")
        tab = client.get(self.project.get_absolute_url() + "?tab=status")
        self.assertContains(tab, "7.5h (6.0b / 1.5nb)")

    def test_the_existing_hours_become_billable_hours_in_the_migration(self):
        from importlib import import_module

        update = StatusUpdate.objects.create(
            project=self.project, employee=self.dev, update_date=timezone.localdate(), work_completed="old",
            billable_hours=0, non_billable_hours=3,
        )
        StatusUpdate.objects.filter(pk=update.pk).update(hours_spent=Decimal("6.5"))
        import_module("vertex.migrations.0016_hours_and_completed").existing_hours_are_billable(django_apps, None)
        update.refresh_from_db()
        self.assertEqual((update.billable_hours, update.non_billable_hours), (Decimal("6.5"), Decimal("0.0")))


class CommentHoursTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.biz = make_employee("Biz", "biz@parity.example", "9400000002")
        self.project = make_project("PAR2")
        join(self.project, self.biz, ProjectRole.BUSINESS_PERSON)
        grant(self.biz, "view_project")

    def post(self, **extra):
        data = {"message": "Client call went well", "hours": "2"}
        data.update(extra)
        return self.login(self.biz).post(reverse("vertex-comment-add", args=[self.project.pk]), data)

    def test_hours_logged_with_a_comment_are_kept_and_shown(self):
        self.post()
        comment = ProjectComment.objects.get()
        self.assertEqual(comment.hours, Decimal("2.0"))
        page = self.login(self.biz).get(self.project.get_absolute_url() + "?tab=comments")
        self.assertContains(page, "2.0h logged")

    def test_a_comment_without_hours_logs_none(self):
        self.post(hours="")
        self.assertEqual(ProjectComment.objects.get().hours, Decimal("0"))
        page = self.login(self.biz).get(self.project.get_absolute_url() + "?tab=comments")
        self.assertNotContains(page, "h logged")

    def test_hours_must_be_between_0_and_24(self):
        for bad in ("-1", "25", "abc"):
            self.post(hours=bad)
        self.assertFalse(ProjectComment.objects.exists())

    def test_an_empty_comment_is_still_refused_even_with_hours(self):
        self.post(message="   ", hours="3")
        self.assertFalse(ProjectComment.objects.exists())


class CommentSummaryTests(OpsBase):
    def setUp(self):
        super().setUp()
        self.biz = make_employee("Biz", "biz@ops.example", "9920000099")
        join(self.project, self.biz, ProjectRole.BUSINESS_PERSON)

    def comment(self, who, hours="0", age_hours=1, project=None):
        row = ProjectComment.objects.create(
            project=project or self.project, author=who, message="update", hours=Decimal(hours)
        )
        ProjectComment.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(hours=age_hours))
        return row

    def told(self, employee):
        return list(Notification.objects.filter(recipient=employee.employee_user_id).order_by("pk"))

    def test_the_project_managers_and_business_people_are_told_with_counts_and_hours(self):
        self.comment(self.biz, "2")
        self.comment(self.biz, "1.5")
        result = jobs.comment_summary()
        self.assertEqual(result, {"projects": 1})
        for person in (self.pm, self.biz):
            note = self.told(person)[0]
            self.assertIn("Ops one", note.verb)
            self.assertIn("2 comment(s)", note.verb)
            self.assertIn("3.5h logged", note.verb)
        self.assertEqual(self.told(self.dev), [])
        self.assertEqual(self.told(self.qa), [])

    def test_comments_without_hours_do_not_mention_hours(self):
        self.comment(self.biz)
        jobs.comment_summary()
        self.assertNotIn("logged", self.told(self.pm)[0].verb)

    def test_comments_older_than_a_day_and_quiet_projects_are_left_out(self):
        self.comment(self.biz, "4", age_hours=30)
        self.assertEqual(jobs.comment_summary(), {"projects": 0})
        self.assertEqual(self.told(self.pm), [])

    def test_a_project_that_is_not_active_is_left_out(self):
        self.comment(self.biz, "1")
        self.project.status = "completed"
        self.project.save()
        self.assertEqual(jobs.comment_summary(), {"projects": 0})

    def test_a_project_without_managers_or_business_people_tells_nobody(self):
        self.other.members.all().delete()
        self.comment(self.dev, "1", project=self.other)
        self.assertEqual(jobs.comment_summary(), {"projects": 0})

    def test_it_runs_once_a_day_and_only_after_18_00(self):
        self.comment(self.biz, "1")
        morning = timezone.make_aware(datetime(2027, 3, 2, 10, 0))
        evening = timezone.make_aware(datetime(2027, 3, 2, 19, 0))
        self.assertNotIn("comment_summary", jobs.run_due(morning))
        self.assertIn("comment_summary", jobs.run_due(evening))
        self.assertNotIn("comment_summary", jobs.run_due(evening + timedelta(minutes=15)))

    def test_the_rule_is_listed_in_the_notification_table(self):
        self.assertTrue(any("comments or logged hours" in str(event) for _area, event, _who in notify_rules.RULES))


class PromotionOrHikeTests(PromotionBase):
    def hike(self, stage=PromotionStage.RECOMMENDED, employee=None, **extra):
        data = {"recommendation_type": "hike", "proposed_position": None, "proposed_salary": Decimal("110000"),
                "current_salary": Decimal("100000")}
        data.update(extra)
        return Promotion.objects.create(
            employee=employee or self.dev, recommended_by=self.manager, current_designation="Developer",
            justification="Strong year", stage=stage, **data,
        )

    def test_a_recommendation_without_a_type_is_a_promotion(self):
        self.recommend()
        self.assertEqual(Promotion.objects.get().recommendation_type, "promotion")

    def test_a_hike_needs_the_salary_and_ignores_any_designation_chosen(self):
        self.recommend(recommendation_type="hike", proposed_salary="")
        self.assertFalse(Promotion.objects.exists())
        self.recommend(recommendation_type="hike", proposed_salary="115000")  # a designation is still posted
        hike = Promotion.objects.get()
        self.assertEqual((hike.recommendation_type, hike.proposed_position, hike.proposed_salary), ("hike", None, Decimal("115000.00")))

    def test_a_promotion_still_needs_a_designation(self):
        self.recommend(recommendation_type="promotion", proposed_position="")
        self.assertFalse(Promotion.objects.exists())

    def test_a_promotion_with_a_hike_needs_both(self):
        self.recommend(recommendation_type="both", proposed_position="", proposed_salary="130000")
        self.recommend(recommendation_type="both", proposed_salary="")
        self.assertFalse(Promotion.objects.exists())
        self.recommend(recommendation_type="both", proposed_salary="130000")
        self.assertEqual(Promotion.objects.get().recommendation_type, "both")

    def test_an_unknown_type_is_refused(self):
        self.recommend(recommendation_type="bonus")
        self.assertFalse(Promotion.objects.exists())

    def test_the_same_designation_check_only_applies_when_a_designation_changes(self):
        self.recommend(recommendation_type="hike", proposed_position=self.developer.pk, proposed_salary="110000")
        self.assertEqual(Promotion.objects.get().recommendation_type, "hike")  # not "already holds this designation"

    def test_completing_a_hike_keeps_the_designation_and_the_employee_hears_about_the_salary(self):
        hike = self.hike(stage=PromotionStage.APPROVED)
        self.step(self.hr, "complete", hike)
        hike.refresh_from_db()
        self.assertEqual(hike.stage, PromotionStage.COMPLETED)
        self.assertEqual(self.dev.get_job_position(), self.developer)
        told = Notification.objects.filter(recipient=self.dev.employee_user_id).first()
        self.assertIn("salary revision", told.verb)

    def test_completing_a_promotion_or_a_promotion_with_a_hike_changes_the_designation(self):
        for kind in ("promotion", "both"):
            promotion = self.make(stage=PromotionStage.APPROVED, recommendation_type=kind, proposed_salary=Decimal("120000"))
            self.step(self.hr, "complete", promotion)
            self.assertEqual(EmployeeWorkInformation.objects.get(employee_id=self.dev).job_position_id, self.senior, kind)
            EmployeeWorkInformation.objects.filter(employee_id=self.dev).update(job_position_id=self.developer)

    def test_a_hike_shows_its_type_in_the_list_and_on_its_page(self):
        hike = self.hike()
        listing = self.login(self.hr).get(reverse("vertex-promotion-list"), **HX)
        self.assertContains(listing, "Hike")
        self.assertContains(listing, "salary revision")
        page = self.login(self.hr).get(hike.get_absolute_url())
        self.assertContains(page, "salary revision")
        self.assertContains(page, "Hike")

    def test_the_employee_sees_a_completed_hike_as_a_salary_revision(self):
        self.hike(stage=PromotionStage.COMPLETED, completed_at=timezone.now())
        page = self.login(self.dev).get(reverse("vertex-my-performance"))
        self.assertContains(page, "Salary revision")

    def test_the_payroll_file_carries_the_type_and_has_no_designation_for_a_hike(self):
        self.hike(stage=PromotionStage.COMPLETED, completed_at=timezone.now())
        self.make(stage=PromotionStage.COMPLETED, employee=self.other, completed_at=timezone.now())
        rows = list(csv.reader(io.StringIO(analytics.payroll_csv())))
        self.assertEqual(rows[0][:4], ["Employee ID", "Employee", "Type", "New designation"])
        kinds = {row[2]: row[3] for row in rows[1:]}
        self.assertEqual(kinds["Hike"], "")
        self.assertEqual(kinds["Promotion"], self.senior.job_position)

    def test_the_menu_calls_the_page_promotion_and_hike(self):
        from vertex import sidebar

        self.assertIn("Promotion & Hike", [str(item["menu"]) for item in sidebar.SUBMENUS])


class DashboardParityTests(VertexTestBase):
    """The Overview carries the dashboard of the original Vertex: cards by audience, project health with missing
    updates, resource occupancy, what needs attention and recent activity."""

    def setUp(self):
        super().setUp()
        from vertex.tests.test_hardening import make_admin

        self.admin = make_admin("Root", "root@dash.example", "9410000001")
        self.hr = make_employee("Hema", "hema@dash.example", "9410000002")
        self.pm = make_employee("Priya", "priya@dash.example", "9410000003")
        self.dev = make_employee("Dev", "dev@dash.example", "9410000004")
        self.dev2 = make_employee("Dev2", "dev2@dash.example", "9410000005")
        self.qa = make_employee("Quinn", "quinn@dash.example", "9410000006")
        self.biz = make_employee("Biz", "biz@dash.example", "9410000007")
        common = ("view_vertexdashboard", "view_project")
        grant(self.hr, *common, "view_allprojects", "change_feedbackapproval", "view_resourcerequest")
        grant(self.pm, *common, "add_project", "view_statusupdate", "add_statusupdate")
        grant(self.dev, *common, "view_statusupdate", "add_statusupdate", "view_myperformance")
        grant(self.biz, *common, "view_statusupdate")
        self.project = make_project("DASH1")
        self.quiet = make_project("DASH2")
        join(self.project, self.pm, ProjectRole.PROJECT_MANAGER)
        join(self.project, self.dev, ProjectRole.DEVELOPER)
        join(self.project, self.dev2, ProjectRole.DEVELOPER)
        join(self.project, self.qa, ProjectRole.QA)
        join(self.project, self.biz, ProjectRole.BUSINESS_PERSON)
        join(self.quiet, self.dev, ProjectRole.DEVELOPER)

    def update(self, employee, project=None, days_ago=0):
        return StatusUpdate.objects.create(
            project=project or self.project, employee=employee, update_date=timezone.localdate() - timedelta(days=days_ago),
            work_completed="done",
        )

    def test_the_audience_follows_the_permissions(self):
        kinds = {name: dashboard.audience(person.employee_user_id) for name, person in
                 (("admin", self.admin), ("hr", self.hr), ("pm", self.pm), ("dev", self.dev), ("biz", self.biz))}
        self.assertEqual(kinds, {"admin": "admin", "hr": "hr", "pm": "delivery", "dev": "employee", "biz": "business"})

    def test_missing_updates_counts_developers_and_testers_who_sent_nothing_since_yesterday(self):
        projects = [self.project, self.quiet]
        self.update(self.dev)  # today
        self.assertEqual(dashboard.missing_updates(projects), {self.project.pk: 2, self.quiet.pk: 1})
        self.update(self.dev2, days_ago=1)  # yesterday still counts
        self.update(self.qa, days_ago=3)  # too old
        self.assertEqual(dashboard.missing_updates(projects)[self.project.pk], 1)

    def test_a_project_that_is_not_active_has_no_missing_updates(self):
        self.project.status = "completed"
        self.project.save()
        self.assertEqual(dashboard.missing_updates([self.project]), {})

    def stats(self, person):
        return {str(s["label"]): s["value"] for s in dashboard.dashboard_for(person.employee_user_id)["stats"]}

    def test_the_admin_cards(self):
        self.update(self.dev)
        stats = self.stats(self.admin)
        self.assertEqual(stats["Active projects"], 2)
        self.assertEqual(stats["Missing updates"], 3)
        self.assertIn("Employees", stats)
        self.assertIn("Open reviews", stats)

    def test_the_hr_cards(self):
        stats = self.stats(self.hr)
        self.assertEqual(set(stats), {"Open review requests", "Feedback to approve", "Active hiring requests", "Projects"})
        self.assertEqual(stats["Projects"], 2)

    def test_the_delivery_cards_count_only_the_managers_own_projects(self):
        stats = self.stats(self.pm)
        self.assertEqual(set(stats), {"My projects", "Missing updates", "Reviews to run", "Upcoming calls"})
        self.assertEqual((stats["My projects"], stats["Missing updates"]), (1, 3))

    def test_the_business_cards_count_healthy_and_at_risk_projects(self):
        self.project.health = "amber"
        self.project.save()
        stats = self.stats(self.biz)
        self.assertEqual((stats["My projects"], stats["Healthy projects"], stats["At-risk projects"]), (1, 0, 1))

    def test_the_employee_cards_show_their_own_updates(self):
        self.update(self.dev)
        self.update(self.dev, project=self.quiet, days_ago=2)
        stats = self.stats(self.dev)
        self.assertEqual((stats["My projects"], stats["My updates"]), (2, 2))
        self.assertEqual(stats["Latest score"], "-")

    def test_the_latest_score_is_out_of_five_like_my_summary(self):
        from vertex.models import PerformanceReport

        PerformanceReport.objects.create(subject=self.dev, period="2026-Q4", overall_score=Decimal("78.2"), is_published=True)
        self.assertEqual(self.stats(self.dev)["Latest score"], "3.9 / 5")

    def test_project_health_lists_red_first_with_the_missing_updates_of_each_project(self):
        self.quiet.health = "red"
        self.quiet.save()
        rows = dashboard.dashboard_for(self.admin.employee_user_id)["projects_health"]
        self.assertEqual([r["code"] for r in rows], ["DASH2", "DASH1"])
        self.assertEqual({r["code"]: r["missing"] for r in rows}, {"DASH2": 1, "DASH1": 3})

    def test_the_page_shows_missing_updates_in_words_and_all_updates_in_when_nothing_is_missing(self):
        page = self.login(self.admin).get(reverse("vertex-overview"))
        self.assertContains(page, "3 missing updates today")
        for person in (self.dev, self.dev2, self.qa):
            self.update(person)
            self.update(person, project=self.quiet)
        page = self.login(self.admin).get(reverse("vertex-overview"))
        self.assertContains(page, "All updates in")

    def test_occupancy_is_for_admin_hr_and_delivery_only(self):
        for person, shown in ((self.admin, True), (self.hr, True), (self.pm, True), (self.dev, False), (self.biz, False)):
            page = self.login(person).get(reverse("vertex-overview"))
            self.assertEqual("Resource occupancy" in page.content.decode(), shown, person)
        buckets = {b["bucket"] for b in dashboard.dashboard_for(self.admin.employee_user_id)["occupancy"]}
        self.assertEqual(buckets, {"Free", "Partially Available", "Fully Allocated", "Overloaded"})

    def test_recent_activity_is_for_admin_and_hr_only(self):
        for person, shown in ((self.admin, True), (self.hr, True), (self.pm, False), (self.dev, False)):
            page = self.login(person).get(reverse("vertex-overview"))
            self.assertEqual("Recent activity" in page.content.decode(), shown, person)

    def test_needs_your_attention_lists_what_waits_and_says_so_when_nothing_does(self):
        page = self.login(self.biz).get(reverse("vertex-overview"))
        self.assertContains(page, "Nothing pending")
        self.assertContains(self.login(self.pm).get(reverse("vertex-overview")), "Missing status updates")

    def test_the_personal_numbers_block_is_gone(self):
        grant(self.dev, "view_goal")
        page = self.login(self.dev).get(reverse("vertex-overview"))
        self.assertNotContains(page, "My numbers")
