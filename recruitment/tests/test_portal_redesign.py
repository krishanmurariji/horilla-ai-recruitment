"""
recruitment/tests/test_portal_redesign.py

The candidate portal's design: the top bar (company, log out), the profile card (initials until the candidate
adds a photo, status, progress line, email and phone), the job card, and cards that show only once there is
something in them (interviews first while one is coming up, the offer beside the onboarding team). Also the
portal's own photo addresses: the candidate's photo, and the photos of the people they deal with.
"""

import datetime
import io
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from chat.tests.test_portal import PortalBase
from employee.models import Employee
from recruitment.models import (
    Candidate,
    CandidateDocument,
    CandidateLOIResponse,
    InterviewSchedule,
    Recruitment,
    Skill,
    Stage,
)

TODAY = datetime.date.today()


def picture_bytes(fmt="PNG", size=(96, 96)):
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 120, 200)).save(buffer, fmt)
    return buffer.getvalue()


def picture(name="me.png", fmt="PNG"):
    return SimpleUploadedFile(name, picture_bytes(fmt), content_type=f"image/{fmt.lower()}")


def read(response):
    """
    The body of a file response. Reading it to the end closes it the way the test client expects:
    calling close() directly would fire request_finished and close the test's database connection.
    """
    return b"".join(response.streaming_content)


class PortalPageBase(PortalBase):
    def context(self, client=None):
        return self.portal(client).context

    def staff_client(self):
        """HR looking at the candidate's portal from Recruitment."""
        client = self.client_for(self.hr_user)
        session = client.session
        session["candidate_id"] = self.cand.pk
        session.save()
        return client

    def interview(self, day, at=datetime.time(10, 0), *interviewers):
        interview = InterviewSchedule.objects.create(candidate_id=self.cand, interview_date=day, interview_time=at)
        interview.employee_id.add(*interviewers)
        return interview

    def set_stage(self, stage_type):
        stage = Stage.objects.create(recruitment_id=self.rec, stage=f"{stage_type} (test)", stage_type=stage_type)
        Candidate.objects.filter(pk=self.cand.pk).update(stage_id=stage)


class TopBarAndProfileTests(PortalPageBase):
    def test_top_bar_shows_the_company_and_log_out(self):
        page = self.portal()
        self.assertContains(page, 'class="cp-topbar"')
        self.assertContains(page, "<strong>Chat Co</strong>")
        self.assertContains(page, "Candidate portal")
        # no logo file: the company's first letter stands in
        self.assertContains(page, '<span class="cp-brand__mark" aria-hidden="true">C</span>')
        self.assertContains(page, 'action="%s"' % reverse("candidate-logout"))
        self.assertContains(page, "candidate_portal.css")
        self.assertContains(page, "viewport-fit=cover")
        # the old tabs and phone bar are gone
        self.assertNotContains(page, "cp-bottomnav")
        self.assertNotContains(page, 'role="tab"')

    def test_profile_shows_initials_status_email_and_phone(self):
        Candidate.objects.filter(pk=self.cand.pk).update(email="rachita@example.com", mobile="9876543210")
        page = self.portal()
        self.assertContains(page, '<span aria-hidden="true">CC</span>')
        self.assertContains(page, "cp-pill--gray")
        self.assertContains(page, 'href="mailto:rachita@example.com"')
        self.assertContains(page, 'href="tel:9876543210"')
        self.assertContains(page, 'id="cpPhotoForm"')
        self.assertContains(page, "Add a photo")

    def test_status_follows_onboarding_and_joining(self):
        Candidate.objects.filter(pk=self.cand.pk).update(hired=True, start_onboard=True)
        self.assertEqual(str(self.context()["candidate_status"]["label"]), "Onboarding")
        Candidate.objects.filter(pk=self.cand.pk).update(converted=True)
        self.assertEqual(str(self.context()["candidate_status"]["label"]), "Joined")

    def test_the_progress_line_follows_the_candidate(self):
        def states():
            return [step["state"] for step in self.context()["journey"]]

        self.assertEqual(states(), ["current", "todo", "todo", "todo", "todo"])
        self.set_stage("interview")
        self.assertEqual(states(), ["done", "current", "todo", "todo", "todo"])
        self.assertContains(self.portal(), 'aria-current="step"')
        self.set_stage("offered")
        self.assertEqual(states(), ["done", "done", "current", "todo", "todo"])
        Candidate.objects.filter(pk=self.cand.pk).update(converted=True, joining_date=TODAY)
        self.assertEqual(set(states()), {"done"})

    def test_staff_see_the_portal_without_photo_button_or_log_out(self):
        page = self.portal(self.staff_client())
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="cpPhotoForm"')
        self.assertNotContains(page, reverse("candidate-logout"))


