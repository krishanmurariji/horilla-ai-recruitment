"""
The candidate portal follows the candidate along: the status pill (Interviewing, Offer, Offer accepted,
Joined only from the joining date), the offer card with its Accept / Decline links, and a "Next interview"
card that leaves out interviews that are over.
"""

import datetime

from django.utils import timezone

from chat.tests.test_portal import PortalBase
from recruitment.models import Candidate, CandidateLOIResponse, InterviewSchedule, Stage
from recruitment.views.views import _candidate_status


class PortalStatusTests(PortalBase):
    def stage(self, stage_type):
        stage = Stage.objects.filter(recruitment_id=self.rec, stage_type=stage_type).first() or Stage.objects.create(
            recruitment_id=self.rec, stage=f"{stage_type.title()} (test)", stage_type=stage_type
        )
        Candidate.objects.filter(pk=self.cand.pk).update(stage_id=stage)

    def offer(self, status="pending"):
        return CandidateLOIResponse.objects.create(
            candidate_id=self.cand, token=f"tok-{status}", status=status, last_sent_at=timezone.now(),
            responded_at=timezone.now() if status != "pending" else None,
        )

    def label(self):
        candidate = Candidate.objects.get(pk=self.cand.pk)
        offer = candidate.get_latest_loi_response()
        return str(_candidate_status(candidate, offer)["label"])

    def test_the_pill_follows_the_stage(self):
        self.assertEqual(self.label(), "Applied")
        self.stage("interview")
        self.assertEqual(self.label(), "Interviewing")
        self.stage("offered")
        self.assertEqual(self.label(), "Offer")

    def test_an_accepted_offer_says_so(self):
        self.stage("offered")
        self.offer("accepted")
        self.assertEqual(self.label(), "Offer accepted")

    def test_joined_only_from_the_joining_date(self):
        future = datetime.date.today() + datetime.timedelta(days=30)
        Candidate.objects.filter(pk=self.cand.pk).update(converted=True, joining_date=future)
        self.assertEqual(self.label(), "Onboarding")
        Candidate.objects.filter(pk=self.cand.pk).update(joining_date=datetime.date.today())
        self.assertEqual(self.label(), "Joined")

    def test_the_portal_shows_the_offer_with_its_links(self):
        offer = self.offer()
        page = self.portal()
        self.assertContains(page, "You have a Letter of Intent")
        self.assertContains(page, f"/loi-response/{offer.token}/accept/")
        self.assertContains(page, f"/loi-response/{offer.token}/decline/")

    def test_a_declined_offer_is_not_shown(self):
        self.offer("declined")
        self.assertNotContains(self.portal(), "Your offer")

    def test_next_interview_leaves_out_finished_ones(self):
        today = datetime.date.today()
        InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=today - datetime.timedelta(days=1), interview_time=datetime.time(10)
        )
        page = self.portal()
        self.assertIsNone(page.context["next_interview"])
        upcoming = InterviewSchedule.objects.create(
            candidate_id=self.cand, interview_date=today + datetime.timedelta(days=2), interview_time=datetime.time(10)
        )
        self.assertEqual(self.portal().context["next_interview"], upcoming)
        # once they are offered, no interview is "next"
        self.stage("offered")
        self.assertIsNone(self.portal().context["next_interview"])
