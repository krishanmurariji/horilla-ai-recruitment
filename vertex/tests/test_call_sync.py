"""
vertex/tests/test_call_sync.py

What a Teams call leaves behind (vertex/call_sync.py). Microsoft is played by ``FakeTeams`` and the AI by a patched
``chat``; nothing here talks to a real service.
"""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import unquote

from django.contrib.auth.models import Permission
from django.core import mail
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from base.models import Company
from outlook_auth.models import AzureApi, OutlookMeeting
from recruitment.ai_client import AIProviderError
from vertex import call_sync
from vertex.models import (
    CallSync, CallSyncSetting, DocumentCategory, MeetingMinute, MinuteStatus, ProjectCall, ProjectDocument, ProjectRole,
    Visibility,
)
from vertex.tests.test_calls import CallTestBase
from vertex.tests.test_projects import HX, grant, join, make_employee

GRAPH = "https://graph.microsoft.com/v1.0"
JOIN = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=%7b%7d"
RECORDING = "https://firm.sharepoint.com/personal/x/Recordings/Kickoff.mp4"
SHARED = "https://firm.sharepoint.com/sites/x/Scope.pdf"
VTT = """WEBVTT

0:0:0.0 --> 0:0:2.0
<v Pm One>We will ship on Friday.</v>

0:0:2.0 --> 0:0:4.0
<v Pm One>Agreed?</v>

0:0:4.0 --> 0:0:6.0
<v Dev &amp; Co>Yes, I will test it.</v>
"""
AI = {
    "summary": "The team planned the release.", "discussion": ["The release was discussed"],
    "decisions": ["Ship on Friday"], "actions": [{"task": "Test the release", "owner": "Dev", "due": "Friday"}],
}


class Answer:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code, self.payload, self.content, self.reason = status, payload, content, "reason"

    def json(self):
        if self.payload is None:
            raise ValueError
        return self.payload

    def iter_content(self, _size):
        yield self.content

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def refusal(status, code):
    return Answer(status, {"error": {"code": "Forbidden", "message": "no", "innerError": {"code": code}}})


class FakeTeams:
    """Stands in for the signed-in session of the mailbox."""

    def __init__(self):
        self.asked = []
        self.meetings = [{"id": "MEET/1", "chatInfo": {"threadId": "19:meeting_abc@thread.v2"}}]
        self.transcripts, self.messages = [], []
        self.files = {}
        self.refuse = {}

    def request(self, method, url, timeout=None, headers=None, json=None, stream=False):
        assert url.startswith(GRAPH) and timeout, url
        path = url[len(GRAPH):]
        self.asked.append((method, path, json))
        for part, answer in self.refuse.items():
            if part in path and not (part == "/content" and "transcript+text" in (headers or {}).get("Accept", "")):
                return answer
        if method == "PATCH":
            return Answer(200, {})
        if path.startswith("/me/onlineMeetings?$filter="):
            assert unquote(path.split("=", 1)[1]) == f"JoinWebUrl eq '{JOIN}'", path
            return Answer(200, {"value": self.meetings})
        if path.endswith("/transcripts"):
            assert "/MEET%2F1/" in path, path
            return Answer(200, {"value": self.transcripts})
        if "/transcripts/" in path:
            return Answer(content=VTT.encode())
        if path.startswith("/me/chats/19%3Ameeting_abc%40thread.v2/messages"):
            return Answer(200, {"value": self.messages})
        if path.startswith("/shares/u!"):
            name, content = next(iter(self.files.items()))
            if path.endswith("/content"):
                return Answer(content=content)
            return Answer(200, {"name": name, "size": len(content), "file": {}})
        raise AssertionError(path)

    def recorded(self, address=RECORDING, status="success"):
        self.messages.insert(0, {"id": "m1", "eventDetail": {
            "@odata.type": "#microsoft.graph.callRecordingEventMessageDetail",
            "callRecordingUrl": address, "callRecordingStatus": status,
        }})

    def shared(self, name="Scope.pdf", content=b"%PDF-1.7 text", address=SHARED):
        self.files = {name: content}
        self.messages.insert(0, {"id": "m2", "eventDetail": None, "attachments": [
            {"contentType": "reference", "contentUrl": address, "name": name},
        ]})

    def spoken(self, key="T1", ended=None):
        ended = ended or timezone.now() - timedelta(minutes=30)
        self.transcripts.append({"id": key, "createdDateTime": ended.isoformat(), "endDateTime": ended.isoformat()})


