"""
chat/tests/test_onboarding_chats.py

The chats the system opens by itself (chat/onboarding.py): Reporting Manager and Buddy chats when onboarding
is finalized, read-only old chats on reassignment, the move of a candidate's chats to their employee, the
employee's own Reporting Manager chat, and the backfill migration.
"""

import importlib

from django.apps import apps as django_apps
from django.urls import reverse

from chat import access, onboarding, services
from chat.models import ChatSetting, Conversation, Message, Participant
from chat.tests.test_chat import ChatBase
from horilla.test_access_control import grant
from onboarding.models import OnboardingCandidateDetail
from recruitment.models import Candidate


class OnboardingBase(ChatBase):
    def setUp(self):
        super().setUp()
        self.detail = OnboardingCandidateDetail.objects.create(
            candidate_id=self.cand, reporting_manager_id=self.amy, buddy_id=self.ben,
            furthest_step_key="finalize",
        )

    def finalize(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        return self.client_for(self.hr_user).post(reverse("onboarding-stepper-finalize", args=[self.cand.pk]))

    def candidate(self):
        return Candidate.objects.get(pk=self.cand.pk)

    def chats(self, purpose=None, **extra):
        qs = Conversation.objects.filter(participants__candidate=self.cand, **extra)
        if purpose:
            qs = qs.filter(purpose=purpose)
        return qs.distinct()

    def reassign(self, **fields):
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).update(**fields)
        return onboarding.sync_onboarding_chats(self.candidate())


class FinalizeTests(OnboardingBase):
    def test_finalize_opens_rm_and_buddy_chats(self):
        self.finalize()
        rm = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        buddy = self.chats(Conversation.PURPOSE_BUDDY).get()
        self.assertTrue(rm.participants.filter(employee=self.amy).exists())
        self.assertTrue(buddy.participants.filter(employee=self.ben).exists())
        welcome = rm.messages.get(is_system=True).body
        self.assertIn("chat_amy Test is Cara Cand's Reporting Manager", welcome)
        # both sides see it as unread
        self.assertTrue(services.has_unread(self.emp(self.amy)))
        self.assertTrue(services.has_unread(self.candidate_actor()))

    def test_candidate_replies_without_any_permission(self):
        self.finalize()
        rm = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        client = self.candidate_client()
        listing = client.get(reverse("chat-list"))
        self.assertContains(listing, "Your Reporting Manager")
        self.assertContains(listing, "Your Buddy")
        self.assertEqual(client.post(reverse("chat-send", args=[rm.pk]), {"body": "Hello!"}).status_code, 200)
        # the manager sees the candidate as their reportee
        self.assertContains(self.client_for(self.amy_user).get(reverse("chat-list")), "Your reportee")

    def test_sync_is_idempotent(self):
        self.finalize()
        self.finalize()
        onboarding.sync_onboarding_chats(self.candidate())
        self.assertEqual(self.chats().count(), 2)
        self.assertEqual(Message.objects.filter(is_system=True).count(), 2)

    def test_nothing_before_finalize(self):
        self.assertEqual(onboarding.sync_onboarding_chats(self.candidate()), [])
        self.assertFalse(self.chats().exists())

    def test_same_person_rm_and_buddy_gets_one_chat(self):
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).update(buddy_id=self.amy)
        self.finalize()
        self.assertEqual(self.chats().count(), 1)

    def test_rejected_candidate_gets_none(self):
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        self.finalize()
        self.assertFalse(self.chats().exists())


class ReassignTests(OnboardingBase):
    def setUp(self):
        super().setUp()
        self.finalize()
        self.old_rm = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()

    def test_new_rm_gets_a_chat_and_old_one_is_read_only(self):
        self.reassign(reporting_manager_id=self.hr)
        self.old_rm.refresh_from_db()
        self.assertTrue(self.old_rm.read_only)
        self.assertIn("is no longer Cara Cand's Reporting Manager", self.old_rm.read_only_reason)
        new = self.chats(Conversation.PURPOSE_REPORTING_MANAGER, read_only=False).get()
        self.assertTrue(new.participants.filter(employee=self.hr).exists())
        with self.assertRaisesMessage(services.ChatError, "no longer"):
            services.send_message(self.candidate_actor(), self.old_rm, "hi?")
        # the old chat stays readable
        response = self.candidate_client().get(reverse("chat-thread", args=[self.old_rm.pk]))
        self.assertContains(response, "kept for reference")

    def test_changing_back_reopens_the_old_chat(self):
        services.send_message(self.emp(self.amy), self.old_rm, "history")
        self.reassign(reporting_manager_id=self.hr)
        self.reassign(reporting_manager_id=self.amy)
        self.old_rm.refresh_from_db()
        self.assertFalse(self.old_rm.read_only)
        self.assertEqual(self.chats(Conversation.PURPOSE_REPORTING_MANAGER).count(), 2)
        self.assertTrue(self.old_rm.messages.filter(body="history").exists())

    def test_removing_the_buddy_closes_their_chat(self):
        self.reassign(buddy_id=None)
        buddy = self.chats(Conversation.PURPOSE_BUDDY).get()
        self.assertTrue(buddy.read_only)


