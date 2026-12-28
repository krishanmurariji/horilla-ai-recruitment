"""
chat/tests/test_portal.py

The candidate portal (recruitment's candidate self-tracking page) after the chat change: the Messages button
in the top bar replaces the old always-open chat column and shows only once someone has written to the
candidate, the "Your onboarding team" cards, and the log-out button. The page's design itself (profile, photo,
job card, cards that show once they have records) is tested in recruitment/tests/test_portal_redesign.py.
"""

import datetime

from django.urls import reverse
from django.utils import timezone

from chat import portal, services
from chat.models import Conversation, Participant
from chat.tests.test_onboarding_chats import OnboardingBase
from recruitment.models import Candidate, RecruitmentGeneralSetting


class PortalBase(OnboardingBase):
    def setUp(self):
        super().setUp()
        RecruitmentGeneralSetting.objects.update_or_create(
            company_id=self.co, defaults={"candidate_self_tracking": True}
        )

    def portal(self, client=None):
        return (client or self.candidate_client()).get(reverse("candidate-self-status-tracking"))

    def hr_writes(self, candidate=None, text="Hello from HR"):
        """HR opens a chat with the candidate and writes to them. Returns the chat."""
        conversation = services.start_direct(self.emp(self.hr), candidate=candidate or self.cand)
        services.send_message(self.emp(self.hr), conversation, text)
        return conversation


class PortalChatTests(PortalBase):
    def test_messages_button_once_someone_has_written(self):
        page = self.portal()
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="chatNavBtn"')
        self.hr_writes()
        page = self.portal()
        self.assertContains(page, 'id="chatNavBtn"')
        self.assertContains(page, 'id="chatDrawer"')
        # the old StageNote chat is commented out, not just hidden
        self.assertNotContains(page, 'id="chatBody"')
        self.assertNotContains(page, "/ws/chat/")
        self.assertNotContains(page, 'data-main-tab="chat"')
        self.assertNotContains(page, "TODO(chat-cleanup)")

    def test_old_tab_addresses_still_open_the_page(self):
        from recruitment.models import InterviewSchedule

        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=datetime.date.today(), interview_time=datetime.time(9, 0)
        )
        for tab in ("chat", "schedule-interview", '"</script><b>x'):
            page = self.candidate_client().get(reverse("candidate-self-status-tracking"), {"tab": tab})
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, 'id="cp-schedule-interview"')
        # the section name goes into the page's script escaped
        self.assertNotContains(page, "</script><b>x")

    def test_inactive_candidate_gets_no_chat_button(self):
        self.hr_writes()
        Candidate.objects.filter(pk=self.cand.pk).update(is_active=False)
        request = self.portal().wsgi_request
        self.assertFalse(portal.chat_enabled(request, Candidate.objects.get(pk=self.cand.pk)))

    def test_staff_looking_at_the_portal_get_no_chat_button(self):
        self.hr_writes()
        client = self.client_for(self.hr_user)
        session = client.session
        session["candidate_id"] = self.cand.pk
        session.save()
        page = self.portal(client)
        self.assertFalse(portal.chat_enabled(page.wsgi_request, self.cand))
        self.assertNotContains(page, 'id="chatNavBtn"')

    def test_the_page_says_where_the_cleanup_is(self):
        with open("recruitment/templates/candidate/candidate_self_tracking.html", encoding="utf-8") as handle:
            source = handle.read()
        self.assertGreaterEqual(source.count("TODO(chat-cleanup)"), 3)


