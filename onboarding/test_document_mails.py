"""
Mails for a candidate's documents, built in (no template or automation): asked for a document ->
mail to the candidate; accepted -> mail to the candidate; submitted -> mail to the employee who
made the request.
"""

from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.test_access_control import HX, AccessTestCase
from onboarding import document_mails, stepper
from onboarding.models import OnboardingPortal
from recruitment.models import Candidate, CandidateDocument, CandidateDocumentRequest, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def inline(func, *args, **kwargs):
    return func(*args, **kwargs)


@override_settings(STORAGES=PLAIN_STATIC)
class DocumentMailSetup(AccessTestCase):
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
        self.request_obj = CandidateDocumentRequest.objects.create(
            title="Passport", format="pdf", max_size=5, is_mandatory=True,
            description="First page", created_by=self.hr_user,
        )
        self.request_obj.candidate_id.add(self.candidate)
        self.document = CandidateDocument.objects.filter(candidate_id=self.candidate).first() or (
            CandidateDocument.objects.create(
                title="Passport", candidate_id=self.candidate, document_request_id=self.request_obj
            )
        )


@override_settings(STORAGES=PLAIN_STATIC)
class CandidateDocumentMailTests(DocumentMailSetup):
    # ---- the mails themselves
    def test_the_candidate_is_told_what_is_wanted_and_to_sign_in_to_the_portal(self):
        document_mails.notify_candidate_document_requested(self.candidate, self.request_obj)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["jane@example.com"])
        self.assertIn("Passport", mail.outbox[0].subject)
        html = mail.outbox[0].alternatives[0][0]
        for text in ("Passport", "PDF", "5 MB", "First page", "Required", "Candidate Portal", "Documents section"):
            self.assertIn(text, html)
        # no button and no link into an upload page
        self.assertNotIn("Upload Document", html)
        self.assertNotIn("document-upload", html)

    def test_an_accepted_document_is_confirmed_to_the_candidate(self):
        document_mails.notify_candidate_document_approved(self.document)
        self.assertEqual(mail.outbox[0].to, ["jane@example.com"])
        self.assertIn("accepted", mail.outbox[0].subject.lower())

    def test_the_employee_who_made_the_request_hears_about_the_submission(self):
        document_mails.notify_document_submitted(self.document, "https://hr.test/onboarding/")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.hr.get_mail()])
        self.assertIn("Jane Doe", mail.outbox[0].subject)
        self.assertIn("https://hr.test/onboarding/", mail.outbox[0].alternatives[0][0])

    def test_a_request_with_no_known_creator_sends_nothing(self):
        CandidateDocumentRequest.objects.filter(pk=self.request_obj.pk).update(created_by=None)
        self.request_obj.refresh_from_db()
        self.assertFalse(document_mails.notify_document_submitted(self.document, "https://hr.test/"))
        self.assertEqual(len(mail.outbox), 0)

    def test_a_candidate_without_an_email_gets_nothing(self):
        Candidate.objects.filter(pk=self.candidate.pk).update(email="")
        self.candidate.refresh_from_db()
        self.assertFalse(document_mails.notify_candidate_document_requested(self.candidate, self.request_obj, "x"))

    def test_what_staff_typed_cannot_inject_html_into_the_mail(self):
        self.request_obj.title = "<script>alert(1)</script>"
        self.request_obj.save()
        document_mails.notify_candidate_document_requested(self.candidate, self.request_obj)
        self.assertNotIn("<script>alert(1)</script>", mail.outbox[0].alternatives[0][0])

    # ---- the places that send them
    def test_asking_for_a_document_in_onboarding_mails_the_candidate(self):
        self.client.force_login(self.hr_user)
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline), \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("onboarding-stepper-document-request", kwargs={"pk": self.candidate.pk}),
                {"title": "Visa", "format": "pdf", "max_size": 5, "is_mandatory": "on", "description": "d"},
                **HX,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Visa", mail.outbox[0].subject)
        self.assertNotIn("/onboarding/document-upload/", mail.outbox[0].alternatives[0][0])

    def test_asking_for_the_same_document_twice_mails_once(self):
        self.client.force_login(self.hr_user)
        data = {"title": "Visa", "format": "pdf", "max_size": 5, "description": "d"}
        url = reverse("onboarding-stepper-document-request", kwargs={"pk": self.candidate.pk})
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline), \
                self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, data, **HX)
            self.client.post(url, data, **HX)
        self.assertEqual(len(mail.outbox), 1)

    def test_asking_from_the_candidates_profile_mails_the_candidate_too(self):
        # the other screen that creates a document request (the recruitment candidate profile)
        self.client.force_login(self.hr_user)
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline), \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("candidate-document-request"),
                {"title": "Degree", "candidate_id": [self.candidate.pk], "format": "pdf", "max_size": 4, "description": "x"},
                **HX,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([m.to for m in mail.outbox], [["jane@example.com"]])
        self.assertIn("Degree", mail.outbox[0].subject)
        self.assertNotIn("/onboarding/document-upload/", mail.outbox[0].alternatives[0][0])

    def test_adding_the_same_candidate_again_does_not_mail_again(self):
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline), \
                self.captureOnCommitCallbacks(execute=True):
            self.request_obj.candidate_id.add(self.candidate)  # already on it
        self.assertEqual(len(mail.outbox), 0)

    def test_a_request_made_without_a_web_request_still_mails(self):
        # e.g. from the API or a script: no request to take an address from
        second = CandidateDocumentRequest.objects.create(title="Photo", format="any", created_by=self.hr_user)
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline), \
                self.captureOnCommitCallbacks(execute=True):
            second.candidate_id.add(self.candidate)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("/onboarding/document-upload/", mail.outbox[0].alternatives[0][0])

    def test_the_candidate_uploading_through_their_link_mails_the_request_creator(self):
        OnboardingPortal.objects.create(candidate_id=self.candidate, token="tok123", used=False)
        session = self.client.session
        session["candidate_id"] = self.candidate.pk  # signed in to the Candidate Portal
        session.save()
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline):
            self.client.post(
                reverse("document-upload", kwargs={"token": "tok123"}),
                {f"doc_request_{self.request_obj.pk}": SimpleUploadedFile("p.pdf", b"%PDF-1.4 x")},
            )
        recipients = [m.to for m in mail.outbox]
        self.assertIn([self.hr.get_mail()], recipients)


