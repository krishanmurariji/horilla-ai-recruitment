"""
recruitment/tests/test_candidate_text_fields.py

The character rule for the application form's education and experience
rows (CANDIDATE_TEXT_FIELD_PATTERN in recruitment/forms.py, mirrored by
TEXT_FIELD_PATTERN in horilla_theme/templates/candidate/application_form.html).
Seen live: .NET developers couldn't apply with the job titles on their
resumes (".NET Developer", "Full Stack Developer (.NET + React)").
"""

from django.test import SimpleTestCase, TestCase

from recruitment.forms import CANDIDATE_TEXT_FIELD_PATTERN, CandidateExperienceFormSet


class CandidateTextFieldPatternTests(SimpleTestCase):
    def test_tech_titles_and_everyday_values_are_allowed(self):
        for value in (
            ".NET Developer",
            "Full Stack Developer (.NET + React)",
            "C# Developer",
            "C++ Engineer",
            "B.Tech",
            "Sr. Engineer - Backend/API",
            "O'Brien & Sons, Mohali",
        ):
            with self.subTest(value=value):
                self.assertIsNotNone(CANDIDATE_TEXT_FIELD_PATTERN.match(value))

    def test_stray_symbols_are_still_rejected(self):
        for value in (
            "..NET",
            ". Developer",
            "#1 Developer",
            "+Developer",
            "-Developer",
            "<b>Developer</b>",
            "Developer!",
            "Lead @ Acme",
            "Developer \U0001f600",
        ):
            with self.subTest(value=value):
                self.assertIsNone(CANDIDATE_TEXT_FIELD_PATTERN.match(value))


class ExperienceRowTests(TestCase):
    def experience_formset(self, designation):
        return CandidateExperienceFormSet(
            {
                "experience-TOTAL_FORMS": "1",
                "experience-INITIAL_FORMS": "0",
                "experience-MIN_NUM_FORMS": "0",
                "experience-MAX_NUM_FORMS": "1000",
                "experience-0-designation": designation,
                "experience-0-company_name": "Seasia Infotech",
                "experience-0-start_date": "2021-03-01",
                "experience-0-end_date": "2025-01-01",
            },
            prefix="experience",
        )

    def test_dot_net_job_title_is_accepted(self):
        formset = self.experience_formset(".NET Developer")
        self.assertTrue(formset.is_valid(), formset.errors)

    def test_job_title_with_markup_is_rejected(self):
        formset = self.experience_formset("<b>Developer</b>")
        self.assertFalse(formset.is_valid())
        self.assertIn("designation", formset.errors[0])
