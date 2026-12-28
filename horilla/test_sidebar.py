"""
horilla/test_sidebar.py

The side menu is built for one person. The apps' SUBMENUS lists are shared by
all requests of a server process, and some accessibility functions change the
link of the entry they get: an employee's Leave > Dashboard opens their own
leave page. That must not reach the next person's menu.
"""

from importlib import import_module

from django.apps import apps
from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from horilla.test_access_control import AccessTestCase


def shared_menu_lists():
    """What every app's SUBMENUS says right now, with the links as text."""
    return {
        app: [
            {key: str(value) for key, value in entry.items()}
            for entry in import_module(f"{app}.sidebar").SUBMENUS
        ]
        for app in settings.SIDEBARS
        if apps.is_installed(app)
    }


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class SideMenuTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.hr_user
        self.admin.is_superuser = True
        self.admin.save()
        self.employee = self.stranger_user

    def links(self, user):
        """The side menu on a page this person opens: {(app, entry): link}."""
        page = self.client_for(user).get(reverse("user-request-view"))
        return {
            (menu["app"], str(entry["menu"])): str(entry["redirect"])
            for menu in page.context["sidebar"]
            for entry in menu["submenu"]
        }

    def test_an_employees_visit_does_not_change_the_admins_links(self):
        admin_links = self.links(self.admin)
        self.assertEqual(admin_links["leave", "Dashboard"], reverse("leave-dashboard"))
        self.assertEqual(
            self.links(self.employee)["leave", "Dashboard"],
            reverse("leave-employee-dashboard") + "?dashboard=true",
        )
        self.assertEqual(self.links(self.admin), admin_links)

    def test_opening_pages_leaves_the_shared_lists_as_they_are(self):
        before = shared_menu_lists()
        self.links(self.admin)
        self.links(self.employee)
        self.assertEqual(shared_menu_lists(), before)

    def test_an_added_filter_is_in_the_link_once(self):
        self.links(self.admin)
        link = self.links(self.admin)["leave", "Assigned Leave"]
        self.assertEqual(link, reverse("assign-view") + "?field=leave_type_id")