class SyncBase(CallTestBase):
    def setUp(self):
        super().setUp()
        grant(self.pm, "view_meetingminute", "change_meetingminute")
        self.mailbox = AzureApi.objects.create(
            outlook_client_id="c", outlook_client_secret="s", outlook_tenant_id="t", outlook_email="hr@x.example",
            outlook_display_name="HR", outlook_redirect_uri="https://x.example/cb", is_primary=True,
            company=Company.objects.create(company="Sync Co", address="a", country="IN", state="S", city="C", zip="1"),
            token={"access_token": "a", "expires_at": 9999999999, "scope": " ".join(call_sync.SCOPES)},
        )
        CallSyncSetting.objects.update_or_create(pk=1, defaults={"enabled": True, "record": True})
        self.teams = FakeTeams()
        for patcher in (
            patch("outlook_auth.views.get_valid_oauth_session", return_value=self.teams),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, ended=timedelta(hours=1), **extra):
        """A Teams call that ended this long ago (a negative time: still to come)."""
        with patch("outlook_auth.signals.get_azure_api", return_value=None):
            event = OutlookMeeting.objects.create(
                employee_id=self.pm, title="Kickoff", start_time=timezone.now(), join_url=JOIN
            )
        return ProjectCall.objects.create(**{
            "project": self.project, "title": "Kickoff", "call_type": "customer", "duration_minutes": 30,
            "scheduled_at": timezone.now() - ended - timedelta(minutes=30), "attendees": "client@example.com",
            "meeting_provider": "teams", "meeting_url": JOIN, "meeting_object_id": event.pk, "scheduled_by": self.pm, **extra,
        })

    def again(self, call):
        CallSync.objects.filter(call=call).update(next_check_at=None)
        call_sync.run_due()
        return CallSync.objects.get(call=call)

    def write(self, answer=None, **kwargs):
        kwargs = kwargs or {"return_value": json.dumps(answer or AI)}
        with patch("recruitment.ai_client.chat", **kwargs) as chat:
            call_sync.write_due()
        return chat


class TranscriptTests(SimpleTestCase):
    def test_one_persons_sentences_stay_together(self):
        self.assertEqual(
            call_sync.read_vtt(VTT), "Pm One: We will ship on Friday. Agreed?\nDev & Co: Yes, I will test it."
        )

    def test_without_speakers_short_words_and_numbers_are_kept_and_cue_numbers_are_not(self):
        text = "WEBVTT\n\n1\n00:00.000 --> 00:01.000\n42\n\n2\n00:01.000 --> 00:02.000\nadd\n"
        self.assertEqual(call_sync.read_vtt(text), "42 add")

    def test_a_long_transcript_is_cut_between_lines_and_loses_nothing(self):
        text = "\n".join(f"A: line {n}" for n in range(50)) + "\nB: " + "word " * 100
        pieces = call_sync.split_text(text, 120)
        self.assertTrue(all(len(p) <= 120 for p in pieces))
        self.assertEqual(" ".join(pieces).split(), text.split())


