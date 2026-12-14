"""
recruitment/tests/test_history_feed.py

The redesigned candidate History tab: the plain-language rows built from
the audit history (recruitment/history_feed.py), the tab itself with its
search and filter, and the AI overview that Analyze / Re-analyze writes
(recruitment/ai_history_summary.py). Only the AI call is mocked.
"""

import datetime
import json
import re
from decimal import Decimal
from unittest.mock import patch

import requests
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from employee.models import Employee
from horilla_auth.models import HorillaUser
from recruitment import ai_client, ai_history_summary, run_lock
from recruitment.cbv.candidate_profile import CandidateProfileView
from recruitment.history_feed import (
    DeletedRecord,
    _display,
    change_sentence,
    filter_options,
    history_rows,
)
from recruitment.models import Candidate, CandidateHistorySummary, Stage
from recruitment.tests.test_ai_scoring import AIScoringTestCase
from recruitment.tests.test_run_lock import lock_clock
from recruitment.views.ai_history_summary import _lock_name

# The avatar of a user with no employee profile is a static file's URL; the
# hashed storage needs collectstatic output, which a test run doesn't have.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class ChangeSentenceTests(SimpleTestCase):
    def test_stage_moves(self):
        self.assertEqual(
            change_sentence(
                "stage_id", "Stage", "Applied - (.Net Dev)", "Screening - (.Net Dev)"
            ),
            'Moved the candidate from "Applied" to "Screening".',
        )
        self.assertEqual(
            change_sentence("stage_id", "Stage", None, "Applied - (.Net Dev)"),
            'Moved the candidate to "Applied".',
        )

    def test_a_deleted_stage_reads_as_words(self):
        # Only the stage's id is left once it is deleted.
        self.assertEqual(
            change_sentence(
                "stage_id", "Stage", DeletedRecord("stage_id"), "Interview - (Dev)"
            ),
            'Moved the candidate from a deleted stage to "Interview".',
        )
        self.assertEqual(
            change_sentence(
                "job_position_id",
                "Job Position",
                "Dev",
                DeletedRecord("job_position_id"),
            ),
            'Changed the job position from "Dev" to a deleted job position.',
        )

    def test_hiring_flags_read_as_words(self):
        self.assertEqual(
            change_sentence("hired", "Hired", False, True),
            "Marked the candidate as hired.",
        )
        self.assertEqual(
            change_sentence("hired", "Hired", True, False), "Removed the hired mark."
        )
        self.assertEqual(
            change_sentence("canceled", "Canceled", "False", "True"),
            "Cancelled the candidate.",
        )
        self.assertEqual(
            change_sentence("start_onboard", "Start Onboard", None, True),
            "Started onboarding.",
        )

    def test_other_yes_no_fields(self):
        self.assertEqual(
            change_sentence(
                "is_salary_negotiable", "Open to Salary Negotiation", False, True
            ),
            "Marked the salary as open to negotiation.",
        )
        self.assertEqual(
            change_sentence("some_flag", "Some Flag", True, False),
            'Turned off "some flag".',
        )

    def test_salary_goes_up_or_down(self):
        self.assertEqual(
            change_sentence(
                "current_salary",
                "Current Salary (per month)",
                Decimal("25000.00"),
                Decimal("35000.00"),
            ),
            'Increased the current salary (per month) from "25000.00" to "35000.00".',
        )
        self.assertEqual(
            change_sentence(
                "expected_salary", "Expected Salary", Decimal("50000"), Decimal("40000")
            ),
            'Decreased the expected salary from "50000" to "40000".',
        )

    def test_text_numbers_and_dates(self):
        self.assertEqual(
            change_sentence("address", "Address", "122", "#122, sec 46"),
            'Updated the address from "122" to "#122, sec 46".',
        )
        self.assertEqual(
            change_sentence(
                "available_to_join_days", "Available To Join (Days)", 45, 30
            ),
            'Changed the available to join (days) from "45" to "30".',
        )
        self.assertEqual(
            change_sentence(
                "dob",
                "Date of Birth",
                datetime.date(2002, 6, 11),
                datetime.date(2004, 2, 10),
            ),
            'Changed the date of birth from "2002-06-11" to "2004-02-10".',
        )

    def test_values_set_or_emptied(self):
        self.assertEqual(
            change_sentence("about", "About", "Name", ""),
            'Updated the About section from "Name" to an empty value.',
        )
        self.assertEqual(
            change_sentence("city", "City", None, "Chandigarh"),
            'Set the city to "Chandigarh".',
        )

    def test_files(self):
        self.assertEqual(
            change_sentence("resume", "Resume", "a.pdf", "b.pdf"),
            "Uploaded a new resume.",
        )
        self.assertEqual(
            change_sentence("resume", "Resume", "a.pdf", ""), "Removed the resume."
        )
        self.assertEqual(
            change_sentence("profile", "profile", "", "p.png"),
            "Updated the profile photo.",
        )

    def test_labels_are_lower_case_except_i_and_acronyms(self):
        self.assertEqual(
            change_sentence("job_love", "What I Love About My Job", "a", "b"),
            'Updated the "What I love about my job" answer from "a" to "b".',
        )
        self.assertEqual(
            change_sentence("x", "CTC Band", "A", "B"),
            'Updated the CTC band from "A" to "B".',
        )

    def test_odd_values_never_show_python_leftovers(self):
        for value in (None, "None", "", True, False, "True", "False", [], 0):
            for field in (
                "stage_id",
                "hired",
                "current_salary",
                "address",
                "dob",
                "resume",
            ):
                with self.subTest(field=field, value=value):
                    sentence = change_sentence(field, field, value, "x")
                    self.assertNotIn("None", sentence)
                    self.assertNotIn("True", sentence)
                    self.assertNotIn("False", sentence)

    def test_display_values(self):
        self.assertEqual(
            _display("Software Engineer - (Development)", "job_position_id"),
            "Software Engineer",
        )
        # Only linked stages and positions carry a suffix to drop.
        self.assertEqual(
            _display("Flat 2 (near mall)", "address"), "Flat 2 (near mall)"
        )
        self.assertEqual(_display("x" * 500), "x" * 139 + "…")
        self.assertEqual(_display("  two\n lines "), "two lines")


class HistoryRowsTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.candidate = self.make_candidate()

    def history(self):
        return list(self.candidate.history_set.order_by("history_date"))

    def test_creation_then_one_row_per_changed_field_oldest_first(self):
        self.candidate.address = "#122, sec 46"
        self.candidate.available_to_join_days = 30
        self.candidate.save()
        rows = history_rows(self.candidate)
        self.assertEqual(rows[0].sentence, "Created the candidate record for Jane Doe.")
        self.assertEqual(rows[0].kind, "created")
        self.assertEqual(
            sorted(row.sentence for row in rows[1:]),
            [
                'Set the address to "#122, sec 46".',
                'Set the available to join (days) to "30".',
            ],
        )
        self.assertEqual({row.kind for row in rows[1:]}, {"contact", "preference"})

    def test_a_change_shows_the_time_it_was_made(self):
        # The old timeline showed the time of the change before it.
        self.candidate.mobile = "9027117336"
        self.candidate.save()
        created, changed = self.history()
        rows = history_rows(self.candidate)
        self.assertEqual(rows[0].when, created.history_date)
        self.assertEqual(rows[1].when, changed.history_date)
        self.assertNotEqual(rows[1].when, created.history_date)

    def test_stage_move_uses_stage_names(self):
        applied, _ = Stage.objects.get_or_create(
            stage="Applied",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "applied"},
        )
        screening, _ = Stage.objects.get_or_create(
            stage="Screening",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "test"},
        )
        self.candidate.stage_id = applied
        self.candidate.save()
        self.candidate.stage_id = screening
        self.candidate.save()
        sentences = [row.sentence for row in history_rows(self.candidate)]
        self.assertIn('Moved the candidate from "Applied" to "Screening".', sentences)

    def test_a_deleted_stage_reads_as_a_deleted_stage(self):
        old, _ = Stage.objects.get_or_create(
            stage="Old round",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "screening"},
        )
        final, _ = Stage.objects.get_or_create(
            stage="Final round",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "interview"},
        )
        self.candidate.stage_id = old
        self.candidate.save()
        self.candidate.stage_id = final
        self.candidate.save()
        old.delete()
        sentences = [row.sentence for row in history_rows(self.candidate)]
        self.assertIn(
            'Moved the candidate from a deleted stage to "Final round".', sentences
        )
        self.assertFalse([s for s in sentences if "(deleted)" in s], sentences)

    def test_a_hired_date_set_on_its_own_has_a_row(self):
        # Only the pipeline's Bulk Update sets the hired date (no form can),
        # in a save that changes nothing else: that save used to be dropped
        # as a duplicate, and a hired date set with a stage move not shown.
        self.candidate.hired_date = datetime.date(2026, 12, 1)
        self.candidate.save()
        rows = history_rows(self.candidate)
        self.assertEqual(len(self.history()), 2)
        self.assertEqual(rows[-1].sentence, 'Set the hired date to "2026-12-01".')
        self.assertEqual(rows[-1].kind, "date")

    def test_search_matches_the_date(self):
        self.candidate.mobile = "9027117336"
        self.candidate.save()
        row = history_rows(self.candidate)[-1]
        when = timezone.localtime(row.when)
        for text in (
            when.strftime("%Y-%m-%d"),
            f"{when.day} {when:%B %Y}",
            f"{when:%b} {when.day}",
        ):
            self.assertIn(text.lower(), row.search_text)

    def test_bookkeeping_fields_get_no_row(self):
        self.candidate.sequence = 7
        self.candidate.save()
        self.assertEqual(len(history_rows(self.candidate)), 1)

    def test_change_without_a_user_is_ariel_bot(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        row = history_rows(self.candidate)[-1]
        self.assertEqual(row.who, "Ariel Bot")
        self.assertTrue(row.is_bot)

    def plain_user(self, **names):
        """A user with no employee profile."""
        return HorillaUser.objects.create_user(
            username="plainuser", password="Pass123!", **names
        )

    @override_settings(STORAGES=PLAIN_STATIC)
    def test_change_by_a_user_without_an_employee_profile_names_them(self):
        self.candidate._history_user = self.plain_user(
            first_name="Pat", last_name="Lee"
        )
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        row = history_rows(self.candidate)[-1]
        self.assertEqual(row.sentence, 'Set the city to "Chandigarh".')
        self.assertEqual(row.who, "Pat Lee")
        self.assertFalse(row.is_bot)
        self.assertTrue(row.avatar.endswith("images/ui/default_avatar.jpg"))

    def test_user_without_a_name_shows_by_username(self):
        self.candidate._history_user = self.plain_user()
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        row = history_rows(self.candidate)[-1]
        self.assertEqual((row.who, row.is_bot), ("plainuser", False))

    def test_record_created_by_a_user_without_an_employee_profile(self):
        candidate = Candidate(
            name="Sam Roe",
            email="sam@example.com",
            recruitment_id=self.recruitment,
            job_position_id=self.job_position,
        )
        candidate._history_user = self.plain_user(first_name="Pat", last_name="Lee")
        candidate.save()
        row = history_rows(candidate)[0]
        self.assertEqual(row.sentence, "Created the candidate record for Sam Roe.")
        self.assertEqual((row.who, row.is_bot), ("Pat Lee", False))

    def test_change_by_an_employee_shows_the_employee(self):
        user = self.plain_user(first_name="Login", last_name="Name")
        Employee.objects.create(
            employee_user_id=user,
            employee_first_name="Asha",
            employee_last_name="Verma",
            email="asha@example.com",
        )
        self.candidate._history_user = user
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        row = history_rows(self.candidate)[-1]
        self.assertEqual((row.who, row.is_bot), ("Asha Verma", False))

    def test_cancelling_gets_a_red_cross(self):
        self.candidate.canceled = True
        self.candidate.save()
        row = [
            r
            for r in history_rows(self.candidate)
            if r.sentence == "Cancelled the candidate."
        ][0]
        self.assertEqual((row.icon, row.tone), ("close-circle-outline", "red"))

    def test_filter_options(self):
        self.candidate.city = "Chandigarh"
        self.candidate.current_salary = 30000
        self.candidate.save()
        options = filter_options(history_rows(self.candidate))
        self.assertEqual(
            [(k["key"], k["count"]) for k in options["kinds"]],
            [("created", 1), ("contact", 1), ("salary", 1)],
        )
        self.assertEqual(options["people"], [{"name": "Ariel Bot", "count": 3}])


class HistoryTabViewTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.user = HorillaUser.objects.create_superuser(
            username="historyuser", email="historyuser@example.com", password="Pass123!"
        )
        Employee.objects.create(
            employee_user_id=self.user,
            employee_first_name="History",
            employee_last_name="Tester",
            email="historyuser@example.com",
        )
        self.client = Client()
        self.client.login(username="historyuser", password="Pass123!")
        self.candidate = self.make_candidate()
        # Profile tab URLs are registered when the profile view is first built.
        CandidateProfileView()

    def tearDown(self):
        from horilla.horilla_middlewares import _thread_locals

        _thread_locals.request = None
        super().tearDown()

    def tab(self):
        resp = self.client.get(
            f"/candidateprofileview-History/{self.candidate.id}/",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def status(self):
        resp = self.client.get(
            reverse("candidate-history-summary-status", args=[self.candidate.id]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def panel_tag(self, html):
        return re.search(r'<div\s+id="historyAiSummaryStatus"[^>]*>', html).group(0)

    def test_tab_shows_rows_search_and_filter(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        html = self.tab()
        for text in (
            "Activity History",
            "Search in history...",
            "Filter",
            "Type of change",
            "Made by",
            "Created the candidate record for Jane Doe.",
            "Set the city to &quot;Chandigarh&quot;.",
            'data-kind="contact"',
            'data-person="Ariel Bot"',
            "Analyze",
        ):
            self.assertIn(text, html)
        self.assertNotIn("Re-analyze", html)

    def test_change_by_a_user_without_an_employee_profile(self):
        # Used to be a server error: get_diff looked up the user's employee.
        self.candidate._history_user = HorillaUser.objects.create_user(
            username="plainuser", password="Pass123!", first_name="Pat", last_name="Lee"
        )
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        html = self.tab()
        self.assertIn("Set the city to &quot;Chandigarh&quot;.", html)
        self.assertIn('data-person="Pat Lee"', html)

    def test_ai_text_and_values_are_escaped(self):
        self.candidate.city = "<script>alert(1)</script>"
        self.candidate.save()
        html = self.tab()
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_re_analyze_once_an_overview_exists(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="summarized",
            summary="Applied and moved on.",
        )
        self.assertIn("Re-analyze", self.tab())

    def test_overview_is_shown(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="summarized",
            summary="Jane applied on 1 Dec.",
        )
        html = self.status()
        self.assertIn("AI overview", html)
        self.assertIn("Jane applied on 1 Dec.", html)

    def test_older_step_list_asks_for_a_re_analyze(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="summarized", milestones=["Step one."]
        )
        html = self.status()
        self.assertIn("Press Re-analyze for a short AI overview", html)
        self.assertNotIn("Step one.", html)

    def test_failed_overview(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="error", error_message="model offline"
        )
        self.assertIn("model offline", self.status())

    def test_a_failed_re_analyze_keeps_the_last_overview(self):
        good = CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="summarized",
            summary="Jane applied on 1 Dec.",
        )
        CandidateHistorySummary.objects.filter(pk=good.pk).update(
            created_at=timezone.now() - datetime.timedelta(hours=1)
        )
        CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="error",
            error_message=(
                "The AI service could not be reached. Please try again in a few "
                "minutes."
            ),
        )
        html = self.status()
        self.assertIn("Jane applied on 1 Dec.", html)
        self.assertIn(
            "The last Re-analyze failed, so this is the earlier overview.", html
        )
        self.assertIn("The AI service could not be reached.", html)
        self.assertNotIn("ah-overview--error", html)

    def test_the_analyzed_time_is_formatted_like_the_rows(self):
        # The rows' date and time spans are rewritten into each user's format.
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="summarized", summary="Done."
        )
        when = re.search(
            r'class="ah-overview__when">(.*?)</span>\s*</div>', self.status(), re.S
        )
        self.assertIn('class="dateformat_changer"', when.group(1))
        self.assertIn('class="timeformat_changer"', when.group(1))

    def test_search_also_matches_the_date_as_shown(self):
        self.assertIn('row.querySelector(".ah-when")', self.tab())

    def test_finished_panel_doesnt_reload_on_a_click(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="summarized", summary="Done."
        )
        tag = self.panel_tag(self.status())
        self.assertNotIn("hx-get", tag)
        self.assertNotIn("hx-trigger", tag)

    def test_running_panel_refreshes_and_button_waits(self):
        run_lock.claim(_lock_name(self.candidate.id), 600)
        html = self.status()
        self.assertIn('hx-trigger="every 5s"', self.panel_tag(html))
        button = re.search(r'<button[^>]*id="historyAnalyzeButton"[^>]*>', html).group(
            0
        )
        self.assertIn('hx-swap-oob="true"', button)
        self.assertIn("disabled", button)
        self.assertNotIn("hx-post", button)

    def test_analyze_starts_the_overview(self):
        with patch("recruitment.views.ai_history_summary.threading.Thread") as thread:
            resp = self.client.post(
                reverse("candidate-history-summary-trigger", args=[self.candidate.id]),
                HTTP_HX_REQUEST="true",
            )
        self.assertEqual(resp.status_code, 200)
        thread.return_value.start.assert_called_once()
        self.assertIn("Writing an AI overview", resp.content.decode())

    def test_an_overview_killed_by_a_restart_stops_blocking_after_its_time_limit(self):
        url = reverse("candidate-history-summary-trigger", args=[self.candidate.id])
        # The run's thread never runs, as when the server is restarted
        # mid-run, so it never frees its own "running" lock.
        with patch("recruitment.views.ai_history_summary.threading.Thread"):
            self.client.post(url, HTTP_HX_REQUEST="true")

        limit = ai_client.run_time_limit()
        with lock_clock(limit - 30):
            html = self.status()
        self.assertIn('hx-trigger="every 5s"', self.panel_tag(html))
        self.assertIn("Analyzing...", html)

        with lock_clock(limit + 1):
            html = self.status()
            self.assertNotIn("hx-trigger", self.panel_tag(html))
            self.assertNotIn("Analyzing...", html)
            with patch(
                "recruitment.views.ai_history_summary.threading.Thread"
            ) as thread:
                resp = self.client.post(url, HTTP_HX_REQUEST="true")
        thread.return_value.start.assert_called_once()
        self.assertIn("AI overview started.", resp.content.decode())


class OverviewTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.candidate = self.make_candidate(name="BARUNDEV SHARMA")

    def run_overview(self, reply):
        prompts = []

        def fake_chat(prompt, **kwargs):
            prompts.append(prompt)
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply)

        with patch.object(ai_client, "chat", side_effect=fake_chat):
            result = ai_history_summary.summarize_candidate_history(self.candidate)
        return result, prompts[0] if prompts else ""

    def test_overview_is_saved(self):
        result, prompt = self.run_overview(
            {"overview": "  Barundev applied.\n He waits.  "}
        )
        self.assertEqual(result.status, "summarized")
        self.assertEqual(result.summary, "Barundev applied. He waits.")
        self.assertEqual(result.milestones, [])
        self.assertIn("Barundev Sharma's", prompt)

    def test_bookkeeping_changes_are_left_out_of_the_prompt(self):
        self.candidate.stage_type_at_rejection = "cancelled"
        self.candidate.canceled = True
        self.candidate.save()
        _result, prompt = self.run_overview({"overview": "Cancelled."})
        self.assertIn("cancelled the candidate", prompt)
        self.assertNotIn("stage type at rejection", prompt)
        self.assertIn("Current state:", prompt)

    def test_missing_overview_is_an_error(self):
        result, _prompt = self.run_overview({"steps": ["a"]})
        self.assertEqual(result.status, "error")

    def test_ai_failure_is_an_error(self):
        result, _prompt = self.run_overview(ai_client.AIProviderError("offline"))
        self.assertEqual(result.status, "error")
        self.assertIn("offline", result.error_message)

    def test_an_unreachable_ai_is_reported_in_plain_words(self):
        cause = requests.ConnectionError(
            "HTTPConnectionPool(host='10.0.0.5', port=11434): Max retries exceeded"
        )
        error = ai_client.AIProviderError(str(cause))
        error.__cause__ = cause
        result, _prompt = self.run_overview(error)
        self.assertEqual(
            result.error_message,
            "The AI service could not be reached. Please try again in a few minutes.",
        )

    def test_a_deleted_stage_reaches_the_ai_as_words(self):
        old, _ = Stage.objects.get_or_create(
            stage="Old round",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "screening"},
        )
        final, _ = Stage.objects.get_or_create(
            stage="Final round",
            recruitment_id=self.recruitment,
            defaults={"stage_type": "interview"},
        )
        self.candidate.stage_id = old
        self.candidate.save()
        self.candidate.stage_id = final
        self.candidate.save()
        old.delete()
        _result, prompt = self.run_overview({"overview": "Moved."})
        self.assertIn("from a deleted stage to Final round", prompt)
        self.assertNotIn("(deleted)", prompt)

    def test_no_history(self):
        self.candidate.history_set.all().delete()
        result, prompt = self.run_overview({"overview": "x"})
        self.assertEqual(result.status, "no_history")
        self.assertEqual(prompt, "")
