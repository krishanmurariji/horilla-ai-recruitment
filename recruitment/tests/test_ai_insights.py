"""
recruitment/tests/test_ai_insights.py

Coverage for the AI Insights tab redesign: the score breakdown saved by
recruitment/ai_scoring.py (sub-scores, experience, matched skills,
strengths/concerns, and the checks that keep them grounded in the resume
text), the display values from recruitment/ai_insights.py, and both
panels of the tab rendered in every state. Only the LLM call is mocked.
"""

import json
import re
from unittest.mock import patch

from django.test import Client
from django.urls import reverse

from base.models import JobPosition
from employee.models import Employee
from horilla_auth.models import HorillaUser
from recruitment import ai_insights, ai_scoring, run_lock
from recruitment.ai_job_match import NO_OTHER_JOBS_MESSAGE
from recruitment.models import (
    CandidateAIScore,
    CandidateJobSuggestion,
    Recruitment,
    Skill,
)
from recruitment.tests.test_ai_scoring import AIScoringTestCase

RESUME_TEXT = (
    "Jane Doe\n"
    "Backend Engineer with 5 years of experience building Python and Django "
    "services for payments and logistics teams.\n"
    "Skills: Python, Django, REST APIs, PostgreSQL, .NET, C++ and C#.\n"
    "Built ASP.NET Core services and Python data pipelines at Example Corp "
    "from 2020 to present, maintaining microservices and CI pipelines.\n"
    "Education: B.Sc. Computer Science, State University, 2018."
)

FULL_LLM_RESULT = {
    "score": 80,
    "sub_scores": {
        "skills": 84,
        "experience": 78,
        "education": 76,
        "keyword_match": 99,
    },
    "experience": {"candidate_years": 5, "required_years": 3, "technical": 88},
    "matched_skills": ["Python", "Django"],
    "missing_skills": ["Kubernetes"],
    "strengths": ["Five years of Python/Django backend work", "Owns payment services"],
    "concerns": ["No team leadership shown"],
    "reasoning": "Strong backend match.",
}