class CollectTests(SyncBase):
    def test_everything_of_a_finished_call_is_saved_once(self):
        self.teams.recorded()
        self.teams.shared()
        self.teams.spoken()
        call = self.call()
        call_sync.run_due()
        recording = ProjectDocument.objects.get(is_video_link=True)
        self.assertEqual((recording.call, recording.video_url), (call, RECORDING))
        self.assertEqual(
            (recording.visibility, recording.category), (Visibility.INTERNAL, DocumentCategory.CUSTOMER_CALL_RECORDING)
        )
        shared = ProjectDocument.objects.get(is_video_link=False)
        self.assertEqual((shared.file_name, shared.visibility, shared.file.read()), ("Scope.pdf", Visibility.INTERNAL, b"%PDF-1.7 text"))
        minute = MeetingMinute.objects.get()
        self.assertEqual((minute.call, minute.created_by, minute.status), (call, self.pm, MinuteStatus.DRAFT))
        self.assertIn("client@example.com", minute.attendees)
        self.assertIn("Pm One: We will ship", minute.raw_notes)
        sync = self.again(call)
        self.assertEqual((ProjectDocument.objects.count(), MeetingMinute.objects.count()), (2, 1))
        self.assertEqual((sync.state, sync.error), (CallSync.DONE, ""))

    def test_what_a_person_removed_does_not_come_back(self):
        self.teams.recorded()
        self.teams.spoken()
        call = self.call()
        call_sync.run_due()
        ProjectDocument.objects.all().delete()
        MeetingMinute.objects.all().delete()
        self.teams.spoken("T2")
        self.again(call)
        self.assertFalse(ProjectDocument.objects.exists() or MeetingMinute.objects.exists())

    def test_before_the_call_recording_is_switched_on_and_nothing_is_collected(self):
        self.teams.recorded()
        call = self.call(ended=-timedelta(hours=2))
        call_sync.run_due()
        sync = CallSync.objects.get()
        self.assertTrue(sync.record_asked)
        self.assertEqual(sync.next_check_at, call.ends_at)
        patches = [body for method, _path, body in self.teams.asked if method == "PATCH"]
        self.assertEqual(patches, [{"allowRecording": True, "allowTranscription": True, "recordAutomatically": True}])
        self.assertFalse(ProjectDocument.objects.exists())

    def test_recording_is_left_alone_when_that_is_switched_off(self):
        CallSyncSetting.objects.update(record=False)
        self.call(ended=-timedelta(hours=2))
        call_sync.run_due()
        self.assertFalse([1 for method, *_rest in self.teams.asked if method == "PATCH"])

    def test_nothing_happens_while_it_is_switched_off(self):
        CallSyncSetting.objects.update(enabled=False)
        self.call()
        call_sync.run_due()
        self.assertFalse(self.teams.asked or CallSync.objects.exists())

    def test_google_and_old_calls_are_not_followed(self):
        self.call(meeting_provider="google_meet")
        self.call(ended=timedelta(days=3))
        call_sync.run_due()
        self.assertFalse(CallSync.objects.exists())

    def test_a_refused_transcript_does_not_stop_the_recording(self):
        self.teams.recorded()
        self.teams.refuse = {"/transcripts": refusal(403, "GraphAccessToTranscriptsDisabled")}
        call = self.call()
        call_sync.run_due()
        self.assertEqual(ProjectDocument.objects.count(), 1)
        sync = CallSync.objects.get(call=call)
        self.assertIn("switched off reading of transcripts", sync.error)
        self.assertEqual(sync.state, CallSync.WAITING)

    def test_a_refused_file_does_not_stop_the_others_and_is_tried_again(self):
        self.teams.shared()
        self.teams.recorded()
        self.teams.refuse = {"/shares/": Answer(503, {})}
        call = self.call()
        call_sync.run_due()
        self.assertEqual(ProjectDocument.objects.filter(is_video_link=True).count(), 1)
        self.teams.refuse = {}
        self.assertEqual(self.again(call).error, "")
        self.assertEqual(ProjectDocument.objects.filter(is_video_link=False).count(), 1)

    def test_a_transcript_without_names_is_asked_for_when_names_are_not_allowed(self):
        self.teams.spoken()
        self.teams.refuse = {"/content": refusal(403, "SpeakerAttributionNotAllowed")}
        self.call()
        call_sync.run_due()
        self.assertEqual(MeetingMinute.objects.count(), 1)

    def test_dangerous_and_false_files_are_left_out_and_named(self):
        for name, content in (("run.php.pdf", b"%PDF-1.7"), ("fake.pdf", b"MZ" + b"0" * 20), ("page.html", b"<html></html>")):
            with self.subTest(name):
                CallSync.objects.all().delete()
                ProjectCall.objects.all().delete()
                self.teams.messages = []
                self.teams.shared(name, content)
                call = self.call()
                call_sync.run_due()
                self.assertFalse(ProjectDocument.objects.exists())
                self.assertIn(name, CallSync.objects.get(call=call).skipped[0])

    def test_a_file_that_is_too_big_is_left_out(self):
        self.teams.shared()
        self.call()
        with self.settings(UPLOAD_MAX_BYTES=5):
            call_sync.run_due()
        self.assertIn("too big", CallSync.objects.get().skipped[0])

    def test_an_unfinished_recording_waits_and_a_restarted_call_settles_first(self):
        self.teams.recorded(status="initial")
        self.teams.spoken(ended=timezone.now() - timedelta(minutes=2))
        self.call(ended=timedelta(minutes=1))
        call_sync.run_due()
        self.assertFalse(ProjectDocument.objects.exists() or MeetingMinute.objects.exists())
        self.assertEqual(CallSync.objects.get().state, CallSync.WAITING)

    def test_the_chat_is_found_from_the_link_when_teams_does_not_name_it(self):
        self.teams.meetings = [{"id": "MEET/1"}]
        self.teams.recorded()
        self.call()
        call_sync.run_due()
        self.assertEqual(ProjectDocument.objects.count(), 1)

    def test_it_gives_up_after_a_day(self):
        call = self.call(ended=timedelta(hours=23))
        call_sync.run_due()
        self.assertEqual(CallSync.objects.get().state, CallSync.WAITING)
        ProjectCall.objects.filter(pk=call.pk).update(scheduled_at=timezone.now() - timedelta(hours=26))
        self.assertEqual(self.again(call).state, CallSync.DONE)

    def test_a_mailbox_without_the_permissions_says_so_and_asks_nothing(self):
        self.mailbox.token = {**self.mailbox.token, "scope": "Mail.Send Calendars.ReadWrite"}
        self.mailbox.save()
        self.call()
        call_sync.run_due()
        self.assertIn("no permission to read Teams calls", CallSync.objects.get().error)
        self.assertEqual(self.teams.asked, [])

    def test_the_token_never_goes_to_another_address(self):
        teams = call_sync.Teams(self.mailbox.pk)
        with self.assertRaises(call_sync.Refused):
            teams.ask("GET", "https://evil.example/v1.0/me")
        self.assertEqual(self.teams.asked, [])