class CarryOverTests(OnboardingBase):
    def setUp(self):
        super().setUp()
        self.finalize()
        self.rm_chat = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        services.send_message(self.candidate_actor(), self.rm_chat, "message as a candidate")
        from horilla.test_access_control import make_employee

        self.joined_user, self.joined = make_employee("chat_joined")

    def test_conversion_moves_the_chats_with_history(self):
        candidate = self.candidate()
        candidate.converted_employee_id = self.joined
        candidate.save()
        self.assertFalse(Participant.objects.filter(candidate=self.cand, employee__isnull=True).exists())
        actor = self.emp(self.joined)
        rows = services.conversation_rows(actor)
        self.assertEqual({r["conversation"].pk for r in rows}, set(self.chats().values_list("pk", flat=True)))
        member = access.membership(actor, self.rm_chat)
        bodies = [m.body for m in services.visible_messages(self.rm_chat, member)]
        self.assertIn("message as a candidate", bodies)
        # now an employee: the candidate daily limit no longer applies
        self.assertIsNone(services.candidate_messages_left(actor, self.rm_chat))

    def test_conversion_without_signal_is_linked_on_first_use(self):
        Candidate.objects.filter(pk=self.cand.pk).update(converted_employee_id=self.joined)
        self.assertTrue(Participant.objects.filter(candidate=self.cand, employee__isnull=True).exists())
        response = self.client_for(self.joined_user).get(reverse("chat-list"))
        self.assertContains(response, "chat_amy")
        self.assertFalse(Participant.objects.filter(candidate=self.cand, employee__isnull=True).exists())

    def test_direct_chat_moves_to_the_employee_key(self):
        direct = services.start_direct(self.emp(self.hr), candidate=self.cand)
        candidate = self.candidate()
        candidate.converted_employee_id = self.joined
        candidate.save()
        direct.refresh_from_db()
        self.assertEqual(direct.direct_key, services._direct_key(f"e{self.hr.pk}", f"e{self.joined.pk}"))
        set_company = __import__("chat.tests.test_chat", fromlist=["set_company"]).set_company
        set_company(self.joined, self.co)
        self.assertEqual(services.start_direct(self.emp(self.hr), employee=self.joined).pk, direct.pk)


class EmployeeReportingManagerTests(ChatBase):
    def setUp(self):
        super().setUp()
        info = self.amy.employee_work_info
        info.reporting_manager_id = self.ben
        info.save()

    def test_suggested_and_opened_without_permission(self):
        actor = self.emp(self.amy)
        self.assertEqual(onboarding.rm_suggestion(actor), self.ben)
        client = self.client_for(self.amy_user)
        self.assertContains(client.get(reverse("chat-list")), "Your Reporting Manager · tap to chat")
        response = client.post(reverse("chat-reporting-manager"))
        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get(pk=response.json()["conversation"])
        self.assertEqual(conversation.purpose, Conversation.PURPOSE_REPORTING_MANAGER)
        self.assertIsNone(onboarding.rm_suggestion(actor))
        # opening again lands in the same chat
        self.assertEqual(client.post(reverse("chat-reporting-manager")).json()["conversation"], conversation.pk)
        services.send_message(actor, conversation, "Hi boss")

    def test_rm_change_closes_the_old_chat(self):
        conversation = onboarding.open_rm_chat(self.emp(self.amy))
        info = type(self.amy.employee_work_info).objects.get(pk=self.amy.employee_work_info.pk)
        info.reporting_manager_id = self.hr
        info.save()
        conversation.refresh_from_db()
        self.assertTrue(conversation.read_only)
        self.assertEqual(onboarding.rm_suggestion(self.emp(self.amy)), self.hr)

    def test_no_manager_no_suggestion(self):
        self.assertIsNone(onboarding.rm_suggestion(self.emp(self.hr)))
        self.assertEqual(self.client_for(self.hr_user).post(reverse("chat-reporting-manager")).status_code, 403)


class BackfillTests(OnboardingBase):
    def test_backfill_creates_missing_chats_once(self):
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).update(configuration_finalized_at="2026-12-01T10:00:00Z")
        migration = importlib.import_module("chat.migrations.0002_backfill_onboarding_chats")
        migration.backfill(django_apps, None)
        migration.backfill(django_apps, None)
        self.assertEqual(self.chats().count(), 2)
        self.assertEqual(self.chats(Conversation.PURPOSE_BUDDY).get().messages.count(), 1)
        # the welcome counts as unread on both sides
        self.assertTrue(services.has_unread(self.candidate_actor()))
        self.assertTrue(services.has_unread(self.emp(self.amy)))
        # reversing removes only untouched system chats
        rm = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        services.send_message(self.emp(self.amy), rm, "real message")
        migration.remove_backfilled(django_apps, None)
        self.assertEqual(list(self.chats().values_list("pk", flat=True)), [rm.pk])

    def test_daily_limit_setting_respected_in_rm_chat(self):
        setting = ChatSetting.current()
        setting.candidate_daily_limit = 1
        setting.save()
        self.finalize()
        rm = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        services.send_message(self.candidate_actor(), rm, "one")
        with self.assertRaises(services.ChatError):
            services.send_message(self.candidate_actor(), rm, "two")


class AssignmentBellTests(OnboardingBase):
    def test_finalize_rings_the_rm_and_buddy_bells(self):
        from notifications.models import Notification

        self.finalize()
        verbs = {
            n.recipient_id: n.verb for n in Notification.objects.filter(recipient__in=[self.amy_user, self.ben_user])
        }
        self.assertIn("Reporting Manager", verbs[self.amy_user.pk])
        self.assertIn("Onboarding Buddy", verbs[self.ben_user.pk])
