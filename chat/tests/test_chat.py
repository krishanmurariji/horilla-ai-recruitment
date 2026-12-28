"""
chat/tests/test_chat.py

The chat opened from the top bar: who may start chats and groups (each its own permission), that people
are found only in the starter's own company, that candidates only reply in chats opened with them and are
held to their daily limit, message length and file rules, delete-for-everyone, unread counts and the dot,
frozen chats (rejected candidate, inactive employee), files served to members only, Settings > Chat, and
the websocket's login check.
"""

import shutil
import tempfile

from django.contrib.auth.models import AnonymousUser, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from chat import access, services
from chat.models import ChatSetting, Conversation, Message
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee
from recruitment.models import Candidate, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
MEDIA = tempfile.mkdtemp()


def make_company(name):
    return Company.objects.create(company=name, address="x", country="x", state="x", city="x", zip="00000")


def set_company(employee, company):
    info = employee.employee_work_info
    info.company_id = company
    info.save()


@override_settings(STORAGES=PLAIN_STATIC, MEDIA_ROOT=MEDIA)
class ChatBase(IsolatedTestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.co = make_company("Chat Co")
        self.other_co = make_company("Other Co")
        dept = Department.objects.create(department="Eng")
        job = JobPosition.objects.create(job_position="Dev", department_id=dept)
        far_job = JobPosition.objects.create(job_position="Far Dev", department_id=dept)
        self.rec = Recruitment.objects.create(title="Dev hiring", company_id=self.co, job_position_id=job)
        other_rec = Recruitment.objects.create(title="Elsewhere", company_id=self.other_co, job_position_id=far_job)
        self.rec.open_positions.add(job)
        other_rec.open_positions.add(far_job)
        self.cand = Candidate.objects.create(name="Cara Cand", email="cara@example.com", recruitment_id=self.rec, job_position_id=job)
        self.far_cand = Candidate.objects.create(name="Far Cand", email="far@example.com", recruitment_id=other_rec, job_position_id=far_job)

        self.hr_user, self.hr = make_employee("chat_hr")
        self.amy_user, self.amy = make_employee("chat_amy")
        self.ben_user, self.ben = make_employee("chat_ben")
        self.far_user, self.far = make_employee("chat_far")
        for employee in (self.hr, self.amy, self.ben):
            set_company(employee, self.co)
        set_company(self.far, self.other_co)
        grant(self.hr_user, "chat", "change_startchat", "change_creategroupchat")

    # actors ---------------------------------------------------------------
    def emp(self, employee):
        from employee.models import Employee

        employee = Employee.objects.get(pk=employee.pk)
        return access.Actor(employee=employee, user=employee.employee_user_id.__class__.objects.get(pk=employee.employee_user_id_id))

    def candidate_actor(self, candidate=None):
        return access.Actor(candidate=Candidate.objects.get(pk=(candidate or self.cand).pk))

    # clients --------------------------------------------------------------
    def client_for(self, user):
        client = Client()
        client.force_login(user)
        return client

    def candidate_client(self, candidate=None):
        client = Client()
        session = client.session
        session["candidate_id"] = (candidate or self.cand).pk
        session.save()
        return client


class PermissionTests(ChatBase):
    def test_each_action_has_its_own_permission_in_the_grid(self):
        codenames = set(Permission.objects.filter(content_type__app_label="chat").values_list("codename", flat=True))
        for expected in ("change_startchat", "change_creategroupchat", "change_moderatechat",
                         "view_chatsetting", "change_chatsetting"):
            self.assertIn(expected, codenames)

    def test_chat_has_its_own_section_not_recruitment(self):
        from django.conf import settings

        self.assertIn("chat", settings.APPS)
        self.assertIn("conversation", settings.NO_PERMISSION_MODALS)
        self.assertNotIn("startchat", settings.NO_PERMISSION_MODALS)

    def test_without_start_permission_nobody_can_be_found_or_started(self):
        client = self.client_for(self.amy_user)
        self.assertEqual(client.get(reverse("chat-people") + "?mode=start").status_code, 403)
        response = client.post(reverse("chat-start"), {"employees": self.ben.pk})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Conversation.objects.exists())

    def test_without_group_permission_no_group(self):
        with self.assertRaises(services.ChatError):
            services.create_group(self.emp(self.amy), "Team", [self.ben])


