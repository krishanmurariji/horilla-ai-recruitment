"""
vertex/tests/test_role_test_fixes.py

Faults found when Vertex was tested role by role: refused files, the minutes mail, the Status
Updates page of people who report none themselves, the printed score, empty dates and the trail.
"""

from datetime import date
from pathlib import Path

from django.conf import settings
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from vertex.minutes import generate_minutes
from vertex.models import Expense, ProjectRole
from vertex.notify import minutes_to_html, minutes_to_text, send_plain_email
from vertex.tests.test_projects import HX, VertexTestBase, grant, join, make_employee, make_project
from vertex.tests.test_reviews import make_review
from vertex.tests.test_status import make_update

REASON = "This file was not accepted: the file is not a real PDF."


def not_a_pdf():
    return SimpleUploadedFile("invoice.pdf", b"this is only text, not a pdf at all", content_type="application/pdf")


class RefusedFileTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.desk = make_employee("Desk", "desk@example.com", "9310000001")
        grant(self.desk, "view_expense", "add_expense", "view_bill", "add_bill")
        # as in a browser: the CSRF check is what reads the sent form first, and there a refused file stops it
        self.client_desk = Client(enforce_csrf_checks=True)
        self.client_desk.force_login(self.desk.employee_user_id)
        self.client_desk.cookies["csrftoken"] = "a" * 32

    def test_a_pop_up_form_is_told_the_reason(self):
        response = self.client_desk.post(
            reverse("vertex-expense-new"), {"title": "Courier", "invoice_file": not_a_pdf()}, **HX
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.content.decode(), REASON)
        self.assertEqual(response["X-Upload-Refused"], "1")
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertFalse(Expense.objects.exists())

    def test_a_page_gets_the_reason_and_a_way_back(self):
        response = self.client_desk.post(
            reverse("vertex-bill-upload"), {"document": not_a_pdf()}, HTTP_ACCEPT="text/html,*/*"
        )
        self.assertContains(response, REASON, status_code=400)
        self.assertContains(response, "history.back()", status_code=400)
        # the bill form puts back what was typed when it sees this mark
        self.assertContains(response, 'sessionStorage.setItem("uploadRefused"', status_code=400)
        self.assertContains(self.client_desk.get(reverse("vertex-bill-new")), 'getItem("uploadRefused")')

    def test_other_bad_requests_answer_as_before(self):
        from django.core.exceptions import BadRequest
        from django.test import RequestFactory

        from horilla.error_views import bad_request

        response = bad_request(RequestFactory().get("/", HTTP_ACCEPT="text/html"), BadRequest("inner detail"))
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("X-Upload-Refused", response)
        self.assertNotContains(response, "inner detail", status_code=400)

    def test_the_page_script_reads_the_same_header(self):
        script = (Path(settings.BASE_DIR) / "static/index/index.js").read_text(encoding="utf-8")
        self.assertIn('getResponseHeader("X-Upload-Refused")', script)


class MinutesMailTests(SimpleTestCase):
    TEXT = generate_minutes(
        "Weekly sync", timezone.now(), "Room 2", ["ann@example.com"],
        "we discussed the plan\nwe agreed to ship\nDev will write <script>alert(1)</script>",
    )

    def test_the_marks_become_formatting(self):
        html = minutes_to_html("Please find them below.\n\n" + self.TEXT)
        self.assertNotIn("#", html.replace("#444444", "").replace("#1f2937", "").replace("&#", ""))
        self.assertNotIn("**", html)
        self.assertIn("<b>Date:</b>", html)
        self.assertIn(">Action Items</p>", html)
        self.assertEqual(html.count("<ul "), html.count("</ul>"))
        self.assertEqual(html.count("<ul "), 3)
        self.assertNotIn("<script>", html)

    def test_the_plain_text_version_has_no_marks_either(self):
        text = minutes_to_text(self.TEXT)
        self.assertNotIn("**", text)
        self.assertFalse([line for line in text.splitlines() if line.startswith("#")])
        self.assertIn("\nAction Items\n", text)
        self.assertIn("Date: ", text)
        self.assertEqual(minutes_to_text("Room #4 ** left"), "Room #4 ** left")

    def test_nothing_gives_nothing(self):
        self.assertEqual((minutes_to_html(""), minutes_to_text(None)), ("", ""))


class SentMinutesTests(VertexTestBase):
    def test_the_mail_that_goes_out_is_formatted_and_other_mails_are_untouched(self):
        send_plain_email(["a@example.com"], "Minutes", "# Weekly\n\n**Date:** today", minutes=True)
        send_plain_email(["a@example.com"], "Notice", "# Weekly **now**")
        minutes, notice = mail.outbox
        self.assertEqual(minutes.body, "Weekly\n\nDate: today")
        self.assertIn("<b>Date:</b>", minutes.alternatives[0][0])
        self.assertEqual(notice.body, "# Weekly **now**")
        self.assertIn("# Weekly **now**", notice.alternatives[0][0])


class StatusUpdatesPageTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.dev = make_employee("Devon", "dev@example.com", "9310000011")
        self.biz = make_employee("Bizet", "biz@example.com", "9310000012")
        self.hr = make_employee("Hera", "hr@example.com", "9310000013")
        self.boss = make_employee("Bossy", "boss@example.com", "9310000014")
        self.mine, self.other = make_project("MINE"), make_project("OTHER")
        for project in (self.mine, self.other):
            join(project, self.dev)
        join(self.mine, self.biz, ProjectRole.BUSINESS_PERSON)
        for person in (self.dev, self.biz):
            grant(person, "view_project", "view_statusupdate")
        grant(self.hr, "view_project", "view_allprojects", "view_statusupdate", "view_allstatusupdates")
        grant(self.boss, "view_project", "view_allprojects", "view_statusupdate")
        make_update(
            self.mine, self.dev, work_completed="engineering detail", blockers="waiting for api",
            client_shareable_summary="Feature on track", billable_hours=6,
        )
        make_update(self.other, self.dev, work_completed="other project work", client_shareable_summary="Other summary")

    def rows(self, person, **params):
        response = self.login(person).get(reverse("vertex-status-list"), params, **HX)
        self.assertEqual(response.status_code, 200)
        return response

    def test_hr_and_leadership_see_every_projects_updates_with_who_wrote_them(self):
        for person in (self.hr, self.boss):
            with self.subTest(person=str(person)):
                page = self.rows(person)
                self.assertContains(page, "engineering detail")
                self.assertContains(page, "other project work")
                self.assertContains(page, "Devon")

    def test_a_business_person_sees_the_client_summary_of_their_projects_only(self):
        page = self.rows(self.biz)
        self.assertContains(page, "Feature on track")
        for hidden in ("engineering detail", "waiting for api", "6.0b", "Other summary", "other project work"):
            self.assertNotContains(page, hidden)

    def test_searching_does_not_give_away_what_is_hidden(self):
        self.assertNotContains(self.rows(self.biz, search="engineering"), "Feature on track")
        self.assertNotContains(self.rows(self.biz, search="waiting for"), "Feature on track")
        self.assertContains(self.rows(self.biz, search="on track"), "Feature on track")
        self.assertContains(self.rows(self.hr, search="engineering"), "engineering detail")

    def test_a_business_persons_own_update_stays_whole(self):
        make_update(self.mine, self.biz, work_completed="my own words")
        self.assertContains(self.rows(self.biz), "my own words")
        self.assertContains(self.rows(self.biz, search="own words"), "my own words")

    def test_see_all_still_stops_at_the_projects_a_person_may_open(self):
        other = make_employee("Partial", "partial@example.com", "9310000015")
        grant(other, "view_statusupdate", "view_allstatusupdates")
        self.assertNotContains(self.rows(other), "engineering detail")

    def test_someone_who_left_the_project_sees_it_no_more(self):
        self.mine.members.filter(employee=self.biz).update(is_active=False)
        self.assertNotContains(self.rows(self.biz), "Feature on track")

    def test_grouping_by_project_hides_the_same_things(self):
        page = self.rows(self.biz, field="project")
        self.assertNotContains(page, "engineering detail")
        self.assertNotContains(page, "other project work")


class EmptyDateTests(VertexTestBase):
    def test_a_review_without_a_due_date_shows_a_dash(self):
        project, dev = make_project("DUE"), make_employee("Dude", "dude@example.com", "9310000021")
        join(project, dev)
        review = make_review(project, dev)
        self.assertEqual(review.get_due_date(), "-")
        review.due_date = date(2026, 12, 31)
        self.assertEqual(review.get_due_date(), date(2026, 12, 31))
        grant(dev, "view_project", "view_reviewrequest")
        page = self.login(dev).get(reverse("vertex-review-list"), **HX)
        self.assertContains(page, "Dude")
        self.assertNotRegex(page.content.decode(), r">\s*None\s*<")


class TrailTests(VertexTestBase):
    PAGES = {
        "vertex-status-forms": "Status Update Forms",
        "vertex-scheduled-notices": "Scheduled Notices",
        "vertex-bill-alert-settings": "Bill Alerts",
        "vertex-feedback-settings": "Quarterly Feedback",
        "vertex-self-feedback": "Self Feedback",
        "vertex-my-self-feedback": "My Self Feedback",
    }

    def test_every_page_shows_its_name_and_only_its_own_steps(self):
        person = make_employee("Admin", "adm@example.com", "9310000031")
        person.employee_user_id.is_superuser = True
        person.employee_user_id.save()
        client = self.login(person)
        for name, title in self.PAGES.items():
            with self.subTest(name):
                response = client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                trail = [crumb["name"] for crumb in response.context["breadcrumbs"]]
                self.assertEqual(trail[1:], ["Vertex", title])
