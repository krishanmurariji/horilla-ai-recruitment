"""
horilla/test_sidebar.py

The side menu is built for one person. The apps' SUBMENUS lists are shared by
all requests of a server process, and some accessibility functions change the
link of the entry they get: an employee's Leave > Dashboard opens their own
leave page. That must not reach the next person's menu.
"""

import datetime
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.test import RequestFactory, override_settings
from django.urls import reverse

from base.models import Department, JobPosition
from base.templatetags.basefilters import is_reportingmanager
from horilla.config import once_per_menu, sidebar
from horilla.test_access_control import AccessTestCase
from recruitment.models import Candidate, InterviewSchedule, Recruitment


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

    def test_only_an_interviewer_sees_the_interviews(self):
        department = Department.objects.create(department="Menu")
        job = JobPosition.objects.create(job_position="Menu", department_id=department)
        recruitment = Recruitment.objects.create(title="Menu", job_position_id=job)
        recruitment.open_positions.add(job)
        candidate = Candidate.objects.create(
            name="Menu",
            email="menu@example.com",
            recruitment_id=recruitment,
            job_position_id=job,
        )
        interview = InterviewSchedule.objects.create(
            candidate_id=candidate,
            interview_date=datetime.date(2030, 1, 1),
            interview_time=datetime.time(10, 0),
        )
        recruitment.recruitment_managers.add(self.mgr, self.stranger)
        interview.employee_id.add(self.mgr)
        self.assertIn(("recruitment", "Interview"), self.links(self.mgr_user))
        self.assertNotIn(("recruitment", "Interview"), self.links(self.employee))


class OncePerMenuTests(AccessTestCase):
    """A question several entries ask is answered once, for one menu only."""

    def request(self):
        request = RequestFactory().get("/")
        request.user = self.stranger_user
        request.session = self.client.session
        return request

    def test_the_answer_is_kept_for_one_menu(self):
        asked = []
        check = once_per_menu(lambda user: asked.append(user) or False)

        def build(request):
            return [check(request.user), check(request.user)]

        with patch("horilla.config._build_sidebar", build):
            self.assertEqual(sidebar(self.request()), [False, False])
            self.assertEqual(len(asked), 1)
            sidebar(self.request())
        self.assertEqual(len(asked), 2)
        check(self.stranger_user)
        check(self.stranger_user)
        self.assertEqual(len(asked), 4)

    def test_it_is_forgotten_when_the_menu_fails(self):
        with patch("horilla.config._build_sidebar", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                sidebar(self.request())
        self.assertFalse(hasattr(self.stranger_user, "_menu_answers"))

    def test_a_new_manager_is_one_at_once(self):
        sidebar(self.request())
        self.assertFalse(is_reportingmanager(self.stranger_user))
        work = self.owner.employee_work_info
        work.reporting_manager_id = self.stranger
        work.save()
        self.assertTrue(is_reportingmanager(self.stranger_user))
