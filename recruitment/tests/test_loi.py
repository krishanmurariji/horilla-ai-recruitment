"""
Letter of Intent: a failed send leaves nothing that looks sent, the optional joining date is shown in
the letter and saved on the candidate, and the sender gets a bell notification when the candidate answers.
"""

from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from notifications.models import Notification

from base.models import Company, Department, JobPosition
from horilla.test_access_control import AccessTestCase
from recruitment.models import Candidate, CandidateLOIResponse, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class LOITests(AccessTestCase):
    def setUp(self):
        super().setUp()
        company = Company.objects.create(company="Test Co", address="x", country="x", state="x", city="x", zip="0")
        department = Department.objects.create(department="Eng")
        job = JobPosition.objects.create(job_position="Dev", department_id=department)
        recruitment = Recruitment.objects.create(
            title="Dev", closed=False, is_active=True, company_id=company, job_position_id=job
        )
        recruitment.open_positions.add(job)
        self.candidate = Candidate.objects.create(
            name="Jane Doe", email="jane@example.com", recruitment_id=recruitment, job_position_id=job
        )
        self.hr_user.is_superuser = True
        self.hr_user.save()
        self.client.force_login(self.hr_user)
        self.url = reverse("send-loi", kwargs={"cand_id": self.candidate.pk})

    def send(self, **extra):
        return self.client.post(self.url, {"message": "We'd like you to join.", **extra}, HTTP_HX_REQUEST="true")

    def test_a_failed_send_leaves_no_link_and_no_badge(self):
        with mock.patch("django.core.mail.EmailMessage.send", side_effect=RuntimeError("no mailbox")):
            self.send()
        self.assertFalse(CandidateLOIResponse.objects.filter(candidate_id=self.candidate).exists())
        self.assertIsNone(self.candidate.get_latest_loi_response())
        self.candidate.refresh_from_db()
        self.assertNotEqual(self.candidate.offer_letter_status, "sent")

    def test_an_unsent_row_does_not_count_as_sent(self):
        CandidateLOIResponse.objects.create(candidate_id=self.candidate, token="unsent")
        self.assertIsNone(self.candidate.get_latest_loi_response())

    def test_the_joining_date_is_in_the_letter_and_saved(self):
        self.send(joining_date="2027-01-25")
        self.assertIn("25 January 2027", mail.outbox[0].alternatives[0][0])
        self.candidate.refresh_from_db()
        self.assertEqual(str(self.candidate.joining_date), "2027-01-25")

    def test_no_joining_date_leaves_it_alone(self):
        self.send()
        self.candidate.refresh_from_db()
        self.assertIsNone(self.candidate.joining_date)
        self.assertNotIn("Joining date", mail.outbox[0].alternatives[0][0])

    def test_accepting_rings_the_senders_bell(self):
        self.send()
        token = CandidateLOIResponse.objects.get(candidate_id=self.candidate).token
        self.client.logout()
        self.client.post(reverse("loi-response", kwargs={"token": token, "action": "accept"}))
        note = Notification.objects.filter(recipient=self.hr_user).latest("timestamp")
        self.assertIn("Jane Doe accepted", note.verb)
        self.assertEqual(note.data["label"], "Jane Doe")

    def test_opening_the_link_only_asks(self):
        self.send()
        token = CandidateLOIResponse.objects.get(candidate_id=self.candidate).token
        sent = len(mail.outbox)
        self.client.logout()
        for action in ("accept", "decline"):
            url = reverse("loi-response", kwargs={"token": token, "action": action})
            page = self.client.get(url)
            self.assertContains(page, '<form method="post">')
            self.client.head(url)
        answer = CandidateLOIResponse.objects.get(token=token)
        self.assertEqual((answer.status, answer.responded_at), ("pending", None))
        self.assertEqual(len(mail.outbox), sent)

    def test_the_first_answer_stands(self):
        self.send()
        token = CandidateLOIResponse.objects.get(candidate_id=self.candidate).token
        accept, decline = (reverse("loi-response", kwargs={"token": token, "action": a}) for a in ("accept", "decline"))
        self.client.post(accept)
        self.client.post(decline)
        self.assertEqual(CandidateLOIResponse.objects.get(token=token).status, "accepted")
        self.assertNotContains(self.client.get(decline), "<form")
        self.assertEqual(self.client.get(accept.replace("/accept/", "/maybe/")).status_code, 404)

    def test_the_window_does_not_ask_for_a_joining_date(self):
        page = self.client.get(reverse("send-loi-form", kwargs={"cand_id": self.candidate.pk}), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Dear Jane Doe")
        self.assertNotContains(page, "joining_date")