class WritingTests(SyncBase):
    def ready(self):
        self.teams.spoken()
        call = self.call()
        call_sync.run_due()
        return call, MeetingMinute.objects.get()

    def test_the_ai_writes_a_preview_and_nothing_is_sent(self):
        _call, minute = self.ready()
        prompt = self.write().call_args.args[0]
        self.assertIn("Pm One: We will ship", prompt)
        minute.refresh_from_db()
        self.assertEqual(minute.status, MinuteStatus.PREVIEW)
        for words in ("## Summary\nThe team planned the release.", "- Ship on Friday", "- Dev: Test the release (Friday)"):
            self.assertIn(words, minute.minutes_text)
        self.assertFalse([m for m in mail.outbox if "client@example.com" in m.to])
        self.assertTrue(Notification.objects.filter(recipient=self.pm.employee_user_id, verb__contains="ready for your review").exists())
        self.assertFalse(self.write().called)  # once

    def test_a_long_transcript_is_read_in_parts_and_put_together(self):
        _call, minute = self.ready()
        MeetingMinute.objects.update(raw_notes="\n".join(f"A: point {n}" for n in range(1500)))
        self.assertGreater(self.write().call_count, 2)
        minute.refresh_from_db()
        self.assertEqual(minute.minutes_text.count("Ship on Friday"), 1)

    def test_a_failing_ai_is_tried_again_and_then_said(self):
        _call, minute = self.ready()
        for _attempt in range(call_sync.WRITE_ATTEMPTS):
            CallSync.objects.update(minutes_next_at=timezone.now())
            self.write(side_effect=AIProviderError("down"))
        self.assertEqual(CallSync.objects.get().minutes_state, CallSync.NOT_WRITTEN)
        minute.refresh_from_db()
        self.assertEqual((minute.status, minute.minutes_text), (MinuteStatus.DRAFT, ""))
        self.assertIn("Pm One", minute.raw_notes)
        self.assertContains(self.login(self.pm).get(minute.get_absolute_url()), "The AI could not write these minutes")

    def test_nonsense_from_the_ai_is_a_failure_not_empty_minutes(self):
        _call, minute = self.ready()
        for answer in ("not json", "[]", "{}"):
            CallSync.objects.update(minutes_next_at=timezone.now(), minutes_attempts=0)
            self.write(return_value=answer)
            minute.refresh_from_db()
            self.assertEqual(minute.minutes_text, "")

    def test_words_typed_meanwhile_are_kept(self):
        _call, minute = self.ready()

        def slow(*_args, **_kwargs):
            MeetingMinute.objects.update(minutes_text="Mine", status=MinuteStatus.PREVIEW)
            return json.dumps(AI)

        self.write(side_effect=slow)
        minute.refresh_from_db()
        self.assertEqual(minute.minutes_text, "Mine")

    def test_generate_again_uses_the_ai_and_approved_minutes_must_be_approved_again(self):
        _call, minute = self.ready()
        self.write()
        MeetingMinute.objects.update(status=MinuteStatus.APPROVED, approved_by=self.pm, minutes_text="Old")
        self.login(self.pm).post(reverse("vertex-minute-generate", args=[minute.pk]))
        self.write()
        minute.refresh_from_db()
        self.assertEqual((minute.status, minute.approved_by), (MinuteStatus.PREVIEW, None))
        self.assertIn("Ship on Friday", minute.minutes_text)

    def test_approve_and_send_go_on_as_before(self):
        _call, minute = self.ready()
        self.write()
        client = self.login(self.pm)
        client.post(reverse("vertex-minute-approve", args=[minute.pk]))
        client.post(reverse("vertex-minute-send", args=[minute.pk]))
        minute.refresh_from_db()
        self.assertEqual(minute.status, MinuteStatus.SENT)

    def test_a_call_that_went_on_adds_to_the_notes(self):
        call, minute = self.ready()
        self.write()
        self.teams.spoken("T2")
        self.again(call)
        minute.refresh_from_db()
        self.assertEqual(minute.raw_notes.count("We will ship"), 2)
        self.assertIn("Ship on Friday", minute.minutes_text)


