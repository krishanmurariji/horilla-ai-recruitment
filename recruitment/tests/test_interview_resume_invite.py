"""
The candidate's resume goes on the Teams / Outlook invitation of an interview - the mail that shares the
meeting link - so interviewers get it together with the link, and no extra mail is sent.

Checked live against Microsoft 365: a file sent inside the create-event request is silently ignored, so the event
is created first WITHOUT its attendees, the file is added to it, and only then are the attendees added (which is
when Outlook sends the one invitation). Files under 3 MB are one request; bigger ones use an upload session.
A resume that is missing, unreadable or too large - or a file Microsoft refuses - never stops the meeting.
"""

import base64
import datetime
import shutil
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from base.models import Company, Department, JobPosition
from horilla.horilla_middlewares import _thread_locals
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import make_employee
from outlook_auth import methods as teams
from outlook_auth.models import OutlookMeeting
from recruitment import interview_resume
from recruitment.models import Candidate, InterviewSchedule, Recruitment, RecruitmentGeneralSetting

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
FUTURE = datetime.date.today() + datetime.timedelta(days=3)
FILE = {"name": "cv.pdf", "content": PDF, "content_type": "application/pdf"}


class ResumeForInviteTests(IsolatedTestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        company = Company.objects.create(company="Co", address="x", country="x", state="x", city="x", zip="00000")
        department = Department.objects.create(department="Engineering")
        self.job = JobPosition.objects.create(job_position="Backend Engineer", department_id=department)
        self.recruitment = Recruitment.objects.create(
            title="Backend Engineer", closed=False, is_active=True, company_id=company, job_position_id=self.job
        )
        self.recruitment.open_positions.add(self.job)

    def candidate(self, resume=True):
        extra = {"resume": SimpleUploadedFile("jane_cv.pdf", PDF, content_type="application/pdf")} if resume else {}
        return Candidate.objects.create(
            name="Jane Doe", email="jane@example.com", recruitment_id=self.recruitment, job_position_id=self.job, **extra
        )

    def test_the_resume_is_ready_to_attach(self):
        files = interview_resume.resume_for_invite(self.candidate())
        self.assertEqual(len(files), 1)
        # storage may add a suffix to the name; it stays a PDF named after the upload
        self.assertTrue(files[0]["name"].endswith(".pdf") and "jane_cv" in files[0]["name"])
        self.assertEqual(files[0]["content"], PDF)
        self.assertEqual(files[0]["content_type"], "application/pdf")

    def test_no_resume_means_nothing_to_attach(self):
        self.assertEqual(interview_resume.resume_for_invite(self.candidate(resume=False)), [])

    def test_a_resume_missing_from_storage_means_nothing_to_attach(self):
        candidate = self.candidate()
        candidate.resume.storage.delete(candidate.resume.name)
        self.assertEqual(interview_resume.resume_for_invite(candidate), [])

    def test_a_resume_over_the_cap_is_not_attached(self):
        candidate = self.candidate()
        with mock.patch.object(interview_resume, "MAX_INVITE_ATTACHMENT_BYTES", 1):
            self.assertEqual(interview_resume.resume_for_invite(candidate), [])


class AddAttachmentTests(IsolatedTestCase):
    API = SimpleNamespace(outlook_api_endpoint="https://graph.example/v1.0")

    @staticmethod
    def reply(payload=None, ok=True):
        response = mock.Mock(ok=ok)
        response.json.return_value = payload or {}
        response.raise_for_status.side_effect = None if ok else RuntimeError("refused")
        return response

    def add(self, content, oauth, put=None):
        with mock.patch("outlook_auth.views.get_valid_oauth_session", return_value=oauth), mock.patch(
            "requests.put", return_value=put or self.reply()
        ) as sent:
            teams.add_teams_event_attachment(self.API, "evt1", "cv.pdf", content, "application/pdf")
        return sent

    def test_the_event_body_never_carries_a_file(self):
        data = {"title": "t", "description": "d", "start_time": datetime.datetime(2030, 1, 1, 10), "duration": 30,
                "attendees": ["a@example.com"], "is_online": True, "attachments": [FILE]}
        self.assertNotIn("attachments", teams._teams_event_body(data))

    def test_a_small_file_is_one_request_on_the_existing_event(self):
        oauth = mock.Mock()
        oauth.post.return_value = self.reply()
        sent = self.add(PDF, oauth)
        oauth.post.assert_called_once()
        self.assertEqual(oauth.post.call_args.args[0], "https://graph.example/v1.0/me/events/evt1/attachments")
        body = oauth.post.call_args.kwargs["json"]
        self.assertEqual(body["@odata.type"], "#microsoft.graph.fileAttachment")
        self.assertEqual(body["name"], "cv.pdf")
        self.assertEqual(base64.b64decode(body["contentBytes"]), PDF)
        sent.assert_not_called()

    def test_a_file_over_3_mb_goes_through_an_upload_session_in_chunks(self):
        big = b"x" * (7 * 1024 * 1024)
        oauth = mock.Mock()
        oauth.post.return_value = self.reply({"uploadUrl": "https://upload.example/session"})
        sent = self.add(big, oauth)
        self.assertTrue(oauth.post.call_args.args[0].endswith("/attachments/createUploadSession"))
        item = oauth.post.call_args.kwargs["json"]["AttachmentItem"]
        self.assertEqual((item["name"], item["size"], item["attachmentType"]), ("cv.pdf", len(big), "file"))
        ranges = [c.kwargs["headers"]["Content-Range"] for c in sent.call_args_list]
        self.assertGreater(len(ranges), 1)
        self.assertEqual(ranges[0], f"bytes 0-{teams.UPLOAD_CHUNK_BYTES - 1}/{len(big)}")
        self.assertEqual(ranges[-1].split("/")[0].split("-")[1], str(len(big) - 1))
        for call in sent.call_args_list:
            self.assertEqual(call.args[0], "https://upload.example/session")
            self.assertNotIn("Authorization", call.kwargs["headers"])  # the upload address is already authorised
            self.assertLess(len(call.kwargs["data"]), 4 * 1024 * 1024)

    def test_a_refused_file_raises_so_the_caller_can_carry_on(self):
        oauth = mock.Mock()
        oauth.post.return_value = self.reply(ok=False)
        with self.assertRaises(RuntimeError):
            self.add(PDF, oauth)


class UpdateKeepsTheTeamsLinkTests(IsolatedTestCase):
    """Checked live: re-sending the online-meeting properties on an event that already has its Teams meeting
    removes the meeting, so an update sends them only when the event must change between online and offline."""

    API = SimpleNamespace(outlook_api_endpoint="https://graph.example/v1.0")
    DATA = {"title": "t", "description": "d", "start_time": datetime.datetime(2030, 1, 1, 10), "duration": 30,
            "attendees": ["a@example.com"], "is_online": True}

    def patch_body(self, is_online_now, wanted, get_ok=True):
        oauth = mock.Mock()
        get = mock.Mock(ok=get_ok)
        get.json.return_value = {"isOnlineMeeting": is_online_now}
        oauth.get.return_value = get
        oauth.patch.return_value = mock.Mock(**{"json.return_value": {"id": "evt"}})
        with mock.patch("outlook_auth.views.get_valid_oauth_session", return_value=oauth):
            teams.update_teams_calendar_event(self.API, {**self.DATA, "is_online": wanted}, "evt")
        return oauth.patch.call_args.kwargs["json"]

    def test_an_online_event_that_stays_online_is_sent_without_the_online_properties(self):
        body = self.patch_body(is_online_now=True, wanted=True)
        self.assertNotIn("isOnlineMeeting", body)
        self.assertNotIn("onlineMeetingProvider", body)
        self.assertEqual(body["subject"], "t")

    def test_an_offline_event_that_stays_offline_is_left_alone(self):
        self.assertNotIn("isOnlineMeeting", self.patch_body(is_online_now=False, wanted=False))

    def test_an_offline_event_that_becomes_online_gets_its_teams_meeting(self):
        body = self.patch_body(is_online_now=False, wanted=True)
        self.assertIs(body["isOnlineMeeting"], True)
        self.assertEqual(body["onlineMeetingProvider"], "teamsForBusiness")

    def test_an_online_event_that_becomes_offline_loses_it_on_purpose(self):
        self.assertIs(self.patch_body(is_online_now=True, wanted=False)["isOnlineMeeting"], False)

    def test_when_the_current_state_cannot_be_read_the_meeting_is_left_as_it_is(self):
        self.assertNotIn("isOnlineMeeting", self.patch_body(is_online_now=True, wanted=True, get_ok=False))

    def test_inviting_sends_only_the_attendees(self):
        oauth = mock.Mock()
        oauth.patch.return_value = mock.Mock(**{"json.return_value": {"id": "evt"}})
        with mock.patch("outlook_auth.views.get_valid_oauth_session", return_value=oauth):
            teams.invite_teams_attendees(self.API, "evt", ["a@example.com", "b@example.com"])
        self.assertEqual(
            oauth.patch.call_args.kwargs["json"],
            {"attendees": [
                {"emailAddress": {"address": "a@example.com"}, "type": "required"},
                {"emailAddress": {"address": "b@example.com"}, "type": "required"},
            ]},
        )


class MeetingCreationTests(IsolatedTestCase):
    """New event with a file: create without attendees, add the file, then add the attendees."""

    def setUp(self):
        _user, self.organiser = make_employee("org_one")
        self.api = SimpleNamespace(outlook_api_endpoint="https://graph.example/v1.0", token="t")
        self.addCleanup(lambda: setattr(_thread_locals, "event_attachments", None))
        self.event = {"id": "evt1", "onlineMeeting": {"joinUrl": "https://teams.example/join"}}

    def meeting(self, attendees=("a@example.com",)):
        return OutlookMeeting.objects.create(
            employee_id=self.organiser, title="Interview", start_time=timezone.now(), attendees=list(attendees)
        )

    def run_signal(self, files, attendees=("a@example.com",), add_error=None, save_again=False):
        _thread_locals.event_attachments = files
        order = []
        calls = {}

        def create(api, data):
            order.append("create")
            calls["create"] = data
            return self.event

        def add(api, event_id, name, content, content_type):
            order.append("add")
            calls["add"] = (event_id, name, content, content_type)
            if add_error:
                raise add_error

        def invite(api, event_id, attendees):
            order.append("invite")
            calls["invite"] = (event_id, attendees)
            return self.event

        def update(api, data, event_id=None):
            order.append("update")
            calls["update"] = (data, event_id)
            return self.event

        with mock.patch("outlook_auth.signals.get_azure_api", return_value=self.api), mock.patch(
            "outlook_auth.signals.create_teams_calendar_event", side_effect=create
        ), mock.patch("outlook_auth.signals.add_teams_event_attachment", side_effect=add), mock.patch(
            "outlook_auth.signals.invite_teams_attendees", side_effect=invite
        ), mock.patch("outlook_auth.signals.update_teams_calendar_event", side_effect=update):
            meeting = self.meeting(attendees)
            if save_again:
                order.clear()
                meeting.title = "Interview (moved)"
                meeting.save()
        meeting.refresh_from_db()
        return meeting, order, calls

    def test_a_new_meeting_with_a_resume_creates_attaches_then_invites(self):
        meeting, order, calls = self.run_signal([FILE])
        self.assertEqual(order, ["create", "add", "invite"])
        self.assertEqual(calls["create"]["attendees"], [])  # nobody is invited before the file is on the event
        self.assertEqual(calls["add"][:2], ("evt1", "cv.pdf"))
        self.assertEqual(calls["add"][2], PDF)
        self.assertEqual(calls["invite"], ("evt1", ["a@example.com"]))  # the invitation goes out now
        self.assertEqual((meeting.event_id, meeting.join_url), ("evt1", "https://teams.example/join"))

    def test_a_refused_file_still_invites_the_attendees(self):
        _meeting, order, calls = self.run_signal([FILE], add_error=RuntimeError("refused"))
        self.assertEqual(order, ["create", "add", "invite"])
        self.assertEqual(calls["invite"], ("evt1", ["a@example.com"]))

    def test_a_new_meeting_without_a_resume_is_created_with_its_attendees_as_before(self):
        _meeting, order, calls = self.run_signal(None)
        self.assertEqual(order, ["create"])
        self.assertEqual(calls["create"]["attendees"], ["a@example.com"])

    def test_a_meeting_without_attendees_is_created_plainly(self):
        _meeting, order, _calls = self.run_signal([FILE], attendees=())
        self.assertEqual(order, ["create"])

    def test_an_update_of_the_meeting_does_not_resend_the_file(self):
        _meeting, order, _calls = self.run_signal([FILE], save_again=True)
        self.assertEqual(order, ["update"])

    def test_a_failure_after_the_event_exists_is_remembered_so_a_retry_updates_it(self):
        _thread_locals.event_attachments = [FILE]
        with mock.patch("outlook_auth.signals.get_azure_api", return_value=self.api), mock.patch(
            "outlook_auth.signals.create_teams_calendar_event", return_value=self.event
        ), mock.patch("outlook_auth.signals.add_teams_event_attachment"), mock.patch(
            "outlook_auth.signals.invite_teams_attendees", side_effect=RuntimeError("graph down")
        ):
            with self.assertRaises(RuntimeError):
                self.meeting()
        self.assertEqual(OutlookMeeting.objects.get().event_id, "evt1")


class InterviewInviteCarriesTheResumeTests(IsolatedTestCase):
    """Scheduling a Teams interview puts the candidate's resume on the invitation, only for a new meeting."""

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        company = Company.objects.create(company="Co3", address="x", country="x", state="x", city="x", zip="00000")
        department = Department.objects.create(department="Eng3")
        job = JobPosition.objects.create(job_position="Engineer", department_id=department)
        recruitment = Recruitment.objects.create(
            title="Engineer", closed=False, is_active=True, company_id=company, job_position_id=job
        )
        recruitment.open_positions.add(job)
        self.candidate = Candidate.objects.create(
            name="Sam", email="sam@example.com", recruitment_id=recruitment, job_position_id=job,
            resume=SimpleUploadedFile("sam_cv.pdf", PDF, content_type="application/pdf"),
        )
        self.user, self.hr = make_employee("sched_hr3")
        _u, self.panel = make_employee("sched_panel3")
        RecruitmentGeneralSetting.objects.create(company_id=None, default_meeting_provider="teams")
        self.interview = InterviewSchedule.objects.create(
            candidate_id=self.candidate, interview_date=FUTURE, interview_time=datetime.time(10, 0),
            interview_mode="online",
        )
        self.interview.employee_id.add(self.panel)
        self.addCleanup(lambda: setattr(_thread_locals, "event_attachments", None))

    def generate(self):
        from recruitment.views.views import generate_interview_meeting

        request = SimpleNamespace(session={}, user=SimpleNamespace(employee_get=self.hr))
        api = SimpleNamespace(outlook_api_endpoint="https://graph.example/v1.0", token="t")
        event = {"id": "evt1", "onlineMeeting": {"joinUrl": "https://teams.example/join"}}
        with mock.patch("outlook_auth.methods.get_azure_api", return_value=api), mock.patch(
            "outlook_auth.signals.get_azure_api", return_value=api
        ), mock.patch("outlook_auth.signals.create_teams_calendar_event", return_value=event) as create, mock.patch(
            "outlook_auth.signals.add_teams_event_attachment"
        ) as add, mock.patch("outlook_auth.signals.invite_teams_attendees", return_value=event) as invite, mock.patch(
            "outlook_auth.signals.update_teams_calendar_event", return_value=event
        ) as update:
            result = generate_interview_meeting(self.interview, request)
        return result, create, add, invite, update

    def test_a_new_interview_invite_carries_the_resume(self):
        result, create, add, invite, _update = self.generate()
        self.assertTrue(result.get("success"), result)
        self.assertEqual(create.call_args.args[1]["attendees"], [])
        add.assert_called_once()
        _api, event_id, name, content, _type = add.call_args.args
        self.assertEqual(event_id, "evt1")
        self.assertTrue(name.endswith(".pdf") and "sam_cv" in name)
        self.assertEqual(content, PDF)
        self.assertEqual(invite.call_args.args[2], [self.panel.get_mail(), "sam@example.com"])

    def test_the_files_do_not_leak_into_the_next_meeting(self):
        self.generate()
        self.assertIsNone(getattr(_thread_locals, "event_attachments", None))

    def test_a_resend_of_the_meeting_does_not_attach_the_resume_again(self):
        self.generate()
        result, create, add, invite, update = self.generate()
        self.assertTrue(result.get("success"), result)
        create.assert_not_called()
        add.assert_not_called()
        invite.assert_not_called()
        update.assert_called_once()

    def test_a_google_meet_event_never_gets_the_file(self):
        # only Teams can carry the resume for now: nothing is set aside for, or sent to, a Meet event
        RecruitmentGeneralSetting.objects.all().update(default_meeting_provider="google_meet")
        from recruitment.views.views import generate_interview_meeting

        request = SimpleNamespace(session={}, user=SimpleNamespace(employee_get=self.hr))
        with mock.patch("outlook_auth.signals.create_teams_calendar_event") as teams_create:
            generate_interview_meeting(self.interview, request)
        teams_create.assert_not_called()
        self.assertIsNone(getattr(_thread_locals, "event_attachments", None))