@override_settings(STORAGES=PLAIN_STATIC)
class UploadPageNeedsASignIn(DocumentMailSetup):
    """The documents page of an onboarding link is not open to whoever holds the link."""

    TOKEN = "tok-signin"

    def setUp(self):
        super().setUp()
        OnboardingPortal.objects.create(candidate_id=self.candidate, token=self.TOKEN, used=False)
        self.url = reverse("document-upload", kwargs={"token": self.TOKEN})
        self.file = {f"doc_request_{self.request_obj.pk}": SimpleUploadedFile("p.pdf", b"%PDF-1.4 x")}

    def uploaded(self):
        return bool(CandidateDocument.objects.filter(candidate_id=self.candidate).exclude(document="").exists())

    def sign_in_as_candidate(self, candidate):
        session = self.client.session
        session["candidate_id"] = candidate.pk
        session.save()

    def test_someone_with_only_the_link_is_sent_to_the_candidate_portal_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("candidate-login"))

    def test_someone_with_only_the_link_cannot_upload(self):
        response = self.client.post(self.url, self.file)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.uploaded())

    def test_the_candidate_signed_in_to_the_portal_can_open_it_and_upload(self):
        self.sign_in_as_candidate(self.candidate)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline):
            self.client.post(self.url, self.file)
        self.assertTrue(self.uploaded())

    def test_a_different_candidate_signed_in_cannot_use_this_link(self):
        other = Candidate.objects.create(
            name="Other", email="other@example.com", recruitment_id=self.candidate.recruitment_id,
            job_position_id=self.candidate.job_position_id,
        )
        self.sign_in_as_candidate(other)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.post(self.url, self.file)
        self.assertFalse(self.uploaded())

    def test_the_candidate_partway_through_this_onboarding_session_can_continue(self):
        session = self.client.session
        session["onboarding_pending_user"] = {"username": self.candidate.email, "password": "x"}
        session.save()
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_someone_elses_pending_onboarding_session_does_not_count(self):
        session = self.client.session
        session["onboarding_pending_user"] = {"username": "someone-else@example.com", "password": "x"}
        session.save()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_staff_who_may_change_candidates_can_open_it(self):
        self.client.force_login(self.hr_user)  # a superuser in this test class
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_a_signed_in_employee_without_that_permission_cannot(self):
        self.client.force_login(self.stranger_user)
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_a_wrong_token_is_still_not_found(self):
        response = self.client.get(reverse("document-upload", kwargs={"token": "nope"}))
        self.assertEqual(response.status_code, 200)  # the 404 page is rendered, not the upload page
        self.assertNotContains(response, "doc_request_")


