"""The Vertex menu follows the original ArielVertex order; Appraisal Forms lives under Settings > Vertex."""

from django.test import TestCase

from django.contrib.auth import get_user_model
from django.test import RequestFactory

from horilla.menu.settings_menu import settings_registry
from vertex import sidebar


class VertexMenuLayoutTests(TestCase):
    def test_submenu_order_matches_the_original_portal(self):
        names = [str(i["menu"]) for i in sidebar.SUBMENUS]
        self.assertEqual(
            names,
            [
                "Dashboard", "Projects", "Status Updates",
                "Reviews", "Meeting Minutes", "Feedback", "My Performance", "Performance Reports", "Improvement Plans",
                "Appraisals", "Goals", "Appraisal Cycles", "Promotion & Hike", "Learning", "Talent Analytics",
                "Resource Visibility", "Hiring Requests", "Expenses", "Reports",
            ],
        )

    def test_appraisal_forms_moved_to_settings(self):
        self.assertNotIn("Appraisal Forms", [str(i["menu"]) for i in sidebar.SUBMENUS])
        section = sidebar.VertexSettings
        self.assertEqual(str(section.title), "Vertex")
        self.assertEqual([str(i["label"]) for i in section.items], ["Appraisal Forms", "Vertex Expense", "Scheduled Notices"])
        user = get_user_model().objects.create_superuser("menu_admin", "menu@x.example", "pw-Menu-1234")
        request = RequestFactory().get("/")
        request.user = user
        entries = {str(e["title"]): [str(i["label"]) for i in e["items"]] for e in settings_registry.get_entries(request)}
        self.assertEqual(entries.get("Vertex"), ["Appraisal Forms", "Vertex Expense", "Scheduled Notices"])

    def test_every_item_sits_in_one_of_the_four_groups_in_order(self):
        groups = []
        for item in sidebar.SUBMENUS:
            group = str(item["group"])
            if not groups or groups[-1] != group:
                groups.append(group)
        self.assertEqual(groups, ["Overview", "Review & Growth", "Performance", "People & Resources"])
