"""
Import error sheets and the breadcrumbs' section links work in every server process.

The dev and production servers run several gunicorn workers. An import's
"Download Error File" link used a URL added to urlpatterns during the import:
only the worker that ran the import knew it (any other answered 404), and every
import made urlpatterns longer. The sheet is now kept in the cache (a database
table every worker reads) behind one fixed route, error-sheet/<token>/.

The audit-log tag route and the breadcrumbs' section links (/recruitment/,
/leave/, ...) were added to urlpatterns when their context processor module was
first imported, on a worker's first rendered page: until then that worker
answered 404 for them. They are now in URL confs every worker loads at start.
"""

import datetime
import importlib
import io
import re

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import resolve, reverse

import attendance.urls
import base.urls
import horilla.urls
import horilla_audit.context_processors
import horilla_audit.views
import horilla_crumbs.context_processors
import leave.urls
from horilla.test_access_control import HX, AccessTestCase, grant, make_employee

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
URL_MODULES = (horilla.urls, base.urls, leave.urls, attendance.urls)


def xlsx(header, *rows):
    book = openpyxl.Workbook()
    for row in (header, *rows):
        book.active.append(row)
    data = io.BytesIO()
    book.save(data)
    return SimpleUploadedFile("import.xlsx", data.getvalue(), content_type=XLSX)


