"""
vertex/tests/test_email_notifications.py

Every Vertex bell notification is also e-mailed on the company letterhead (as in the original ArielVertex
portal): same letterhead as leave, payroll and recruitment mails, a greeting, the notice, and an
"Open in Ariel HR" button. Events that already send their own fuller mail do not send a second one.
"""

from django.core import mail
from django.test import TestCase, override_settings

from base.mail_letterhead import render_letterhead_content
from horilla.horilla_middlewares import _thread_locals
from vertex.notify import notify_employees, site_link
from vertex.tests.test_projects import make_employee

MAIL = override_settings(
    VERTEX_EMAIL_NOTIFICATIONS=True,
    VERTEX_EMAIL_BACKGROUND=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CSRF_TRUSTED_ORIGINS=["https://hr.example.com"],
)


@MAIL
class VertexNotificationMailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        _thread_locals.request = None  # a request left behind by an earlier test names a user that no longer exists
        cls.boss = make_employee("Boss", "boss@n.example", "9700000001")
        cls.ann = make_employee("Ann", "ann@n.example", "9700000002")
        cls.bob = make_employee("Bob", "bob@n.example", "9700000003")

    def setUp(self):
        _thread_locals.request = None
        mail.outbox.clear()

    def test_a_notification_is_also_mailed_with_a_greeting_and_a_link(self):
        notify_employees(self.boss, [self.ann], "Your appraisal was released", "/vertex/appraisals/7/")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["ann@n.example"])
        self.assertEqual(message.subject, "Your appraisal was released")
        html = message.alternatives[0][0]
        self.assertIn("Ann", html)
        self.assertIn("https://hr.example.com/vertex/appraisals/7/", html)
        self.assertIn("Open in Ariel HR", html)
        self.assertIn("Vertex Team", html)

    def test_everyone_told_gets_one_mail_and_the_sender_none(self):
        notify_employees(self.boss, [self.boss, self.ann, self.bob], "Hello", "/vertex/")
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["ann@n.example", "bob@n.example"])

    def test_the_mail_uses_the_same_letterhead_as_the_other_sections(self):
        notify_employees(self.boss, [self.ann], "Same letterhead", "/vertex/")
        html = mail.outbox[0].alternatives[0][0]
        body = html.split("Hi <strong>", 1)  # the shared letterhead wraps whatever body it is given
        self.assertEqual(len(body), 2)
        from base.mail_helpers import action_button, greeting, paragraph

        expected, _company, _logo = render_letterhead_content(
            greeting("Ann") + paragraph("Same letterhead") + action_button("https://hr.example.com/vertex/", "Open in Ariel HR"),
            tag_label="Vertex",
            team_label="Vertex Team",
        )
        self.assertEqual(" ".join(html.split()), " ".join(expected.split()))

    def test_nothing_typed_can_become_markup_in_the_mail(self):
        notify_employees(self.boss, [self.ann], "<script>alert(1)</script> done", "/vertex/")
        html = mail.outbox[0].alternatives[0][0]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_no_mail_for_a_person_without_an_address(self):
        self.bob.email = ""
        self.bob.save()
        notify_employees(self.boss, [self.bob], "No address", "/vertex/")
        self.assertEqual(mail.outbox, [])

    def test_events_that_send_their_own_mail_can_skip_this_one(self):
        notify_employees(self.boss, [self.ann], "Own mail", "/vertex/", email=False)
        self.assertEqual(mail.outbox, [])

    def test_the_switch_turns_the_mail_off_but_not_the_bell(self):
        from notifications.models import Notification

        with self.settings(VERTEX_EMAIL_NOTIFICATIONS=False):
            sent = notify_employees(self.boss, [self.ann], "Bell only", "/vertex/")
        self.assertEqual(sent, 1)
        self.assertEqual(mail.outbox, [])
        self.assertTrue(Notification.objects.filter(verb="Bell only").exists())

    def test_a_mail_failure_never_breaks_the_notification(self):
        with self.settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="127.0.0.1", EMAIL_PORT=1):
            sent = notify_employees(self.boss, [self.ann], "Server down", "/vertex/")
        self.assertEqual(sent, 1)

    def test_a_relative_path_becomes_an_absolute_address(self):
        self.assertEqual(site_link("/vertex/x/"), "https://hr.example.com/vertex/x/")
        self.assertEqual(site_link("https://other.example/y"), "https://other.example/y")
