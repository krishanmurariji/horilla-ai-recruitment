"""
A company whose logo file is gone from disk: the letterhead mail is re-rendered without the logo.
That re-render used to put a bare tuple in message.alternatives, which Django 5.2 can't serialise,
so every such mail failed on SMTP and the file backends ("'tuple' object has no attribute 'content'").
"""

from django.core import mail
from horilla.isolated_testcase import IsolatedTestCase

from base.mail_letterhead import build_letterhead_email
from base.models import Company


class MissingLogoLetterheadTests(IsolatedTestCase):
    def setUp(self):
        self.company = Company.objects.create(
            company="Test Co", address="x", country="x", state="x", city="x", zip="00000"
        )
        # points at a file that is not on disk
        Company.objects.filter(pk=self.company.pk).update(icon="base/icon/missing-logo.png")
        self.company.refresh_from_db()

    def build(self):
        return build_letterhead_email(
            subject="Document requested", content_html="<p>Please upload</p>",
            to="jane@example.com", company=self.company,
        )

    def test_the_message_still_serialises(self):
        message = self.build()
        raw = message.message().as_string()
        self.assertIn("Please upload", raw)

    def test_the_html_has_no_broken_logo(self):
        message = self.build()
        self.assertEqual(len(message.alternatives), 1)
        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertNotIn("cid:letterhead_logo", html)

    def test_it_sends(self):
        self.build().send()
        self.assertEqual(len(mail.outbox), 1)