class JobCardTests(PortalPageBase):
    def test_the_job_card_shows_the_job(self):
        self.rec.skills.add(Skill.objects.create(title="Django"), Skill.objects.create(title="Python"))
        page = self.portal()
        self.assertContains(page, "Dev hiring")
        self.assertContains(page, "<strong>Dev</strong>")
        self.assertContains(page, "<strong>Eng</strong>")
        self.assertContains(page, "Applied on")
        self.assertContains(page, "<li>Django</li>")
        self.assertContains(page, "<li>Python</li>")
        self.assertNotContains(page, "Joining date")
        Candidate.objects.filter(pk=self.cand.pk).update(joining_date=datetime.date(2027, 1, 25))
        page = self.portal()
        self.assertContains(page, "Joining date")
        self.assertContains(page, "25 Jan 2027")

    def test_the_description_loses_empty_edge_paragraphs_and_any_script(self):
        Recruitment.objects.filter(pk=self.rec.pk).update(
            description='<p><br></p><h3>About the role</h3><p>Build things.</p><script>alert("x")</script><p>&nbsp;</p>'
        )
        page = self.portal()
        self.assertTrue(page.context["job"]["description"].startswith("<h3>About the role</h3>"))
        self.assertContains(page, "<h3>About the role</h3>")
        self.assertNotContains(page, "<script>alert")

    def test_no_description_no_details(self):
        Recruitment.objects.filter(pk=self.rec.pk).update(description="<p><br></p>")
        self.assertNotContains(self.portal(), "cp-job__desc")


class CardsTests(PortalPageBase):
    def test_nothing_yet_shows_one_note(self):
        page = self.portal()
        self.assertEqual(page.context["portal_sections"], [])
        self.assertContains(page, 'class="cp-card cp-waiting')
        for section in ("cp-schedule-interview", "cp-documents", "cp-my-task"):
            self.assertNotContains(page, f'id="{section}"')

    def test_a_card_appears_once_it_has_a_record(self):
        self.interview(TODAY)
        page = self.portal()
        self.assertEqual(page.context["portal_sections"], ["schedule-interview"])
        self.assertContains(page, 'id="cp-schedule-interview"')
        self.assertNotContains(page, 'id="cp-documents"')
        self.assertNotContains(page, 'class="cp-card cp-waiting')

        CandidateDocument.objects.create(title="PAN card", candidate_id=self.cand)
        page = self.portal()
        self.assertEqual(page.context["portal_sections"], ["schedule-interview", "documents"])
        self.assertContains(page, "PAN card")
        # documents without tasks take the whole row
        self.assertContains(page, 'class="cp-card cp-section cp-span-12" id="cp-documents"')

    def test_interviews_come_first_while_one_is_coming_up(self):
        CandidateDocument.objects.create(title="PAN card", candidate_id=self.cand)
        self.interview(TODAY - datetime.timedelta(days=3))
        page = self.portal().content.decode()
        # all behind them: the interviews move below the rest
        self.assertLess(page.index('id="cp-documents"'), page.index('id="cp-schedule-interview"'))

        soon = TODAY + datetime.timedelta(days=3)
        self.interview(soon, datetime.time(10, 30))
        response = self.portal()
        page = response.content.decode()
        self.assertLess(page.index('id="cp-schedule-interview"'), page.index('id="cp-documents"'))
        self.assertContains(response, "cp-iv__next")
        self.assertContains(response, "10:30 AM")
        self.assertContains(response, soon.strftime("%A"))

    def test_the_offer_is_wide_alone_and_beside_the_onboarding_team(self):
        now = timezone.now()
        CandidateLOIResponse.objects.create(
            candidate_id=self.cand, token="tok-accepted", status="accepted", last_sent_at=now, responded_at=now
        )
        page = self.portal()
        self.assertContains(page, "cp-offer--accepted cp-span-12 cp-offer--wide")
        self.finalize()
        page = self.portal()
        self.assertContains(page, "cp-offer--accepted cp-span-4")
        self.assertContains(page, 'class="cp-card cp-team cp-span-8"')

    def test_task_update_keeps_the_interviews_list(self):
        self.interview(TODAY)
        response = self.candidate_client().get(reverse("candidate-task-self-update", args=[999999]))
        self.assertContains(response, "cp-iv--today")