@override_settings(STORAGES=PLAIN_STATIC)
class ReminderMail(DocumentMailSetup):
    def reminder(self):
        document = CandidateDocument.objects.filter(candidate_id=self.candidate).first()
        self.client.force_login(self.hr_user)
        response = self.client.post(
            reverse("onboarding-stepper-document-remind", kwargs={"pk": self.candidate.pk, "doc_id": document.pk})
        )
        return response, document

    def test_the_reminder_has_no_button_and_no_link(self):
        mail.outbox.clear()
        response, _document = self.reminder()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("Passport", html)
        self.assertIn("Candidate Portal", html)
        self.assertNotIn("Upload Document", html)
        self.assertNotIn("document-upload", html)
        self.assertNotIn("onboarding/", html)

    def test_sending_a_reminder_does_not_create_or_reset_an_upload_link(self):
        OnboardingPortal.objects.create(candidate_id=self.candidate, token="keep-me", used=True)
        self.reminder()
        portal = OnboardingPortal.objects.get(candidate_id=self.candidate)
        self.assertEqual((portal.token, portal.used), ("keep-me", True))


@override_settings(STORAGES=PLAIN_STATIC)
class UploadFillsTheRequest(DocumentMailSetup):
    """Uploading on the onboarding link fills the row the request made, not a second one."""

    TOKEN = "tok-fill"

    def setUp(self):
        super().setUp()
        OnboardingPortal.objects.create(candidate_id=self.candidate, token=self.TOKEN, used=False)
        session = self.client.session
        session["candidate_id"] = self.candidate.pk
        session.save()

    def upload(self):
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline):
            self.client.post(
                reverse("document-upload", kwargs={"token": self.TOKEN}),
                {f"doc_request_{self.request_obj.pk}": SimpleUploadedFile("p.pdf", b"%PDF-1.4 x")},
            )

    def rows(self):
        return CandidateDocument.objects.filter(candidate_id=self.candidate, document_request_id=self.request_obj)

    def test_there_is_one_row_for_the_request(self):
        self.upload()
        self.assertEqual(self.rows().count(), 1)

    def test_the_row_is_submitted_under_the_request_title(self):
        self.upload()
        row = self.rows().get()
        self.assertEqual(row.status, "submitted")
        self.assertTrue(row.document)
        self.assertEqual(row.title, "Passport")

    def test_uploading_again_replaces_the_file_in_the_same_row(self):
        self.upload()
        self.upload()
        self.assertEqual(self.rows().count(), 1)

    def test_adding_another_candidate_keeps_this_rows_title(self):
        self.upload()
        other = Candidate.objects.create(
            name="Other", email="other@example.com", recruitment_id=self.candidate.recruitment_id,
            job_position_id=self.candidate.job_position_id,
        )
        self.request_obj.candidate_id.add(other)
        self.assertEqual(self.rows().get().title, "Passport")
        self.assertEqual(
            CandidateDocument.objects.get(candidate_id=other, document_request_id=self.request_obj).title,
            "Upload Passport",
        )
