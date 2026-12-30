"""
vertex/tests/test_own_goals.py

Goals people set for themselves on My Goals (permissions add / change / delete_selfgoal), and goals with
several KRA categories.
"""

from datetime import date

from django.urls import reverse

from vertex.forms_appraisals import GoalForm
from vertex.models import Goal
from vertex.tests.test_appraisals import DENIED, AppraisalBase
from vertex.tests.test_projects import HX, grant

NEW = "vertex-my-goal-new"


class OwnGoalBase(AppraisalBase):
    def data(self, **extra):
        return {
            "title": "Learn Kubernetes", "category": ["Leadership", "Technical Growth"], "weightage": "30",
            "target_date": "2027-06-30", "description": "", **extra,
        }

    def assign(self, who=None, **extra):
        return self.login(who or self.dev).post(reverse(NEW), self.data(**extra), **HX)


class OwnGoalTests(OwnGoalBase):
    def test_a_developer_sets_a_goal_for_themselves(self):
        grant(self.dev, "add_selfgoal")
        nav = self.login(self.dev).get(reverse("vertex-my-goal-nav"), **HX)
        self.assertContains(nav, "Assign goal to myself")
        self.assertContains(nav, reverse(NEW))
        form = self.login(self.dev).get(reverse(NEW), **HX)
        self.assertContains(form, "vm__head")
        self.assertNotContains(form, 'name="employee"')
        self.assign()
        goal = Goal.objects.get()
        self.assertEqual((goal.employee, goal.assigned_by), (self.dev, self.dev))
        self.assertContains(self.login(self.dev).get(reverse("vertex-my-goal-list"), **HX), "Learn Kubernetes")
        self.assertContains(self.login(self.manager).get(reverse("vertex-goal-list"), **HX), "Learn Kubernetes")

    def test_it_needs_its_own_permission_and_gives_no_right_over_others(self):
        self.assertContains(self.login(self.dev).get(reverse(NEW), **HX), DENIED)
        self.assertNotContains(self.login(self.dev).get(reverse("vertex-my-goal-nav"), **HX), "Assign goal")
        self.assign()
        self.assertFalse(Goal.objects.exists())
        grant(self.dev, "add_selfgoal")
        self.assign(employee=self.other.pk)  # a name sent along is ignored
        self.assertEqual(Goal.objects.get().employee, self.dev)
        self.assertContains(self.login(self.dev).get(reverse("vertex-goal-new"), **HX), DENIED)

    def test_own_goals_count_in_the_same_100_percent(self):
        grant(self.dev, "add_selfgoal")
        Goal.objects.create(employee=self.dev, title="Given", weightage=80, target_date=date(2027, 1, 1), assigned_by=self.manager)
        self.assertContains(self.assign(weightage="30"), "at most 20% is left")
        self.assign(weightage="20")
        self.assertEqual(Goal.objects.count(), 2)

    def test_only_a_goal_set_by_oneself_can_be_corrected_or_deleted(self):
        given = Goal.objects.create(employee=self.dev, title="Given", weightage=10, target_date=date(2027, 1, 1), assigned_by=self.manager)
        own = Goal.objects.create(employee=self.dev, title="Own", weightage=10, target_date=date(2027, 1, 1), assigned_by=self.dev)
        client = self.login(self.dev)
        self.assertContains(client.get(own.get_update_url(), **HX), DENIED)  # adding does not include correcting
        client.post(own.get_delete_url())
        grant(self.dev, "change_selfgoal", "delete_selfgoal")
        client = self.login(self.dev)
        for goal in (given, own):
            client.post(goal.get_update_url(), self.data(title="Renamed"), **HX)
        given.refresh_from_db()
        own.refresh_from_db()
        self.assertEqual((given.title, own.title), ("Given", "Renamed"))
        self.assertEqual((own.employee, own.assigned_by), (self.dev, self.dev))
        client.post(given.get_delete_url())
        self.assertRedirects(client.post(own.get_delete_url()), reverse("vertex-my-goals"))
        self.assertEqual(list(Goal.objects.all()), [given])


class SeveralCategoriesTests(OwnGoalBase):
    def test_a_manager_gives_a_goal_several_categories(self):
        client = self.login(self.manager)
        client.post(reverse("vertex-goal-new"), self.data(employee=self.dev.pk), **HX)
        goal = Goal.objects.get()
        self.assertEqual(goal.categories, ["Leadership", "Technical Growth"])
        listing = client.get(reverse("vertex-goal-list"), {"category": "technical"}, **HX)
        self.assertContains(listing, "Leadership, Technical Growth")
        self.assertNotContains(client.get(reverse("vertex-goal-list"), {"category": "Delivery"}, **HX), "Learn Kubernetes")
        self.assertEqual(client.get(reverse("vertex-goal-list"), {"field": "category"}, **HX).status_code, 200)
        page = client.get(goal.get_update_url(), **HX).content.decode()
        for name in goal.categories:
            self.assertRegex(page, rf'value="{name}"\s+selected')
        client.post(goal.get_update_url(), self.data(category=[]), **HX)
        goal.refresh_from_db()
        self.assertEqual((goal.category, goal.get_categories_display()), ("", "-"))

    def test_an_older_goal_with_its_own_wording_keeps_it(self):
        goal = Goal.objects.create(employee=self.dev, title="Old", category="Old wording", weightage=10, target_date=date(2027, 6, 1))
        form = GoalForm(instance=goal)
        self.assertEqual(form.initial["category"], ["Old wording"])
        self.assertIn(("Old wording", "Old wording"), form.fields["category"].choices)