class PageTests(SyncBase):
    def tab(self, person, tab="calls"):
        return self.login(person).get(self.project.get_absolute_url(), {"tab": tab})

    def test_the_calls_and_documents_tabs_say_what_was_collected(self):
        self.teams.recorded()
        self.teams.spoken()
        self.call()
        call_sync.run_due()
        self.write()
        minute = MeetingMinute.objects.get()
        page = self.tab(self.pm)
        self.assertContains(page, "1 item saved in")
        self.assertContains(page, "AI summary saved in")
        self.assertContains(page, minute.get_absolute_url())
        self.assertNotContains(self.tab(self.dev), minute.get_absolute_url())  # not the developer's minutes
        self.assertContains(self.tab(self.pm, "documents"), "Added automatically from the call: Kickoff")

    def test_internal_items_are_not_counted_for_a_business_person(self):
        biz = make_employee("Biz", "biz@calls.example", "9600000003")
        join(self.project, biz, ProjectRole.BUSINESS_PERSON)
        grant(biz, "view_project")
        self.teams.recorded()
        self.call()
        call_sync.run_due()
        self.assertContains(self.tab(self.pm), "1 item saved in")
        self.assertNotContains(self.tab(biz), "saved in")

    def test_a_problem_is_shown_to_the_manager_only(self):
        self.teams.refuse = {"/me/": Answer(500, {})}
        self.call()
        call_sync.run_due()
        self.assertContains(self.tab(self.pm), "Could not collect everything from Teams")
        self.assertNotContains(self.tab(self.dev), "Could not collect everything from Teams")

    def test_scheduling_a_teams_call_follows_it_and_the_invitation_says_it_is_recorded(self):
        result = {"success": True, "created": True, "provider": "teams", "object_id": 7, "url": JOIN, "mailbox": self.mailbox}
        with patch("vertex.meetings._provider", return_value="teams"), patch(
            "vertex.meetings._via_teams", return_value=result
        ) as made:
            self.login(self.pm).post(self.add, self.data(), **HX)
            self.assertIn("recorded and transcribed", made.call_args.args[2]["description"])
            self.assertEqual(CallSync.objects.get().mailbox_id, self.mailbox.pk)
            CallSyncSetting.objects.update(enabled=False)
            self.login(self.pm).post(self.add, self.data(), **HX)
            self.assertNotIn("recorded", made.call_args.args[2]["description"])
        self.assertEqual(CallSync.objects.count(), 1)


class SettingsTests(SyncBase):
    URL = "vertex-call-sync"

    def test_seeing_and_changing_are_two_permissions(self):
        self.assertNotEqual(self.login(self.dev).get(reverse(self.URL)).status_code, 200)
        grant(self.dev, "view_callsyncsetting")
        client = self.login(self.dev)
        page = client.get(reverse(self.URL))
        self.assertContains(page, "Ready")
        self.assertNotContains(page, 'name="enabled"')
        client.post(reverse(self.URL), {})
        self.assertTrue(CallSyncSetting.current().enabled)
        grant(self.dev, "view_callsyncsetting", "change_callsyncsetting")
        self.login(self.dev).post(reverse(self.URL), {"record": "on"})
        setting = CallSyncSetting.current()
        self.assertEqual((setting.enabled, setting.record), (False, True))

    def test_the_extra_permissions_are_asked_for_only_from_this_page_or_when_already_given(self):
        user = self.dev.employee_user_id
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label="outlook_auth", codename="add_azureapi"))
        client = self.login(self.dev)
        url = f"{reverse('outlook_login')}?account={self.mailbox.pk}"
        self.assertIn("OnlineMeetingTranscript.Read.All", client.get(url)["Location"])  # it has them: they are kept
        self.mailbox.token = {**self.mailbox.token, "scope": "Mail.Send"}
        self.mailbox.save()
        self.assertNotIn("OnlineMeeting", client.get(url)["Location"])
        self.assertIn("OnlineMeetingTranscript.Read.All", client.get(url + "&calls=1")["Location"])