class StartChatTests(ChatBase):
    def test_start_direct_once_per_pair(self):
        first = services.start_direct(self.emp(self.hr), employee=self.amy)
        again = services.start_direct(self.emp(self.hr), employee=self.amy)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(first.participants.count(), 2)

    def test_search_finds_same_company_employees_and_candidates_only(self):
        employees, candidates = access.reachable_people(self.emp(self.hr))
        self.assertIn(self.amy, employees)
        self.assertNotIn(self.far, employees)
        self.assertNotIn(self.hr, employees)
        self.assertIn(self.cand, candidates)
        self.assertNotIn(self.far_cand, candidates)

    def test_other_company_cannot_be_started(self):
        with self.assertRaises(services.ChatError):
            services.start_direct(self.emp(self.hr), employee=self.far)
        with self.assertRaises(services.ChatError):
            services.start_direct(self.emp(self.hr), candidate=self.far_cand)

    def test_rejected_candidate_not_found(self):
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        _employees, candidates = access.reachable_people(self.emp(self.hr))
        self.assertNotIn(self.cand.pk, [c.pk for c in candidates])

    def test_start_through_the_endpoint(self):
        client = self.client_for(self.hr_user)
        response = client.get(reverse("chat-people") + "?mode=start&q=amy")
        self.assertContains(response, "chat_amy")
        response = client.post(reverse("chat-start"), {"employees": self.amy.pk})
        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get(pk=response.json()["conversation"])
        self.assertEqual(conversation.kind, Conversation.DIRECT)


