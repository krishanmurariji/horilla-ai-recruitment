"""
vertex/tests/test_scheduled_notices.py

Scheduled notices: HR writes a message and picks a time; at that time every reporting manager (and only
they) gets it once, in the bell and by e-mail.
"""

from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from employee.models import EmployeeWorkInformation
from vertex import scheduled_notices
from vertex.models import NoticeAudience, NoticeStatus, ScheduledNotice
from vertex.tests.test_projects import VertexTestBase, grant, make_employee

MAIL = override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CSRF_TRUSTED_ORIGINS=["https://hr.example.com"],
)


def report_to(person, manager):
    EmployeeWorkInformation.objects.update_or_create(employee_id=person, defaults={"reporting_manager_id": manager})


@MAIL
class ScheduledNoticeTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.hr = make_employee("Hr", "hr@sn.example", "9800000001")
        self.lead = make_employee("Lead", "lead@sn.example", "9800000002")
        self.dev = make_employee("Dev", "dev@sn.example", "9800000003")
        self.other = make_employee("Other", "other@sn.example", "9800000004")
        report_to(self.dev, self.lead)  # Lead is the only reporting manager
        grant(self.hr, "view_schedulednotice", "add_schedulednotice", "change_schedulednotice")
        self.client_hr = self.login(self.hr)

    def make_notice(self, minutes=-1, **extra):
        data = {"title": "Timesheets", "message": "Please close your timesheets.", "send_at": timezone.now() + timedelta(minutes=minutes)}
        data.update(extra)
        return ScheduledNotice.objects.create(**data)

    def test_only_reporting_managers_are_recipients(self):
        self.assertEqual(list(scheduled_notices.reporting_managers()), [self.lead])

    def test_a_due_notice_reaches_only_reporting_managers_by_bell_and_mail(self):
        notice = self.make_notice()
        self.assertEqual(scheduled_notices.send_due(), [notice.pk])
        notice.refresh_from_db()
        self.assertEqual((notice.status, notice.recipient_count), (NoticeStatus.SENT, 1))
        self.assertIsNotNone(notice.sent_at)
        self.assertEqual(Notification.objects.filter(recipient=self.lead.employee_user_id).count(), 1)
        self.assertIn("Timesheets", Notification.objects.get(recipient=self.lead.employee_user_id).verb)
        for person in (self.hr, self.dev, self.other):
            self.assertFalse(Notification.objects.filter(recipient=person.employee_user_id).exists())
        self.assertEqual([m.to for m in mail.outbox], [["lead@sn.example"]])
        self.assertEqual(mail.outbox[0].subject, "Timesheets")
        self.assertIn("Please close your timesheets.", mail.outbox[0].body)

    def test_a_notice_for_all_employees_reaches_everyone_active(self):
        everyone = {self.hr, self.lead, self.dev, self.other}
        self.make_notice(audience=NoticeAudience.ALL_EMPLOYEES)
        scheduled_notices.send_due()
        reached = {n.recipient_id for n in Notification.objects.all()}
        self.assertTrue({p.employee_user_id_id for p in everyone} <= reached)
        self.assertTrue({"hr@sn.example", "lead@sn.example", "dev@sn.example", "other@sn.example"} <= {a for m in mail.outbox for a in m.to})
        self.assertEqual(ScheduledNotice.objects.get().recipient_count, scheduled_notices.all_employees().count())

    def test_a_notice_is_sent_once(self):
        self.make_notice()
        self.assertEqual(len(scheduled_notices.send_due()), 1)
        self.assertEqual(scheduled_notices.send_due(), [])
        self.assertEqual(len(mail.outbox), 1)

    def test_a_future_or_cancelled_notice_is_not_sent(self):
        self.make_notice(minutes=60)
        self.make_notice(status=NoticeStatus.CANCELLED)
        self.assertEqual(scheduled_notices.send_due(), [])
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(Notification.objects.exists())

    def test_a_long_message_still_fits_the_bell(self):
        self.make_notice(message="word " * 200)
        scheduled_notices.send_due()
        self.assertLessEqual(len(Notification.objects.get().verb), 255)

    def test_hr_schedules_and_cancels_from_the_page(self):
        page = self.client_hr.get(reverse("vertex-scheduled-notices"))
        self.assertContains(page, "Scheduled Notices")
        self.assertContains(page, 'data-settings-native="true"')
        when = (timezone.localtime() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        response = self.client_hr.post(
            reverse("vertex-scheduled-notices"),
            {"title": "Reminder", "message": "Submit expenses", "audience": "all_employees", "send_at": when},
        )
        self.assertEqual(response.status_code, 302)
        notice = ScheduledNotice.objects.get()
        self.assertEqual((notice.status, notice.created_by), (NoticeStatus.SCHEDULED, self.hr))
        self.assertEqual(notice.audience, NoticeAudience.ALL_EMPLOYEES)
        self.assertContains(self.client_hr.get(reverse("vertex-scheduled-notices")), "Reminder")
        self.client_hr.post(reverse("vertex-scheduled-notice-cancel", args=[notice.pk]))
        notice.refresh_from_db()
        self.assertEqual(notice.status, NoticeStatus.CANCELLED)
        self.assertEqual(scheduled_notices.send_due(now=timezone.now() + timedelta(days=1)), [])

    def test_a_sent_notice_cannot_be_cancelled(self):
        notice = self.make_notice()
        scheduled_notices.send_due()
        self.client_hr.post(reverse("vertex-scheduled-notice-cancel", args=[notice.pk]))
        notice.refresh_from_db()
        self.assertEqual(notice.status, NoticeStatus.SENT)

    def test_bad_input_is_refused(self):
        url = reverse("vertex-scheduled-notices")
        past = (timezone.localtime() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        future = (timezone.localtime() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        for data in (
            {"title": "x", "message": "m", "audience": "reporting_managers", "send_at": past},  # in the past
            {"title": "x", "message": "   ", "audience": "reporting_managers", "send_at": future},  # blank message
            {"title": "", "message": "m", "audience": "reporting_managers", "send_at": future},  # no title
            {"title": "x", "message": "m", "audience": "reporting_managers", "send_at": "not a time"},
            {"title": "x", "message": "m", "audience": "everyone-on-earth", "send_at": future},  # unknown audience
        ):
            self.assertEqual(self.client_hr.post(url, data).status_code, 200)
        self.assertFalse(ScheduledNotice.objects.exists())

    def test_script_text_is_escaped_on_the_page(self):
        self.make_notice(minutes=60, title="<script>alert(1)</script>", message="<img src=x onerror=alert(1)>")
        page = self.client_hr.get(reverse("vertex-scheduled-notices"))
        self.assertNotContains(page, "<script>alert(1)</script>")
        self.assertNotContains(page, "<img src=x")

    def test_people_without_the_permission_are_kept_out(self):
        notice = self.make_notice(minutes=60)
        stranger = self.login(self.dev)
        self.assertNotEqual(stranger.get(reverse("vertex-scheduled-notices")).status_code, 200)
        stranger.post(reverse("vertex-scheduled-notices"), {"title": "x", "message": "m", "send_at": "2099-01-01T10:00"})
        stranger.post(reverse("vertex-scheduled-notice-cancel", args=[notice.pk]))
        notice.refresh_from_db()
        self.assertEqual((ScheduledNotice.objects.count(), notice.status), (1, NoticeStatus.SCHEDULED))
        viewer = make_employee("Viewer", "viewer@sn.example", "9800000005")
        grant(viewer, "view_schedulednotice")
        client = self.login(viewer)
        self.assertEqual(client.get(reverse("vertex-scheduled-notices")).status_code, 200)
        client.post(reverse("vertex-scheduled-notice-cancel", args=[notice.pk]))
        notice.refresh_from_db()
        self.assertEqual(notice.status, NoticeStatus.SCHEDULED)

    def test_the_settings_menu_lists_it_for_those_who_may_see_it(self):
        from django.test import RequestFactory

        from horilla.menu.settings_menu import settings_registry

        request = RequestFactory().get("/")
        request.user = self.hr.employee_user_id
        entries = {str(e["title"]): [str(i["label"]) for i in e["items"]] for e in settings_registry.get_entries(request)}
        self.assertIn("Scheduled Notices", entries.get("Vertex", []))
        request.user = self.dev.employee_user_id
        entries = {str(e["title"]): [str(i["label"]) for i in e["items"]] for e in settings_registry.get_entries(request)}
        self.assertNotIn("Scheduled Notices", entries.get("Vertex", []))