class HasMessagesTests(PortalBase):
    """The Messages button waits for a message: candidates never start chats, so an empty panel helps nobody."""

    def test_an_open_chat_is_not_enough_a_message_is(self):
        self.assertFalse(portal.has_messages(self.cand))
        conversation = services.start_direct(self.emp(self.hr), candidate=self.cand)
        self.assertFalse(portal.has_messages(self.cand))
        services.send_message(self.emp(self.hr), conversation, "Hi Cara")
        self.assertTrue(portal.has_messages(self.cand))

    def test_the_reporting_manager_and_buddy_welcome_counts(self):
        # the welcome is a system note with no sender
        self.finalize()
        self.assertTrue(portal.has_messages(self.cand))
        self.assertContains(self.portal(), 'id="chatNavBtn"')

    def test_the_candidates_own_messages_do_not_count(self):
        conversation = self.hr_writes()
        services.send_message(self.candidate_actor(), conversation, "Thanks!")
        services.delete_message(self.emp(self.hr), conversation.messages.get(sender__employee=self.hr))
        self.assertFalse(portal.has_messages(self.cand))

    def test_a_deleted_message_does_not_count(self):
        conversation = self.hr_writes()
        services.delete_message(self.emp(self.hr), conversation.messages.get())
        self.assertFalse(portal.has_messages(self.cand))

    def test_messages_from_before_they_joined_do_not_count(self):
        conversation = self.hr_writes()
        Participant.objects.filter(conversation=conversation, candidate=self.cand).update(
            joined_at=timezone.now() + datetime.timedelta(minutes=1)
        )
        self.assertFalse(portal.has_messages(self.cand))

    def test_a_chat_they_left_does_not_count(self):
        conversation = self.hr_writes()
        Participant.objects.filter(conversation=conversation, candidate=self.cand).update(left_at=timezone.now())
        self.assertFalse(portal.has_messages(self.cand))

    def test_another_candidates_messages_do_not_count(self):
        other = Candidate.objects.create(
            name="Other Cand", email="other@example.com", recruitment_id=self.rec, job_position_id=self.cand.job_position_id
        )
        self.hr_writes(candidate=other)
        self.assertTrue(portal.has_messages(other))
        self.assertFalse(portal.has_messages(self.cand))


class OnboardingTeamTests(PortalBase):
    def test_no_team_before_finalize(self):
        self.assertEqual(portal.onboarding_team(self.candidate()), [])
        self.assertNotContains(self.portal(), "Your onboarding team")

    def test_team_cards_after_finalize(self):
        self.finalize()
        team = portal.onboarding_team(self.candidate())
        self.assertEqual([[str(role) for role in card["roles"]] for card in team], [["Reporting Manager"], ["Buddy"]])
        rm_chat = self.chats(Conversation.PURPOSE_REPORTING_MANAGER).get()
        self.assertEqual(team[0]["conversation_id"], rm_chat.pk)
        self.assertEqual(team[0]["name"], self.amy.get_full_name())
        # no photo: the card shows their initials
        self.assertIsNone(team[0]["photo_url"])
        page = self.portal()
        self.assertContains(page, "Your onboarding team")
        self.assertContains(page, self.ben.get_full_name())
        self.assertContains(page, 'data-ch-launch="%s"' % rm_chat.pk)
        # name, designation and photo only: no email or phone of the team members
        self.assertNotContains(page, self.amy.email)

    def test_one_card_when_the_same_person_holds_both_roles(self):
        self.detail.buddy_id = self.amy
        self.detail.save()
        self.finalize()
        team = portal.onboarding_team(self.candidate())
        self.assertEqual(len(team), 1)
        self.assertEqual([str(role) for role in team[0]["roles"]], ["Reporting Manager", "Buddy"])

    def test_rejected_candidate_has_no_team(self):
        self.finalize()
        Candidate.objects.filter(pk=self.cand.pk).update(canceled=True)
        self.assertEqual(portal.onboarding_team(self.candidate()), [])

    def test_reassigned_card_points_at_the_new_chat(self):
        self.finalize()
        self.reassign(reporting_manager_id=self.hr)
        team = portal.onboarding_team(self.candidate())
        new_chat = self.chats(Conversation.PURPOSE_REPORTING_MANAGER, read_only=False).get()
        self.assertEqual(team[0]["name"], self.hr.get_full_name())
        self.assertEqual(team[0]["conversation_id"], new_chat.pk)


class CandidateLogoutTests(PortalBase):
    def test_logout_clears_the_candidate_session(self):
        client = self.candidate_client()
        response = client.post(reverse("candidate-logout"))
        self.assertRedirects(response, reverse("candidate-login"), fetch_redirect_response=False)
        self.assertNotIn("candidate_id", client.session)

    def test_logout_needs_a_post(self):
        client = self.candidate_client()
        self.assertEqual(client.get(reverse("candidate-logout")).status_code, 405)
        self.assertIn("candidate_id", client.session)

    def test_after_log_out_the_portal_address_opens_the_login_page(self):
        # a relative "candidate-login/" landed under the portal's own address: a 404 instead of the login page
        client = self.candidate_client()
        client.post(reverse("candidate-logout"))
        response = client.get(reverse("candidate-self-status-tracking"))
        self.assertRedirects(response, reverse("candidate-login"))

    def test_without_a_session_the_portal_address_opens_the_login_page(self):
        response = self.client.get(reverse("candidate-self-status-tracking"))
        self.assertRedirects(response, reverse("candidate-login"))
