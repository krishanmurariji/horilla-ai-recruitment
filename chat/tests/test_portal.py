"""
chat/tests/test_portal.py

The candidate portal (recruitment's candidate self-tracking page) after the chat change: the chat button
replaces the old always-open chat column, the "Your onboarding team" cards, and the log-out button.
"""

from django.urls import reverse

from chat import portal
from chat.models import Conversation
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


class PortalChatTests(PortalBase):
    def test_candidate_gets_the_chat_button_and_no_old_chat_column(self):
        page = self.portal()
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="chatNavBtn"')
        self.assertContains(page, 'id="chatDrawer"')
        self.assertContains(page, "data-ch-launch")
        # the old StageNote chat is commented out, not just hidden
        self.assertNotContains(page, 'id="chatBody"')
        self.assertNotContains(page, "/ws/chat/")
        self.assertNotContains(page, 'data-main-tab="chat"')
        self.assertNotContains(page, "TODO(chat-cleanup)")

    def test_old_chat_tab_in_the_address_falls_back_to_the_first_tab(self):
        import datetime

        from recruitment.models import InterviewSchedule

        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=datetime.date.today(), interview_time=datetime.time(9, 0)
        )
        page = self.candidate_client().get(reverse("candidate-self-status-tracking") + "?tab=chat")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-main-tab="schedule-interview"')

    def test_inactive_candidate_gets_no_chat_button(self):
        Candidate.objects.filter(pk=self.cand.pk).update(is_active=False)
        request = self.portal().wsgi_request
        self.assertFalse(portal.chat_enabled(request, Candidate.objects.get(pk=self.cand.pk)))

    def test_staff_looking_at_the_portal_get_no_chat_button(self):
        client = self.client_for(self.hr_user)
        session = client.session
        session["candidate_id"] = self.cand.pk
        session.save()
        page = self.portal(client)
        self.assertFalse(portal.chat_enabled(page.wsgi_request, self.cand))

    def test_the_page_says_where_the_cleanup_is(self):
        with open("recruitment/templates/candidate/candidate_self_tracking.html", encoding="utf-8") as handle:
            source = handle.read()
        self.assertGreaterEqual(source.count("TODO(chat-cleanup)"), 3)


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


class PortalDesignTests(PortalBase):
    """The redesigned page: the profile, sections that show only once they have records, and the phone pages."""

    def context(self):
        from recruitment.views.views import _candidate_portal_context

        request = self.portal().wsgi_request
        return _candidate_portal_context(request, self.candidate())

    def test_profile_shows_email_phone_and_status(self):
        Candidate.objects.filter(pk=self.cand.pk).update(email="rachita@example.com", mobile="9876543210")
        page = self.portal()
        self.assertContains(page, 'href="mailto:rachita@example.com"')
        self.assertContains(page, 'href="tel:9876543210"')
        self.assertContains(page, "cp-hero__status--gray")

    def test_status_follows_onboarding_and_joining(self):
        Candidate.objects.filter(pk=self.cand.pk).update(hired=True, start_onboard=True)
        self.assertEqual(str(self.context()["candidate_status"]["label"]), "Onboarding")
        Candidate.objects.filter(pk=self.cand.pk).update(converted=True)
        self.assertEqual(str(self.context()["candidate_status"]["label"]), "Joined")

    def test_nothing_yet_shows_one_note_and_no_tabs(self):
        page = self.portal()
        self.assertEqual(self.context()["portal_sections"], [])
        self.assertContains(page, 'class="cp-waiting"')
        self.assertNotContains(page, 'role="tab"')
        self.assertNotContains(page, 'data-go="documents"')
        self.assertNotContains(page, 'class="cp-next"')

    def test_a_section_appears_once_it_has_a_record(self):
        import datetime

        from recruitment.models import CandidateDocument, InterviewSchedule

        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=datetime.date.today(), interview_time=datetime.time(9, 0)
        )
        page = self.portal()
        self.assertEqual(self.context()["portal_sections"], ["schedule-interview"])
        self.assertContains(page, 'data-main-tab="schedule-interview"')
        self.assertNotContains(page, 'data-main-tab="documents"')
        self.assertNotContains(page, 'data-main-tab="my-task"')
        self.assertNotContains(page, 'class="cp-waiting"')

        CandidateDocument.objects.create(title="PAN card", candidate_id=self.cand)
        page = self.portal()
        self.assertEqual(self.context()["portal_sections"], ["schedule-interview", "documents"])
        self.assertContains(page, 'data-main-tab="documents"')
        self.assertContains(page, 'data-go="documents"')
        self.assertContains(page, "PAN card")

    def test_page_has_the_phone_bar_and_the_up_next_cards(self):
        page = self.portal()
        self.assertContains(page, 'class="cp-bottomnav"')
        self.assertContains(page, 'data-go="home"')
        self.assertContains(page, 'id="cpUpnext"')
        self.assertContains(page, "candidate_portal.css")
        self.assertContains(page, "viewport-fit=cover")

    def test_next_interview_card(self):
        import datetime

        from recruitment.models import InterviewSchedule

        soon = datetime.date.today() + datetime.timedelta(days=3)
        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=soon, interview_time=datetime.time(10, 30)
        )
        page = self.portal()
        self.assertContains(page, "10:30 AM")
        self.assertContains(page, soon.strftime("%A"))

    def test_task_update_keeps_the_interviews_list(self):
        import datetime

        from recruitment.models import InterviewSchedule

        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=datetime.date.today(), interview_time=datetime.time(9, 0)
        )
        response = self.candidate_client().get(reverse("candidate-task-self-update", args=[999999]))
        self.assertContains(response, "cp-iv--today")