class CandidatePhotoTests(PortalPageBase):
    @property
    def url(self):
        return reverse("candidate-portal-photo")

    def upload(self, file, client=None, htmx=True):
        headers = {"HX-Request": "true"} if htmx else {}
        return (client or self.candidate_client()).post(self.url, {"photo": file}, headers=headers)

    def test_the_candidate_adds_a_photo(self):
        client = self.candidate_client()
        self.assertEqual(client.get(self.url).status_code, 404)
        response = self.upload(picture(), client)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your photo is updated.")
        self.assertContains(response, self.url + "?v=")
        self.assertContains(response, "Change photo")
        candidate = self.candidate()
        self.assertTrue(candidate.profile)
        self.assertTrue(candidate.profile_thumbnail)
        # the photo comes through the portal: the candidate is not signed in to open media
        photo = client.get(self.url)
        self.assertEqual(photo.status_code, 200)
        self.assertTrue(photo["Content-Type"].startswith("image/"))
        self.assertIn("private", photo["Cache-Control"])
        self.assertTrue(read(photo))

    def test_a_file_that_is_not_a_picture_is_turned_down(self):
        response = self.upload(SimpleUploadedFile("notes.txt", b"not a picture", content_type="text/plain"))
        self.assertContains(response, "That file is not a picture.")
        self.assertFalse(self.candidate().profile)

    def test_a_fake_picture_is_stopped_before_the_page(self):
        # the upload handler refuses a .png that is not really a picture; the page's script then says so
        response = self.upload(SimpleUploadedFile("me.png", b"not a picture", content_type="image/png"))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.candidate().profile)
        self.assertContains(self.portal(), "data-failed=")

    def test_other_picture_types_are_turned_down(self):
        response = self.upload(picture("me.bmp", "BMP"))
        self.assertContains(response, "Choose a JPG, PNG, GIF or WEBP picture.")
        self.assertFalse(self.candidate().profile)

    def test_a_picture_that_is_too_big_is_turned_down(self):
        with mock.patch("recruitment.views.portal_photos.MAX_PROFILE_IMAGE_SIZE", 10):
            response = self.upload(picture())
        self.assertContains(response, "The picture is too big.")
        self.assertFalse(self.candidate().profile)

    def test_without_htmx_it_goes_back_to_the_portal(self):
        response = self.upload(picture(), htmx=False)
        self.assertRedirects(response, reverse("candidate-self-status-tracking"), fetch_redirect_response=False)
        self.assertTrue(self.candidate().profile)

    def test_staff_cannot_change_it_from_the_portal(self):
        self.assertEqual(self.upload(picture(), self.staff_client()).status_code, 404)
        self.assertFalse(self.candidate().profile)

    def test_nothing_without_a_candidate_session(self):
        self.assertEqual(Client().get(self.url).status_code, 404)
        self.assertEqual(self.upload(picture(), Client()).status_code, 404)

    def test_a_rejected_candidate_cannot_change_it(self):
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        self.assertEqual(self.upload(picture()).status_code, 404)


class PersonPhotoTests(PortalPageBase):
    def give_photo(self, employee, name="face.png"):
        stored = default_storage.save(f"employee/profile/{name}", ContentFile(picture_bytes()))
        Employee.objects.filter(pk=employee.pk).update(employee_profile=stored)

    def url(self, employee):
        return reverse("candidate-portal-person-photo", args=[employee.pk])

    def test_an_interviewers_photo_is_shown_to_their_candidate_only(self):
        self.give_photo(self.amy)
        client = self.candidate_client()
        self.assertEqual(client.get(self.url(self.amy)).status_code, 404)
        self.interview(TODAY + datetime.timedelta(days=1), datetime.time(10), self.amy)
        response = client.get(self.url(self.amy))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("image/"))
        self.assertTrue(read(response).startswith(b"\x89PNG"))
        # the interview card uses it
        self.assertContains(self.portal(), self.url(self.amy) + "?v=")
        # someone the candidate does not deal with stays private
        self.give_photo(self.hr, "hr.png")
        self.assertEqual(client.get(self.url(self.hr)).status_code, 404)
        # and nobody without a candidate session gets it
        self.assertEqual(Client().get(self.url(self.amy)).status_code, 404)

    def test_reporting_manager_and_buddy_photos_once_onboarding_is_finalized(self):
        self.give_photo(self.ben)
        client = self.candidate_client()
        self.assertEqual(client.get(self.url(self.ben)).status_code, 404)
        self.finalize()
        response = client.get(self.url(self.ben))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(read(response))
        self.assertContains(self.portal(), self.url(self.ben) + "?v=")

    def test_no_photo_or_not_a_plain_picture_is_not_served(self):
        self.finalize()
        client = self.candidate_client()
        self.assertEqual(client.get(self.url(self.amy)).status_code, 404)
        # an SVG can carry script: never served as the person's photo
        stored = default_storage.save("employee/profile/amy.svg", ContentFile(b"<svg xmlns='http://www.w3.org/2000/svg'/>"))
        Employee.objects.filter(pk=self.amy.pk).update(employee_profile=stored)
        self.assertEqual(client.get(self.url(self.amy)).status_code, 404)