class CandidateTests(ChatBase):
    def test_candidate_sees_nothing_until_someone_starts_a_chat(self):
        client = self.candidate_client()
        response = client.get(reverse("chat-list"))
        self.assertContains(response, "No conversations yet")
        self.assertNotContains(response, 'data-ch-view="new-chat"')
        self.assertEqual(client.get(reverse("chat-people") + "?mode=start").status_code, 403)
        self.assertEqual(client.post(reverse("chat-start"), {"employees": self.hr.pk}).status_code, 403)

    def test_candidate_replies_once_hr_starts(self):
        conversation = services.start_direct(self.emp(self.hr), candidate=self.cand)
        services.send_message(self.emp(self.hr), conversation, "Hello Cara")
        client = self.candidate_client()
        self.assertContains(client.get(reverse("chat-list")), "chat_hr")
        response = client.post(reverse("chat-send", args=[conversation.pk]), {"body": "Hi!"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Message.objects.filter(sender__candidate=self.cand).count(), 1)

    def test_daily_limit(self):
        setting = ChatSetting.current()
        setting.candidate_daily_limit = 3
        setting.save()
        conversation = services.start_direct(self.emp(self.hr), candidate=self.cand)
        actor = self.candidate_actor()
        for n in range(3):
            services.send_message(actor, conversation, f"msg {n}")
        with self.assertRaisesMessage(services.ChatError, "today's limit of 3"):
            services.send_message(actor, conversation, "one too many")
        # employees are never limited
        for n in range(5):
            services.send_message(self.emp(self.hr), conversation, f"reply {n}")

    def test_limit_can_skip_onboarding_chats(self):
        setting = ChatSetting.current()
        setting.candidate_daily_limit = 1
        setting.candidate_limit_in_onboarding_chats = False
        setting.save()
        onboarding = services.start_direct(self.emp(self.hr), candidate=self.cand)
        Conversation.objects.filter(pk=onboarding.pk).update(purpose=Conversation.PURPOSE_REPORTING_MANAGER)
        onboarding.refresh_from_db()
        actor = self.candidate_actor()
        for n in range(3):
            services.send_message(actor, onboarding, f"to my RM {n}")
        self.assertIsNone(services.candidate_messages_left(actor, onboarding))

    def test_rejected_candidate_is_frozen(self):
        conversation = services.start_direct(self.emp(self.hr), candidate=self.cand)
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        self.assertEqual(self.candidate_client().get(reverse("chat-list")).status_code, 403)
        with self.assertRaisesMessage(services.ChatError, "no longer available"):
            services.send_message(self.emp(self.hr), conversation, "still there?")


class MessageTests(ChatBase):
    def setUp(self):
        super().setUp()
        self.conversation = services.start_direct(self.emp(self.hr), employee=self.amy)

    def test_length_limit(self):
        setting = ChatSetting.current()
        setting.max_message_length = 100
        setting.save()
        services.send_message(self.emp(self.amy), self.conversation, "x" * 100)
        with self.assertRaises(services.ChatError):
            services.send_message(self.emp(self.amy), self.conversation, "x" * 101)

    def test_empty_message_refused(self):
        with self.assertRaises(services.ChatError):
            services.send_message(self.emp(self.amy), self.conversation, "   ")

    def test_non_member_cannot_read_or_send(self):
        client = self.client_for(self.ben_user)
        self.assertEqual(client.get(reverse("chat-thread", args=[self.conversation.pk])).status_code, 404)
        self.assertEqual(client.post(reverse("chat-send", args=[self.conversation.pk]), {"body": "x"}).status_code, 404)

    def test_delete_own_only_and_placeholder(self):
        message = services.send_message(self.emp(self.amy), self.conversation, "oops")
        with self.assertRaises(services.ChatError):
            services.delete_message(self.emp(self.hr), message)
        services.delete_message(self.emp(self.amy), message)
        message.refresh_from_db()
        self.assertTrue(message.is_deleted)
        self.assertEqual(message.body, "")
        response = self.client_for(self.hr_user).get(reverse("chat-messages", args=[self.conversation.pk]))
        self.assertContains(response, "This message was deleted")
        self.assertNotContains(response, "oops")

    def test_delete_endpoint(self):
        message = services.send_message(self.emp(self.amy), self.conversation, "remove me")
        url = reverse("chat-delete", args=[message.pk])
        self.assertEqual(self.client_for(self.hr_user).post(url).status_code, 403)
        self.assertEqual(self.client_for(self.ben_user).post(url).status_code, 404)
        self.assertEqual(self.client_for(self.amy_user).post(url).status_code, 200)
        message.refresh_from_db()
        self.assertTrue(message.is_deleted)

    def test_moderator_deletes_anyones(self):
        message = services.send_message(self.emp(self.amy), self.conversation, "bad")
        grant(self.ben_user, "chat", "change_moderatechat")
        services.delete_message(self.emp(self.ben), message)
        message.refresh_from_db()
        self.assertTrue(message.is_deleted)

    def test_unread_counts_and_dot(self):
        self.assertFalse(services.has_unread(self.emp(self.amy)))
        services.send_message(self.emp(self.hr), self.conversation, "one")
        services.send_message(self.emp(self.hr), self.conversation, "two")
        self.assertTrue(services.has_unread(self.emp(self.amy)))
        self.assertFalse(services.has_unread(self.emp(self.hr)))
        rows = services.conversation_rows(self.emp(self.amy))
        self.assertEqual(rows[0]["unread"], 2)
        response = self.client_for(self.amy_user).get(reverse("chat-unread"))
        self.assertTrue(response.json()["unread"])
        self.client_for(self.amy_user).get(reverse("chat-thread", args=[self.conversation.pk]))
        self.assertFalse(services.has_unread(self.emp(self.amy)))

    def test_inactive_employee_chat_is_frozen(self):
        type(self.amy).objects.entire().filter(pk=self.amy.pk).update(is_active=False)
        with self.assertRaisesMessage(services.ChatError, "no longer available"):
            services.send_message(self.emp(self.hr), self.conversation, "hello?")

    def test_file_rules_and_members_only(self):
        with self.assertRaises(services.ChatError):
            services.send_message(
                self.emp(self.amy), self.conversation, "",
                SimpleUploadedFile("evil.html", b"<script>", content_type="text/html"),
            )
        message = services.send_message(
            self.emp(self.amy), self.conversation, "",
            SimpleUploadedFile("notes.pdf", b"%PDF-1.4 test", content_type="application/pdf"),
        )
        url = reverse("chat-attachment", args=[message.pk])
        self.assertEqual(self.client_for(self.hr_user).get(url).status_code, 200)
        self.assertEqual(self.client_for(self.ben_user).get(url).status_code, 404)

    def test_message_text_is_escaped(self):
        services.send_message(self.emp(self.amy), self.conversation, "<b>hi</b>")
        response = self.client_for(self.hr_user).get(reverse("chat-messages", args=[self.conversation.pk]))
        self.assertContains(response, "&lt;b&gt;hi&lt;/b&gt;")


class GroupTests(ChatBase):
    def test_create_add_remove_leave(self):
        hr = self.emp(self.hr)
        group = services.create_group(hr, "Launch team", [self.amy], [self.cand])
        self.assertEqual(group.participants.filter(left_at__isnull=True).count(), 3)
        self.assertTrue(group.participants.get(employee=self.hr).is_admin)
        services.add_members(hr, group, [self.ben])
        with self.assertRaises(services.ChatError):  # amy is not an admin
            services.add_members(self.emp(self.amy), group, [self.ben])
        with self.assertRaises(services.ChatError):  # other company
            services.add_members(hr, group, [self.far])
        services.remove_member(hr, group, group.participants.get(employee=self.ben))
        self.assertFalse(access.membership(self.emp(self.ben), group))
        # the last admin leaving hands admin to the longest-standing employee
        services.leave_group(hr, group)
        self.assertTrue(group.participants.get(employee=self.amy).is_admin)

    def test_member_added_later_sees_messages_from_joining(self):
        hr = self.emp(self.hr)
        group = services.create_group(hr, "Team", [self.amy])
        services.send_message(hr, group, "before ben")
        services.add_members(hr, group, [self.ben])
        member = access.membership(self.emp(self.ben), group)
        bodies = [m.body for m in services.visible_messages(group, member)]
        self.assertNotIn("before ben", bodies)

    def test_candidate_in_group_cannot_manage(self):
        group = services.create_group(self.emp(self.hr), "Team", [self.amy], [self.cand])
        self.assertFalse(access.can_manage_group(self.candidate_actor(), group))
        with self.assertRaises(services.ChatError):
            services.make_admin(self.emp(self.hr), group, group.participants.get(candidate=self.cand))


class SettingsTests(ChatBase):
    def test_settings_page_permissions(self):
        url = reverse("chat-settings")
        self.assertNotEqual(self.client_for(self.amy_user).get(url).status_code, 200)
        grant(self.amy_user, "chat", "view_chatsetting")
        response = self.client_for(self.amy_user).get(url)
        self.assertContains(response, "Chat settings")
        self.client_for(self.amy_user).post(url, {"candidate_daily_limit": 5, "max_message_length": 500, "max_attachment_mb": 5})
        self.assertEqual(ChatSetting.current().candidate_daily_limit, 20)
        grant(self.amy_user, "chat", "change_chatsetting")
        self.client_for(self.amy_user).post(url, {"candidate_daily_limit": 5, "max_message_length": 500, "max_attachment_mb": 5})
        self.assertEqual(ChatSetting.current().candidate_daily_limit, 5)

    def test_defaults(self):
        setting = ChatSetting.current()
        self.assertEqual(setting.candidate_daily_limit, 20)
        self.assertEqual(setting.max_message_length, 2000)


class HeaderTests(ChatBase):
    def test_chat_icon_in_top_bar(self):
        response = self.client_for(self.amy_user).get(reverse("home-page"), follow=True)
        self.assertContains(response, 'id="chatNavBtn"')


class WebsocketTests(ChatBase):
    """
    The consumer's login check (ChatInboxConsumer.connect turns the socket's scope into a request-like
    object and asks access.actor_from_request). Tested on that object directly: the consumer's own
    with_db_cleanup closes the database connection, which a TestCase transaction cannot survive.
    """

    def _actor(self, user=None, session=None):
        from chat.consumers import _ScopeRequest

        return access.actor_from_request(_ScopeRequest({"user": user or AnonymousUser(), "session": session or {}}))

    def test_anonymous_refused(self):
        self.assertIsNone(self._actor())

    def test_employee_and_open_candidate_accepted(self):
        self.assertEqual(self._actor(user=self.amy_user).key, f"e{self.amy.pk}")
        self.assertEqual(self._actor(session={"candidate_id": self.cand.pk}).key, f"c{self.cand.pk}")

    def test_rejected_candidate_refused(self):
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        self.assertIsNone(self._actor(session={"candidate_id": self.cand.pk}))

    def test_route_is_registered(self):
        from chat.routing import websocket_urlpatterns

        self.assertEqual(str(websocket_urlpatterns[0].pattern), "ws/chat-inbox/")


class CandidatesOnlyTests(ChatBase):
    """The people picker's "Candidates only" switch (New chat and New group)."""

    def test_candidates_only_hides_employees(self):
        client = self.client_for(self.hr_user)
        for mode in ("start", "group"):
            response = client.get(reverse("chat-people") + "?mode=%s&only=candidates" % mode)
            self.assertContains(response, "Cara Cand")
            self.assertNotContains(response, 'data-kind="employees"')
            # still the same company only
            self.assertNotContains(response, "Far Cand")

    def test_without_the_switch_both_show(self):
        response = self.client_for(self.hr_user).get(reverse("chat-people") + "?mode=group")
        self.assertContains(response, 'data-kind="employees"')
        self.assertContains(response, "Cara Cand")

    def test_no_match_says_no_candidate(self):
        response = self.client_for(self.hr_user).get(reverse("chat-people") + "?mode=start&only=candidates&q=zzzz")
        self.assertContains(response, "No candidate found.")

    def test_the_switch_does_not_skip_the_permission(self):
        response = self.client_for(self.amy_user).get(reverse("chat-people") + "?mode=start&only=candidates")
        self.assertEqual(response.status_code, 403)


class ListPreviewAndUnreadTests(ChatBase):
    """Findings from the end-to-end run: own group notes as unread, and the "deleted" preview."""

    def test_creating_a_group_is_not_unread_for_its_creator(self):
        group = services.create_group(self.emp(self.hr), "Hiring", employees=[self.amy])
        rows = {r["conversation"].pk: r for r in services.conversation_rows(self.emp(self.hr))}
        self.assertEqual(rows[group.pk]["unread"], 0)
        # the people added do see it as new
        rows = {r["conversation"].pk: r for r in services.conversation_rows(self.emp(self.amy))}
        self.assertEqual(rows[group.pk]["unread"], 1)

    def test_adding_or_renaming_is_not_unread_for_who_did_it(self):
        group = services.create_group(self.emp(self.hr), "Hiring", employees=[self.amy])
        services.add_members(self.emp(self.hr), group, employees=[self.ben])
        services.rename_group(self.emp(self.hr), group, "Hiring team")
        self.assertFalse(services.has_unread(self.emp(self.hr)))

    def test_own_note_does_not_hide_other_unread_messages(self):
        group = services.create_group(self.emp(self.hr), "Hiring", employees=[self.amy])
        services.send_message(self.emp(self.amy), group, "Are we hiring Riya?")
        services.rename_group(self.emp(self.hr), group, "Hiring team")
        rows = {r["conversation"].pk: r for r in services.conversation_rows(self.emp(self.hr))}
        # Amy's question is still unread (the rename note is HR's own and doesn't count)
        self.assertEqual(rows[group.pk]["unread"], 1)

    def test_preview_skips_a_deleted_last_message(self):
        conversation = services.start_direct(self.emp(self.hr), employee=self.amy)
        services.send_message(self.emp(self.hr), conversation, "first words")
        last = services.send_message(self.emp(self.hr), conversation, "oops")
        services.delete_message(self.emp(self.hr), last)
        row = next(r for r in services.conversation_rows(self.emp(self.hr)) if r["conversation"].pk == conversation.pk)
        self.assertEqual(str(row["preview"]), "You: first words")
