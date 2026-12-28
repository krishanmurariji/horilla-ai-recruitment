"""
recruitment/tests/test_portal_document_upload.py

A document the candidate uploads in the Candidate Portal is marked submitted (the upload form leaves the status
to HR) and whoever asked for it is mailed, as the onboarding upload page does. A verified document is not the
candidate's to replace. HR uploading on the candidate's behalf, or looking at the portal, mails nobody.
"""

from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from chat.tests.test_portal import PortalBase
from horilla.test_access_control import grant
from recruitment.models import CandidateDocument, CandidateDocumentRequest

HX = {"HTTP_HX_REQUEST": "true"}


def inline(func, *args, **kwargs):
    return func(*args, **kwargs)


class PortalDocumentUploadTests(PortalBase):
    def setUp(self):
        super().setUp()
        self.doc_request = CandidateDocumentRequest.objects.create(
            title="PAN card", format="pdf", max_size=5, created_by=self.hr_user
        )
        self.doc_request.candidate_id.add(self.cand)
        self.document = CandidateDocument.objects.filter(
            candidate_id=self.cand, document_request_id=self.doc_request
        ).first() or CandidateDocument.objects.create(
            title="PAN card", candidate_id=self.cand, document_request_id=self.doc_request
        )
        grant(self.hr_user, "recruitment", "view_candidate")

    def upload(self, client):
        with mock.patch("base.mail_helpers.run_in_background", side_effect=inline):
            return client.post(
                reverse("candidate-file-upload", args=[self.document.pk]),
                {"title": "PAN card", "document": SimpleUploadedFile("pan.pdf", b"%PDF-1.4 x", "application/pdf")},
                **HX,
            )

    def saved(self):
        return CandidateDocument.objects.get(pk=self.document.pk)

    def test_the_candidates_upload_is_marked_submitted_and_mailed_to_who_asked(self):
        self.upload(self.candidate_client())
        document = self.saved()
        self.assertTrue(document.document)
        self.assertEqual(document.status, "submitted")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.hr.get_mail()])
        self.assertIn("PAN card", mail.outbox[0].subject)
        self.assertIn("Cara Cand", mail.outbox[0].subject)
        html = mail.outbox[0].alternatives[0][0]
        # the button opens the candidate's profile, where HR verifies it, not Onboarding
        self.assertIn(reverse("candidate-view-individual", args=[self.cand.pk]), html)
        self.assertIn("Open Candidate", html)
        self.assertNotIn("Open Onboarding", html)

    def test_a_rejected_document_sent_again_is_submitted_again(self):
        CandidateDocument.objects.filter(pk=self.document.pk).update(status="rejected", reject_reason="Blurry")
        self.upload(self.candidate_client())
        self.assertEqual(self.saved().status, "submitted")
        self.assertEqual(len(mail.outbox), 1)

    def test_a_request_nobody_is_known_to_have_made_is_still_submitted_but_mails_nobody(self):
        CandidateDocumentRequest.objects.filter(pk=self.doc_request.pk).update(created_by=None)
        self.upload(self.candidate_client())
        self.assertEqual(self.saved().status, "submitted")
        self.assertEqual(len(mail.outbox), 0)

    def test_a_verified_document_is_not_the_candidates_to_replace(self):
        CandidateDocument.objects.filter(pk=self.document.pk).update(status="approved", document="docs/verified.pdf")
        client = self.candidate_client()
        self.upload(client)
        document = self.saved()
        self.assertEqual(document.status, "approved")
        self.assertEqual(document.document.name, "docs/verified.pdf")
        self.assertEqual(len(mail.outbox), 0)
        # and the file viewer offers the candidate no upload button for it
        viewer = client.get(reverse("candidate-view-file", args=[self.document.pk]), **HX)
        self.assertNotContains(viewer, reverse("candidate-file-upload", args=[self.document.pk]))

    def test_hr_uploading_on_the_candidates_behalf_mails_nobody(self):
        self.upload(self.client_for(self.hr_user))
        document = self.saved()
        self.assertTrue(document.document)
        # an upload by HR keeps the status HR's own review uses for it
        self.assertEqual(document.status, "requested")
        self.assertEqual(len(mail.outbox), 0)

    def test_hr_looking_at_the_portal_is_not_taken_for_the_candidate(self):
        client = self.client_for(self.hr_user)
        session = client.session
        session["candidate_id"] = self.cand.pk  # how Recruitment opens a candidate's portal for HR
        session.save()
        self.upload(client)
        self.assertEqual(self.saved().status, "requested")
        self.assertEqual(len(mail.outbox), 0)
