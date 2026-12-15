"""
vertex/tests/test_my_pages.py

The My Performance pages (each person's own appraisals, goals, learning and improvement plans) and the
notifications that now open the employee's own page.
"""

from datetime import date

from django.urls import reverse
from notifications.models import Notification

from vertex import performance
from vertex.models import (
    Appraisal,
    AppraisalCycle,
    Goal,
    Pip,
    TrainingRecommendation,
)
from vertex.tests.test_roles import RoleMatrixBase


class MyPagesTests(RoleMatrixBase):
    """dev, dev2 and lead report to pm; pm reports to hr (vertex.roles.REPORTING)."""

    def list_of(self, who, url_name):
        return self.get(who, reverse(url_name), hx=True).content.decode()

    def test_my_goals_shows_only_your_own_and_the_team_list_shows_your_people(self):
        for who, title in (("dev", "Dev goal"), ("dev2", "Dev2 goal"), ("pm", "PM goal")):
            Goal.objects.create(employee=self.people[who], title=title, weightage=50, target_date=date(2027, 1, 1))
        mine = self.list_of("dev", "vertex-my-goal-list")
        self.assertIn("Dev goal", mine)
        self.assertNotIn("Dev2 goal", mine)
        self.assertNotIn("PM goal", mine)
        mine = self.list_of("pm", "vertex-my-goal-list")
        self.assertIn("PM goal", mine)
        self.assertNotIn("Dev goal", mine)
        team = self.list_of("pm", "vertex-goal-list")
        self.assertIn("Dev goal", team)
        self.assertIn("Dev2 goal", team)

    def test_my_goals_page_loads_its_own_nav_without_the_assign_button(self):
        page = self.get("pm", reverse("vertex-my-goals"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, reverse("vertex-my-goal-nav"))
        nav = self.get("pm", reverse("vertex-my-goal-nav"), hx=True)
        self.assertContains(nav, "My Goals")
        self.assertContains(nav, reverse("vertex-my-goal-list"))
        self.assertNotContains(nav, "Assign goal")
        self.assertContains(self.get("pm", reverse("vertex-goal-nav"), hx=True), "Assign goal")

    def test_my_learning_shows_only_your_own_and_has_no_assign_or_suggest_button(self):
        for who, name in (("dev", "Kubernetes basics"), ("dev2", "Advanced SQL")):
            TrainingRecommendation.objects.create(
                employee=self.people[who], skill_gap="gap", recommended_training=name, duration_months=2,
            )
        mine = self.list_of("dev", "vertex-my-training-list")
        self.assertIn("Kubernetes basics", mine)
        self.assertNotIn("Advanced SQL", mine)
        nav = self.get("pm", reverse("vertex-my-training-nav"), hx=True).content.decode()
        self.assertIn("My Learning", nav)
        self.assertNotIn("Assign training", nav)
        self.assertNotIn("Suggest training", nav)
        self.assertIn("Advanced SQL", self.list_of("pm", "vertex-training-list"))

    def test_my_appraisals_shows_only_your_own_and_keeps_the_self_assessment_action(self):
        dev_cycle = AppraisalCycle.objects.create(name="Dev cycle", start_date=date(2027, 1, 1), end_date=date(2027, 6, 30))
        pm_cycle = AppraisalCycle.objects.create(name="PM cycle", start_date=date(2027, 1, 1), end_date=date(2027, 6, 30))
        Appraisal.objects.create(cycle=dev_cycle, employee=self.people["dev"], manager=self.people["pm"])
        Appraisal.objects.create(cycle=pm_cycle, employee=self.people["pm"], manager=self.people["hr"])
        mine = self.list_of("dev", "vertex-my-appraisal-list")
        self.assertIn("Dev cycle", mine)
        self.assertIn("Self assessment", mine)
        mine = self.list_of("pm", "vertex-my-appraisal-list")
        self.assertIn("PM cycle", mine)
        self.assertNotIn("Dev cycle", mine)
        team = self.list_of("pm", "vertex-appraisal-list")
        self.assertIn("Dev cycle", team)
        self.assertIn("Employee Assessments", self.get("pm", reverse("vertex-appraisal-nav"), hx=True).content.decode())

    def test_my_improvement_plans_shows_your_plan_without_hr_notes(self):
        Pip.objects.create(
            subject=self.people["dev"], reason="Reach the sprint target", review_notes="HR only note",
            start_date=date(2026, 6, 1),
        )
        page = self.get("dev", reverse("vertex-my-pip"))
        self.assertContains(page, "Reach the sprint target")
        self.assertNotContains(page, "HR only note")
        other = self.get("dev2", reverse("vertex-my-pip"))
        self.assertNotContains(other, "Reach the sprint target")
        self.assertContains(other, "You have no improvement plan.")
        self.assertFalse(self.can_open("biz", reverse("vertex-my-pip")))

    def test_who_can_open_the_my_pages(self):
        own = {"hr", "pm", "lead", "dev", "dev2", "boss", "ceo"}
        self.check_matrix("my appraisals", reverse("vertex-my-appraisals"), own)
        self.check_matrix("my goals", reverse("vertex-my-goals"), own)
        self.check_matrix("my learning", reverse("vertex-my-training"), own)
        self.check_matrix("my improvement plans", reverse("vertex-my-pip"), {"hr", "pm", "lead", "dev", "dev2"})

    def test_an_automatic_plan_links_hr_to_the_team_list_and_the_employee_to_their_own_page(self):
        Notification.objects.all().delete()
        pip = performance.evaluate_and_trigger_pip(self.people["dev"], 30, "2026-05", None)
        self.assertIsNotNone(pip)
        told_dev = Notification.objects.get(recipient=self.people["dev"].employee_user_id)
        told_hr = Notification.objects.get(recipient=self.people["hr"].employee_user_id)
        self.assertEqual(told_dev.data["redirect"], reverse("vertex-my-pip"))
        self.assertEqual(told_hr.data["redirect"], reverse("vertex-pip"))
