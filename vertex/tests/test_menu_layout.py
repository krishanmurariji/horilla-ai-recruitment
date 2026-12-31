"""The Vertex menu: seven sections, own records apart from the team pages; Appraisal Forms lives under Settings > Vertex."""

from django.test import TestCase

from django.contrib.auth import get_user_model
from django.test import RequestFactory

from horilla.menu.settings_menu import settings_registry
from vertex import sidebar


class VertexMenuLayoutTests(TestCase):
    def test_submenu_order(self):
        names = [str(i["menu"]) for i in sidebar.SUBMENUS]
        self.assertEqual(
            names,
            [
                "Dashboard", "Projects", "Status Updates",
                "My Summary", "My Self Feedback", "My Appraisals", "My Goals", "My Learning", "My Improvement Plans",
                "Goals", "Feedback", "Self Feedback", "Improvement Plans", "Learning", "Performance Reports", "Talent Analytics",
                "Appraisal Cycles", "Employee Assessments", "Promotion & Hike",
                "Reviews", "Meeting Minutes",
                "Resource Visibility", "Hiring Requests", "Project Reports",
                "Expenses", "Bills & Invoices",
            ],
        )

    def test_appraisal_forms_moved_to_settings(self):
        self.assertNotIn("Appraisal Forms", [str(i["menu"]) for i in sidebar.SUBMENUS])
        section = sidebar.VertexSettings
        self.assertEqual(str(section.title), "Vertex")
        expected = [
            "Appraisal Forms", "Quarterly Feedback", "Status Update Forms", "Vertex Expense", "Bill Alerts",
            "Scheduled Notices", "Teams Notifications", "Call Documents & Minutes",
        ]
        self.assertEqual([str(i["label"]) for i in section.items], expected)
        user = get_user_model().objects.create_superuser("menu_admin", "menu@x.example", "pw-Menu-1234")
        request = RequestFactory().get("/")
        request.user = user
        entries = {str(e["title"]): [str(i["label"]) for i in e["items"]] for e in settings_registry.get_entries(request)}
        self.assertEqual(entries.get("Vertex"), expected)

    def test_every_item_sits_in_one_of_the_seven_groups_in_order(self):
        groups = []
        for item in sidebar.SUBMENUS:
            group = str(item["group"])
            if not groups or groups[-1] != group:
                groups.append(group)
        self.assertEqual(
            groups,
            [
                "Overview", "My Performance", "Performance", "Appraisals & Promotions",
                "Reviews & Meetings", "Resources", "Bills & Expenses",
            ],
        )

    def test_every_item_opens_a_page_and_has_its_own_visibility_rule(self):
        from django.urls import resolve

        for item in sidebar.SUBMENUS:
            with self.subTest(item=str(item["menu"])):
                resolve(item["redirect"])
                name = item["accessibility"].rsplit(".", 1)[1]
                self.assertTrue(callable(getattr(sidebar, name)))