def url_counts():
    return [len(module.urlpatterns) for module in URL_MODULES]


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class ErrorSheetTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user, _ = make_employee("sheet_admin")
        self.admin_user.is_superuser = True
        self.admin_user.is_staff = True
        self.admin_user.save()

    def import_with_errors(self, url_name, field, upload):
        """Run an import as the admin; return its "Download Error File" path."""
        before = url_counts()
        response = self.client_for(self.admin_user).post(
            reverse(url_name), {field: upload}, **HX
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(url_counts(), before, "the import added URLs")
        match = re.search(
            r"handleDownloadAndRefresh\(event, '(/[^']+)'\)", response.content.decode()
        )
        self.assertTrue(match, "the import popup has no Download Error File link")
        return match.group(1)

    def assert_downloads_once(self, path, expected):
        """
        The sheet is served to the user who ran the import, once, by the fixed
        route (no URL the import added), and to nobody else.
        """
        match = resolve(path)
        self.assertEqual(match.url_name, "error-sheet")
        self.assertEqual(self.client_for(self.stranger_user).get(path).status_code, 404)
        self.assertEqual(Client().get(path).status_code, 302)  # to the login page

        response = self.client_for(self.admin_user).get(path)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
        cells = {str(cell.value) for row in sheet.iter_rows() for cell in row}
        self.assertIn(expected, cells)

        again = self.client_for(self.admin_user).get(path)
        self.assertEqual(again.status_code, 404)

    def test_holiday_import(self):
        path = self.import_with_errors(
            "holidays-info-import",
            "holidays_import",
            xlsx(
                ["Holiday Name", "Start Date", "End Date", "Recurring"],
                ["Bad day", "not a date", "2026-12-31", "maybe"],
            ),
        )
        self.assertTrue(path.startswith("/error-sheet/"), path)
        self.assert_downloads_once(path, "Bad day")

    def test_assigned_leave_import(self):
        path = self.import_with_errors(
            "assign-leave-type-info-import",
            "assign_leave_type_import",
            xlsx(
                ["Employee Badge ID", "Leave Type", "Available Days"],
                ["NO-SUCH-BADGE", "Casual", 1],
            ),
        )
        self.assert_downloads_once(path, "NO-SUCH-BADGE")

    def test_attendance_import(self):
        path = self.import_with_errors(
            "attendance-info-import",
            "attendance_import",
            xlsx(
                [
                    "Badge ID",
                    "Shift",
                    "Work type",
                    "Attendance date",
                    "Check-in date",
                    "Check-in",
                    "Check-out date",
                    "Check-out",
                    "Worked hour",
                    "Minimum hour",
                ],
                [
                    "NO-SUCH-BADGE",
                    "",
                    "",
                    "2026-12-01",
                    "2026-12-01",
                    "09:00",
                    "2026-12-01",
                    "17:00",
                    "08:00",
                    "08:00",
                ],
            ),
        )
        self.assert_downloads_once(path, "NO-SUCH-BADGE")

    def test_attendance_activity_import(self):
        day = datetime.datetime(2026, 12, 1)
        path = self.import_with_errors(
            "attendance-activity-import",
            "activity_import",
            xlsx(
                [
                    "Badge ID",
                    "Employee",
                    "Attendance Date",
                    "In Date",
                    "Check In",
                    "Check Out",
                    "Out Date",
                ],
                ["NO-SUCH-BADGE", "Nobody", day, day, "09:00", "17:00", day],
            ),
        )
        self.assert_downloads_once(path, "Invalid Badge ID")

    def test_unknown_sheet_is_404(self):
        path = reverse(
            "error-sheet", kwargs={"token": "00000000-0000-4000-8000-000000000000"}
        )
        self.assertEqual(self.client_for(self.admin_user).get(path).status_code, 404)


class StartUpRouteTests(AccessTestCase):
    def test_context_processors_add_no_urls_when_imported(self):
        before = url_counts()
        importlib.reload(horilla_audit.context_processors)
        importlib.reload(horilla_crumbs.context_processors)
        self.assertEqual(url_counts(), before)

    def test_audit_tag_route(self):
        self.assertIs(
            resolve("/horilla-audit-log").func, horilla_audit.views.dynamic_tag
        )
        grant(self.hr_user, "employee", "change_employee")
        response = self.client_for(self.hr_user).post(
            "/horilla-audit-log", {"title": "Checked"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("id", response.json())

    def test_section_links_redirect(self):
        client = self.client_for(self.hr_user)
        response = client.get("/recruitment/")
        self.assertRedirects(
            response, reverse("recruitment-dashboard"), fetch_redirect_response=False
        )
        self.assertEqual(
            resolve("/recruitment/").func._redirect_to, "recruitment-dashboard"
        )
        response = client.get("/leave/")
        self.assertRedirects(
            response,
            reverse("leave-employee-dashboard") + "?dashboard=true",
            fetch_redirect_response=False,
        )

    def test_attendance_link_sends_each_user_to_their_page(self):
        response = self.client_for(self.mgr_user).get("/attendance/")
        self.assertRedirects(
            response, reverse("attendance-dashboard"), fetch_redirect_response=False
        )
        response = self.client_for(self.hr_user).get("/attendance/")
        self.assertRedirects(
            response, reverse("attendance-view"), fetch_redirect_response=False
        )

    def test_logged_out_section_links_go_to_login(self):
        """
        Someone who isn't logged in is sent to the login page by every section
        link. /attendance/ looked up whether they manage anyone and failed (a
        500) instead.
        """
        client = Client()
        login = reverse("login")
        response = client.get("/attendance/")
        self.assertRedirects(
            response, f"{login}?next=/attendance/", fetch_redirect_response=False
        )
        response = client.get("/attendance/", **HX)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["HX-Refresh"], "true")

        for path in (
            "/recruitment/",
            "/onboarding/",
            "/employee/",
            "/leave/",
            "/payroll/",
            "/pms/",
            "/asset/",
            "/project/",
            "/helpdesk/",
        ):
            with self.subTest(path=path):
                # The section's landing page, then the login page (/login/, or
                # /login from Django's own login_required).
                response = client.get(path)
                self.assertEqual(response.status_code, 302)
                response = client.get(response["Location"])
                self.assertEqual(response.status_code, 302)
                location = response["Location"]
                self.assertEqual(
                    location.split("?")[0].rstrip("/"), login.rstrip("/"), location
                )