class BreakdownTestCase(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.recruitment.description = "We need 3+ years of backend experience."
        self.recruitment.save()

    def add_job_skills(self, *titles):
        for title in titles:
            self.recruitment.skills.add(Skill.objects.create(title=title))

    def score(self, *results, candidate=None, resume_text=RESUME_TEXT):
        candidate = candidate or self.make_candidate()
        side_effect = list(results) if len(results) > 1 else [results[0], results[0]]
        with patch(
            "recruitment.ai_scoring.extract_resume_text", return_value=resume_text
        ), patch("recruitment.ai_scoring._call_llm", side_effect=side_effect):
            return ai_scoring.score_candidate(candidate)


class ScoreBreakdownTests(BreakdownTestCase):
    def test_breakdown_is_saved(self):
        self.add_job_skills("Python", "Django", "Kubernetes")
        result = self.score(FULL_LLM_RESULT)

        self.assertEqual(result.status, "scored")
        self.assertEqual(result.score, 80)
        breakdown = result.breakdown
        self.assertEqual(breakdown["version"], ai_scoring.BREAKDOWN_VERSION)
        self.assertEqual(breakdown["sub_scores"]["skills"], 84)
        self.assertEqual(breakdown["sub_scores"]["experience"], 78)
        self.assertEqual(breakdown["sub_scores"]["education"], 76)
        self.assertEqual(
            breakdown["experience"],
            {"candidate_years": 5.0, "required_years": 3.0, "technical": 88},
        )
        self.assertEqual(breakdown["strengths"], FULL_LLM_RESULT["strengths"])
        self.assertEqual(breakdown["concerns"], FULL_LLM_RESULT["concerns"])
        self.assertEqual(breakdown["missing_skills"], ["Kubernetes"])
        # strengths and concerns still feed key_points, as before
        self.assertEqual(
            result.key_points[:3],
            FULL_LLM_RESULT["strengths"] + FULL_LLM_RESULT["concerns"],
        )
        self.assertEqual(result.confidence, "high")

    def test_keyword_match_and_matched_skills_come_from_resume_text(self):
        # The model claims 99% keyword match and that Kubernetes matched;
        # only Python and Django are actually in the resume.
        self.add_job_skills("Python", "Django", "Kubernetes")
        claimed = {**FULL_LLM_RESULT, "matched_skills": ["Python", "Kubernetes"]}
        breakdown = self.score(claimed).breakdown

        self.assertEqual(breakdown["keyword_source"], "job_skills")
        self.assertEqual(breakdown["job_skill_count"], 3)
        self.assertEqual(breakdown["sub_scores"]["keyword_match"], 67)  # 2 of 3
        # most-mentioned first: Python appears 3 times, Django twice
        self.assertEqual(breakdown["matched_skills"], ["Python", "Django"])

    def test_missing_skills_come_from_resume_text_when_job_lists_skills(self):
        # The model wrongly says Django is missing and never mentions
        # Terraform: the resume text decides, and the model's mistake no
        # longer marks the score low confidence.
        self.add_job_skills("Python", "Django", "Kubernetes", "Terraform")
        claimed = {**FULL_LLM_RESULT, "missing_skills": ["Django", "Kubernetes"]}
        result = self.score(claimed)

        self.assertEqual(
            result.breakdown["missing_skills"], ["Kubernetes", "Terraform"]
        )
        self.assertEqual(result.breakdown["missing_source"], "resume_text")
        self.assertNotIn("hallucinated_missing_skill", result.flags)
        self.assertEqual(result.confidence, "high")
        self.assertIn(
            "Job skills not found in the resume: Kubernetes, Terraform",
            result.key_points,
        )

    def test_job_without_skills_still_checks_the_models_missing_skills(self):
        claimed = {**FULL_LLM_RESULT, "missing_skills": ["Django", "Kubernetes"]}
        result = self.score(claimed)

        self.assertEqual(result.breakdown["missing_skills"], ["Kubernetes"])
        self.assertEqual(result.breakdown["missing_source"], "ai")
        self.assertIn("hallucinated_missing_skill", result.flags)
        self.assertEqual(result.confidence, "low")

    def prompts_sent(self, resume_text=RESUME_TEXT):
        prompts = []

        def fake_chat(prompt, **kwargs):
            prompts.append(prompt)
            return json.dumps(FULL_LLM_RESULT)

        with patch(
            "recruitment.ai_scoring.extract_resume_text", return_value=resume_text
        ), patch("recruitment.ai_scoring.ai_client.chat", side_effect=fake_chat):
            ai_scoring.score_candidate(self.make_candidate())
        return prompts

    def test_prompt_states_the_checked_job_skills_as_facts(self):
        # So the model's concerns can't call a skill missing that the
        # resume shows - and it isn't asked for a missing-skill list that
        # would be thrown away.
        self.add_job_skills("Python", "Kubernetes")
        prompts = self.prompts_sent()
        self.assertEqual(len(prompts), 2)
        prompt = prompts[0]
        self.assertIn(
            "Job skills found in the resume text (checked word-for-word - a fact): "
            '["Python"]',
            prompt,
        )
        self.assertIn('["Kubernetes"]', prompt)
        self.assertNotIn("missing_skills:", prompt)
        self.assertIn("never say a skill from the 'found in the resume text'", prompt)

    def test_prompt_without_job_skills_asks_for_missing_skills(self):
        prompt = self.prompts_sent()[0]
        self.assertIn("missing_skills:", prompt)
        self.assertNotIn("Job skills found in the resume text", prompt)

    def test_job_skill_count_ignores_duplicates(self):
        job = {
            "title": "",
            "full_description": "",
            "skills": ["Python", "python ", "Django", " "],
        }
        breakdown = ai_scoring._build_breakdown(
            self.make_candidate(), job, RESUME_TEXT, [FULL_LLM_RESULT], []
        )
        self.assertEqual(breakdown["job_skill_count"], 2)
        self.assertEqual(breakdown["sub_scores"]["keyword_match"], 100)

    def test_rich_text_job_description_still_asks_for_years(self):
        self.recruitment.description = "<p>Minimum 3&nbsp;years of Django.</p>"
        self.recruitment.save()
        breakdown = self.score(FULL_LLM_RESULT).breakdown
        self.assertEqual(breakdown["experience"]["required_years"], 3.0)

    def test_matched_skills_use_the_resume_spelling(self):
        # Skill titles are stored capitalized ("Asp.net core"), the chip
        # should read the way the resume writes it.
        self.add_job_skills("ASP.NET Core", "rest apis")
        breakdown = self.score(FULL_LLM_RESULT).breakdown
        self.assertCountEqual(
            breakdown["matched_skills"], ["ASP.NET Core", "REST APIs"]
        )

    def test_job_without_skills_uses_ai_matches_checked_against_text(self):
        claimed = {
            **FULL_LLM_RESULT,
            "matched_skills": ["Python", "Rust", 42],
            "sub_scores": {**FULL_LLM_RESULT["sub_scores"], "keyword_match": 70},
        }
        breakdown = self.score(claimed).breakdown
        self.assertEqual(breakdown["keyword_source"], "ai")
        self.assertEqual(breakdown["matched_skills"], ["Python"])
        self.assertEqual(breakdown["sub_scores"]["keyword_match"], 70)

    def test_sub_scores_are_averaged_over_both_passes(self):
        second = {
            **FULL_LLM_RESULT,
            "score": 84,
            "sub_scores": {"skills": 90, "experience": 70, "education": None},
            "experience": {"candidate_years": 4, "required_years": 3, "technical": 80},
        }
        breakdown = self.score(FULL_LLM_RESULT, second).breakdown
        self.assertEqual(breakdown["sub_scores"]["skills"], 87)
        self.assertEqual(breakdown["sub_scores"]["experience"], 74)
        self.assertEqual(
            breakdown["sub_scores"]["education"], 76
        )  # only one pass gave it
        self.assertEqual(breakdown["experience"]["candidate_years"], 4.5)
        self.assertEqual(breakdown["experience"]["technical"], 84)

    def test_job_mentioning_no_years_is_a_fresher_role(self):
        # The model inferred 5 years (e.g. from a "Senior" title), but the
        # job never asks for any - such a job is open to freshers.
        self.recruitment.title = "Senior Backend Engineer"
        self.recruitment.description = "Build backend services with our team."
        self.recruitment.save()
        claimed = {
            **FULL_LLM_RESULT,
            "experience": {"candidate_years": 5, "required_years": 5, "technical": 88},
        }
        breakdown = self.score(claimed).breakdown
        self.assertEqual(breakdown["experience"]["required_years"], 0.0)

    def test_required_years_fall_back_to_the_job_description(self):
        self.recruitment.description = "<p>Minimum two years of Django experience.</p>"
        self.recruitment.save()
        claimed = {**FULL_LLM_RESULT, "experience": {"candidate_years": 5}}
        breakdown = self.score(claimed).breakdown
        self.assertEqual(breakdown["experience"]["required_years"], 2.0)

    def test_candidate_without_stated_experience_is_a_fresher(self):
        claimed = {**FULL_LLM_RESULT, "experience": {"candidate_years": None}}
        breakdown = self.score(claimed).breakdown
        self.assertEqual(breakdown["experience"]["candidate_years"], 0.0)

    def test_candidate_years_fall_back_to_the_recorded_experience(self):
        candidate = self.make_candidate()
        candidate.experience_years = 2
        candidate.experience_months = 6
        candidate.save()
        claimed = {**FULL_LLM_RESULT, "experience": {}}
        breakdown = self.score(claimed, candidate=candidate).breakdown
        self.assertEqual(breakdown["experience"]["candidate_years"], 2.5)

    def test_breakdown_disagreeing_with_the_score_is_flagged(self):
        claimed = {
            **FULL_LLM_RESULT,
            "score": 90,
            "sub_scores": {"skills": 50, "experience": 55, "education": 60},
        }
        result = self.score(claimed)
        self.assertEqual(result.confidence, "low")
        self.assertIn("breakdown_inconsistent", result.flags)
        self.assertEqual(result.score, 90)  # the overall stays the AI's own

    def test_breakdown_within_threshold_is_not_flagged(self):
        result = self.score(FULL_LLM_RESULT)  # 80 vs mean(84, 78, 76) = 79.3
        self.assertNotIn("breakdown_inconsistent", result.flags)

    def test_malformed_breakdown_values_are_ignored(self):
        claimed = {
            "score": 70,
            "sub_scores": {"skills": "high", "experience": "85%", "education": [1]},
            "experience": "lots",
            "strengths": "not a list",
            "concerns": ["  ", "Short tenure\nat last job", 7],
            "reasoning": "ok",
        }
        result = self.score(claimed)
        self.assertEqual(result.status, "scored")
        breakdown = result.breakdown
        self.assertIsNone(breakdown["sub_scores"]["skills"])
        self.assertEqual(breakdown["sub_scores"]["experience"], 85)
        self.assertIsNone(breakdown["sub_scores"]["education"])
        self.assertEqual(breakdown["strengths"], [])
        self.assertEqual(breakdown["concerns"], ["Short tenure at last job"])
        self.assertEqual(breakdown["experience"]["candidate_years"], 0.0)

    def test_older_style_result_still_scores(self):
        # A model that only returns the earlier key_points shape.
        result = self.score(
            {"score": 82, "key_points": ["Strong match"], "reasoning": "Fine."}
        )
        self.assertEqual(result.status, "scored")
        self.assertEqual(result.key_points, ["Strong match"])
        self.assertEqual(result.breakdown["strengths"], [])


class GroundingHelperTests(BreakdownTestCase):
    def test_skills_with_punctuation_match_as_whole_terms(self):
        text = "Skills: .NET, C++ and C#. Built ASP.NET Core APIs."
        self.assertEqual(
            ai_scoring._match_skills(
                [".net", "c++", "c#", "Asp.net core", "Java"], text
            ),
            [".NET", "C++", "C#", "ASP.NET Core"],
        )
        # ASP.NET is .NET, so it counts for it; a term starting with a
        # letter still needs a clean start and end.
        self.assertEqual(ai_scoring._match_skills([".NET"], "ASP.NET only"), [".NET"])
        self.assertEqual(
            ai_scoring._match_skills(["SQL", "Java"], "MySQL and JavaScript"), []
        )
        # a version number doesn't stop a match
        self.assertEqual(
            ai_scoring._match_skills(["HTML", "CSS"], "HTML5 and CSS3"),
            ["HTML", "CSS"],
        )

    def test_skill_split_across_lines_still_matches(self):
        self.assertEqual(
            ai_scoring._match_skills(["REST APIs"], "designed REST\nAPIs"),
            ["REST APIs"],
        )

    def test_skills_in_emails_and_links_dont_count(self):
        text = ai_scoring._skill_search_text(
            "Mail riya@studio.net, see https://studio.net or www.riya.net. "
            "Built ASP.NET apps."
        )
        self.assertEqual(ai_scoring._match_skills([".NET"], text), [".NET"])
        only_contact = ai_scoring._skill_search_text("Mail riya@studio.net")
        self.assertEqual(ai_scoring._match_skills([".NET"], only_contact), [])

    def test_name_check_needs_the_whole_name_part(self):
        self.assertFalse(
            ai_scoring._name_present_in_resume(
                "Amit Kumar", "Contact: amit2000@gmail.com, kumar99@example.com"
            )
        )
        self.assertTrue(ai_scoring._name_present_in_resume("Amit", "AMIT SHARMA"))
        self.assertTrue(
            ai_scoring._name_present_in_resume("Amit", "amit.sharma@gmail.com")
        )

    def test_years_mentioned_in(self):
        cases = {
            "3+ years of experience": 3.0,
            "at least two years": 2.0,
            "2-4 yrs in Django": 2.0,
            "<p><b>5</b> years</p>": 5.0,
            "1.5 years minimum": 1.5,
            "<p>Minimum 3&nbsp;years</p>": 3.0,
            "At least 18 months of experience": 1.5,
            "6 months internship": 0.5,
            "Senior engineer, great team": None,
            "": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(ai_scoring._years_mentioned_in(text), expected)


class ScoreInsightTests(BreakdownTestCase):
    def setUp(self):
        super().setUp()
        self.candidate = self.make_candidate()

    def make_score(self, breakdown=None, status="scored", score=80):
        return CandidateAIScore.objects.create(
            candidate=self.candidate,
            status=status,
            score=score,
            breakdown=breakdown or {},
        )

    def breakdown(self, **overrides):
        data = {
            "version": 1,
            "sub_scores": {
                "skills": 90,
                "experience": 60,
                "education": None,
                "keyword_match": 40,
            },
            "keyword_source": "job_skills",
            "job_skill_count": 5,
            "matched_skills": ["Python", "Django"],
            "missing_skills": ["Kubernetes"],
            "experience": {
                "candidate_years": 5.0,
                "required_years": 3.0,
                "technical": 88,
            },
            "strengths": ["a"],
            "concerns": ["b", "c"],
        }
        data.update(overrides)
        return data

    def test_unscored_attempt_has_no_insight(self):
        self.assertIsNone(ai_insights.score_insight(None))
        self.assertIsNone(
            ai_insights.score_insight(self.make_score(status="no_resume", score=None))
        )

    def test_score_saved_before_breakdowns(self):
        insight = ai_insights.score_insight(self.make_score())
        self.assertFalse(insight["has_breakdown"])
        self.assertEqual(insight["gauge"]["dash"], 80)

    def test_rings(self):
        insight = ai_insights.score_insight(self.make_score(self.breakdown()))
        rings = {ring["label"]: ring for ring in insight["rings"]}
        self.assertEqual(rings["Skills Match"]["display"], "90%")
        self.assertEqual(rings["Skills Match"]["color"], ai_insights.GOOD)
        self.assertEqual(rings["Experience Match"]["color"], ai_insights.FAIR)
        self.assertEqual(rings["Education Match"]["display"], "N/A")
        self.assertEqual(rings["Education Match"]["dash"], 0)
        self.assertEqual(rings["Job Fit (Keyword Match)"]["color"], ai_insights.WEAK)
        self.assertEqual(
            str(rings["Job Fit (Keyword Match)"]["note"]), "2 of 5 job skills in resume"
        )
        self.assertEqual(insight["concern_count"], 3)  # 2 concerns + 1 missing skill

    def test_top_five_skills(self):
        skills = [f"Skill{i}" for i in range(8)]
        insight = ai_insights.score_insight(
            self.make_score(self.breakdown(matched_skills=skills))
        )
        self.assertEqual(insight["top_skills"], skills[:5])
        self.assertEqual(insight["other_skills"], skills[5:])

    def test_experience_card(self):
        cases = [
            (5.0, 3.0, "5.0 / 3+ years", 100),
            (2.0, 4.0, "2.0 / 4+ years", 50),
            (0.0, 2.0, "Fresher / 2+ years", 0),
            (3.0, 0.0, "3.0 years · open to freshers", 100),
            (0.0, 0.0, "Fresher · open to freshers", 100),
        ]
        for have, need, label, bar in cases:
            with self.subTest(have=have, need=need):
                breakdown = self.breakdown(
                    experience={
                        "candidate_years": have,
                        "required_years": need,
                        "technical": None,
                    }
                )
                card = ai_insights.score_insight(self.make_score(breakdown))[
                    "experience"
                ]
                self.assertEqual(card["relevant_label"], label)
                self.assertEqual(card["relevant"]["dash"], bar)
                self.assertIsNone(card["technical"])


class InsightPanelViewTests(BreakdownTestCase):
    def setUp(self):
        super().setUp()
        self.user = HorillaUser.objects.create_superuser(
            username="insightuser", email="insightuser@example.com", password="Pass123!"
        )
        Employee.objects.create(
            employee_user_id=self.user,
            employee_first_name="Insight",
            employee_last_name="Tester",
            email="insightuser@example.com",
        )
        self.client = Client()
        self.client.login(username="insightuser", password="Pass123!")
        self.candidate = self.make_candidate()

    def tearDown(self):
        from horilla.horilla_middlewares import _thread_locals

        _thread_locals.request = None
        super().tearDown()

    def score_panel(self):
        resp = self.client.get(
            reverse("candidate-ai-score-status", args=[self.candidate.id]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def match_panel(self):
        resp = self.client.get(
            reverse("candidate-job-suggestion-status", args=[self.candidate.id]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    # AI Score panel

    def test_full_breakdown(self):
        self.add_job_skills("Python", "Django", "Kubernetes")
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        html = self.score_panel()
        for text in (
            "Re-score with AI",
            "Skills Match",
            "Education Match",
            "Job Fit (Keyword Match)",
            "2 of 3 job skills in resume",
            "Experience Match",
            "5.0 / 3+ years",
            "Technical Experience",
            "Matched Skills",
            "Key Insights",
            "Five years of Python/Django backend work",
            "Show concerns (2)",
            "No team leadership shown",
            "Job skills not found in the resume",
            "Kubernetes",
            "Strong backend match.",
        ):
            self.assertIn(text, html)
        self.assertNotIn("Previous attempts", html)

    def test_breakdown_saved_before_missing_source_keeps_the_old_label(self):
        # Its missing skills are the AI's own list, not a resume-text check.
        CandidateAIScore.objects.create(
            candidate=self.candidate,
            scored_against=self.recruitment,
            status="scored",
            score=70,
            breakdown={
                "version": 1,
                "sub_scores": {},
                "keyword_source": "job_skills",
                "job_skill_count": 3,
                "matched_skills": ["Python"],
                "missing_skills": ["Kubernetes"],
                "experience": {},
                "strengths": [],
                "concerns": [],
            },
        )
        html = self.score_panel()
        self.assertIn("Missing skills", html)
        self.assertNotIn("Job skills not found in the resume", html)

    def test_history_after_rescoring(self):
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        self.assertIn("Previous attempts", self.score_panel())

    def test_ai_text_is_escaped(self):
        hostile = {**FULL_LLM_RESULT, "strengths": ["<script>alert(1)</script>"]}
        self.score(hostile, candidate=self.candidate)
        html = self.score_panel()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_low_confidence_banner(self):
        claimed = {
            **FULL_LLM_RESULT,
            "score": 95,
            "sub_scores": {"skills": 40, "experience": 40, "education": 40},
        }
        self.score(claimed, candidate=self.candidate)
        self.assertIn("agree with the overall score", self.score_panel())

    def test_score_saved_before_breakdowns(self):
        CandidateAIScore.objects.create(
            candidate=self.candidate,
            status="scored",
            score=70,
            key_points=["Old point"],
        )
        html = self.score_panel()
        self.assertIn("Old point", html)
        self.assertIn("Re-score with AI to see skills, experience and education", html)
        self.assertNotIn("Skills Match", html)

    def test_failed_attempt(self):
        CandidateAIScore.objects.create(
            candidate=self.candidate, status="error", error_message="connection refused"
        )
        self.assertIn("connection refused", self.score_panel())

    def test_not_scored_yet(self):
        html = self.score_panel()
        self.assertIn("Not scored yet.", html)
        self.assertIn("Score with AI", html)

    # Score insights, shown under AI Job Match

    INSIGHTS_TAG = '<div id="aiScoreInsights" class="aii" hx-swap-oob="true">'

    def split_score_panel(self):
        """The score panel's own part, and the insights it swaps in out of band."""
        html = self.score_panel()
        panel, insights = html.split(self.INSIGHTS_TAG)
        return panel, insights.split('<div id="reloadMessages"')[0]

    def test_tab_keeps_room_for_the_insights_under_job_match(self):
        resp = self.client.get(
            f"/candidateprofileview-AI Insights/{self.candidate.id}/",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('<div id="aiScoreInsights"></div>', html)
        self.assertLess(
            html.index('id="jobSuggestionStatus"'), html.index('id="aiScoreInsights"')
        )

    def test_key_insights_and_concerns_move_to_the_job_match_column(self):
        self.add_job_skills("Python", "Django", "Kubernetes")
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        panel, insights = self.split_score_panel()
        for text in ("Skills Match", "Experience Match", "Matched Skills"):
            self.assertIn(text, panel)
        for text in (
            "AI Score Insights",
            "Key Insights",
            "Five years of Python/Django backend work",
            "Show concerns (2)",
            "No team leadership shown",
            "Kubernetes",
            "Strong backend match.",
        ):
            self.assertIn(text, insights)
            self.assertNotIn(text, panel)
        # Opening "Show concerns" must not reload the block.
        self.assertNotIn("hx-get", insights)

    def test_score_saved_before_breakdowns_shows_its_points_under_job_match(self):
        CandidateAIScore.objects.create(
            candidate=self.candidate, status="scored", score=70, key_points=["Old point"]
        )
        panel, insights = self.split_score_panel()
        self.assertIn("Old point", insights)
        self.assertNotIn("Old point", panel)

    def test_no_insights_without_a_score(self):
        CandidateAIScore.objects.create(
            candidate=self.candidate, status="error", error_message="connection refused"
        )
        panel, insights = self.split_score_panel()
        self.assertIn("connection refused", panel)
        self.assertNotIn("AI Score Insights", insights)
        CandidateAIScore.objects.all().delete()
        self.assertNotIn("AI Score Insights", self.split_score_panel()[1])

    def test_rescoring_refreshes_the_insights_too(self):
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        with patch("recruitment.views.ai_scoring.threading.Thread"):
            resp = self.client.post(
                reverse("candidate-ai-score-trigger", args=[self.candidate.id]),
                HTTP_HX_REQUEST="true",
            )
        self.assertIn(self.INSIGHTS_TAG, resp.content.decode())

    # AI Job Match panel

    def suggestion(self, **fields):
        return CandidateJobSuggestion.objects.create(
            candidate=self.candidate, current_recruitment=self.recruitment, **fields
        )

    def other_job(self):
        # A job opening needs its own position: (position, start date) is unique.
        position = JobPosition.objects.create(
            job_position="Data Engineer", department_id=self.department
        )
        return Recruitment.objects.create(
            title="Data Engineer",
            closed=False,
            is_active=True,
            company_id=self.company,
            job_position_id=position,
        )

    def scored(self, score, job=None):
        CandidateAIScore.objects.create(
            candidate=self.candidate,
            scored_against=job or self.recruitment,
            status="scored",
            score=score,
        )
        self.candidate.latest_ai_score = score
        self.candidate.save()

    def test_not_checked_yet_shows_current_fit(self):
        self.scored(85)
        html = self.match_panel()
        self.assertIn("Job Fit for Current Position", html)
        self.assertIn("85%", html)
        self.assertIn("Not checked yet.", html)
        self.assertNotIn("Best Match", html)

    def test_unscored_candidate(self):
        self.assertIn("Score this candidate with AI", self.match_panel())

    def test_no_better_match(self):
        self.scored(85)
        self.suggestion(status="no_better_match")
        html = self.match_panel()
        self.assertIn("Best Match", html)
        self.assertIn("No better job match found", html)
        # the box names the job the others were compared with
        self.assertIn(
            "None of the other open jobs in this company fits this candidate"
            " better than Backend Engineer, based on skills",
            html,
        )
        # said once, in the box: no repeat of it above the job fit card
        self.assertNotIn("No stronger match found", html)

    def test_unscored_candidate_gets_no_best_match_badge(self):
        self.suggestion(status="no_better_match")
        html = self.match_panel()
        self.assertNotIn("Best Match", html)
        self.assertIn("No better job match found", html)

    def test_score_for_another_job_isnt_the_current_fit(self):
        # e.g. the candidate's job was changed in the edit form, which
        # doesn't re-score them
        self.scored(85, job=self.other_job())
        self.suggestion(status="no_better_match")
        html = self.match_panel()
        self.assertNotIn("85%", html)
        self.assertNotIn("Best Match", html)
        self.assertIn("The AI score is for another job", html)

    def test_newest_score_for_the_current_job_is_used(self):
        self.scored(60)
        self.scored(85, job=self.other_job())
        self.assertIn("60%", self.match_panel())

    def test_no_better_match_for_a_weak_fit(self):
        self.scored(40)
        self.suggestion(status="no_better_match")
        html = self.match_panel()
        self.assertNotIn("Best Match", html)
        self.assertIn("No better job match found", html)
        self.assertIn("better than Backend Engineer, but their fit for it is weak", html)

    def test_no_other_open_jobs(self):
        self.suggestion(status="no_better_match", error_message=NO_OTHER_JOBS_MESSAGE)
        html = self.match_panel()
        self.assertIn("No other open jobs", html)
        self.assertNotIn("No better job match found", html)
        self.assertNotIn("No other open jobs to compare against.", html)
        self.assertIn(
            "There are no other open jobs in this company to compare against", html
        )

    def test_stronger_match(self):
        other = self.other_job()
        self.suggestion(
            status="suggested",
            suggested_recruitment=other,
            current_score=55,
            suggested_score=82,
            reasoning="Pipeline work fits better.",
        )
        html = self.match_panel()
        self.assertIn("Stronger match found", html)
        self.assertIn("Data Engineer", html)
        self.assertIn("Move to suggested job", html)
        self.assertNotIn("Best Match", html)

    def test_moved_to_suggested_job(self):
        self.suggestion(
            status="suggested", suggested_recruitment=self.other_job(), acted_on=True
        )
        self.assertIn("Candidate was moved to Data Engineer", self.match_panel())

    def test_check_made_for_another_job_is_out_of_date(self):
        CandidateJobSuggestion.objects.create(
            candidate=self.candidate,
            current_recruitment=self.other_job(),
            status="no_better_match",
        )
        html = self.match_panel()
        self.assertIn("Last check is out of date", html)
        self.assertNotIn("Best Match", html)

    def test_failed_check(self):
        self.suggestion(status="error", error_message="model offline")
        self.assertIn("model offline", self.match_panel())

    # Refreshing

    def panel_tag(self, html, panel_id):
        return re.search(rf'<div\s+id="{panel_id}"[^>]*>', html).group(0)

    def test_finished_panels_dont_reload_on_a_click(self):
        # A div with hx-get and no trigger reloads on any click inside it,
        # which closed "Show concerns" as soon as it was opened.
        self.score(FULL_LLM_RESULT, candidate=self.candidate)
        self.scored(85)
        self.suggestion(status="no_better_match")
        for html, panel_id in (
            (self.score_panel(), "aiScoreStatus"),
            (self.match_panel(), "jobSuggestionStatus"),
        ):
            self.assertNotIn("hx-get", self.panel_tag(html, panel_id))
            self.assertNotIn("hx-trigger", self.panel_tag(html, panel_id))

    def test_running_panels_refresh_every_five_seconds(self):
        from recruitment.views import ai_scoring as score_views
        from recruitment.views import job_suggestion as match_views

        for views, panel, panel_id in (
            (score_views, self.score_panel, "aiScoreStatus"),
            (match_views, self.match_panel, "jobSuggestionStatus"),
        ):
            run_lock.claim(views._lock_name(self.candidate.id), 600)
            tag = self.panel_tag(panel(), panel_id)
            self.assertIn('hx-trigger="every 5s"', tag)
            self.assertIn('hx-swap="outerHTML"', tag)

    def test_a_restarted_match_check_stops_blocking_after_its_time_limit(self):
        from recruitment import ai_client
        from recruitment.tests.test_run_lock import lock_clock

        url = reverse("candidate-job-suggestion-trigger", args=[self.candidate.id])
        # The check's thread never runs, as when the server is restarted
        # mid-check, so it never frees its own "running" lock.
        with patch("recruitment.views.job_suggestion.threading.Thread"):
            self.client.post(url, HTTP_HX_REQUEST="true")

        limit = ai_client.run_time_limit()
        with lock_clock(limit - 30):
            tag = self.panel_tag(self.match_panel(), "jobSuggestionStatus")
        self.assertIn('hx-trigger="every 5s"', tag)  # still running

        with lock_clock(limit + 1):
            tag = self.panel_tag(self.match_panel(), "jobSuggestionStatus")
            self.assertNotIn("hx-trigger", tag)  # no longer shown as running
            with patch("recruitment.views.job_suggestion.threading.Thread") as thread:
                self.client.post(url, HTTP_HX_REQUEST="true")
        thread.return_value.start.assert_called_once()

    def test_move_to_suggested_job_fills_the_modal(self):
        self.suggestion(
            status="suggested",
            suggested_recruitment=self.other_job(),
            current_score=55,
            suggested_score=82,
        )
        html = self.match_panel()
        button = re.search(r"<button[^>]*genericModalBody[^>]*>", html).group(0)
        self.assertIn('hx-swap="innerHTML"', button)
