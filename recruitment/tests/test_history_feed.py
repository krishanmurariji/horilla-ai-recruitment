"""
recruitment/tests/test_history_feed.py

The redesigned candidate History tab: the plain-language rows built from
the audit history (recruitment/history_feed.py), the tab itself with its
search and filter, and the AI's plain-language wording of each row that
Analyze / Re-analyze writes (recruitment/ai_history_summary.py). Only the
AI call is mocked.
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
from recruitment.history_feed import (
    DeletedRecord,
    _display,
    apply_wording,
    change_sentence,
    filter_options,
    history_rows,
)
from recruitment.models import Candidate, CandidateHistorySummary, Stage
from recruitment.tests.test_ai_scoring import AIScoringTestCase
from recruitment.tests.test_run_lock import lock_clock
from recruitment.views.ai_history_summary import RETRY_AFTER, _lock_name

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

    def stages(self, *names):
        return [
            Stage.objects.get_or_create(
                stage=name,
                recruitment_id=self.recruitment,
                defaults={"stage_type": "test"},
            )[0]
            for name in names
        ]

    def test_each_row_has_a_key_and_the_values_it_names(self):
        applied, screening = self.stages("Applied", "Screening")
        self.candidate.stage_id = applied
        self.candidate.save()
        self.candidate.stage_id = screening
        self.candidate.is_salary_negotiable = True
        self.candidate.save()
        rows = history_rows(self.candidate)
        created, _first, last = self.history()
        self.assertEqual(rows[0].key, f"{created.history_id}-created")
        move = [r for r in rows if r.sentence.startswith("Moved the candidate from")][0]
        self.assertEqual(move.key, f"{last.history_id}-stage_id")
        self.assertEqual(move.kept, ("Applied", "Screening"))
        flag = [r for r in rows if r.sentence.startswith("Marked the salary")][0]
        self.assertEqual(flag.kept, ())
        self.assertEqual(len({r.key for r in rows}), len(rows))

    def test_a_deleted_stage_is_not_a_value_to_keep(self):
        old, final = self.stages("Old round", "Final round")
        self.candidate.stage_id = old
        self.candidate.save()
        self.candidate.stage_id = final
        self.candidate.save()
        old.delete()
        row = history_rows(self.candidate)[-1]
        self.assertEqual(row.kept, ("Final round",))

    def test_rows_show_the_ai_wording_of_their_sentence(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        rows = apply_wording(
            history_rows(self.candidate),
            {'Set the city to "Chandigarh".': "Added Jane's city: Chandigarh."},
        )
        self.assertEqual(rows[0].text, "Created the candidate record for Jane Doe.")
        self.assertEqual(rows[0].plain, "")
        self.assertEqual(rows[1].text, "Added Jane's city: Chandigarh.")
        self.assertIn("added jane's city", rows[1].search_text)
        self.assertIn('set the city to "chandigarh"', rows[1].search_text)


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

    def status_rows(self):
        resp = self.client.get(
            reverse("candidate-history-summary-status", args=[self.candidate.id])
            + "?rows=1",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def reworded(self, **fields):
        return CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="summarized",
            plain_steps={
                "Created the candidate record for Jane Doe.": (
                    "Added Jane Doe as a new candidate."
                )
            },
            **fields,
        )

    def test_re_analyze_once_analyzed(self):
        self.reworded()
        self.assertIn("Re-analyze", self.tab())

    def tab_starting_runs(self):
        """The tab, and the Thread mock of any rewording it started."""
        with patch("recruitment.views.ai_history_summary.threading.Thread") as thread:
            html = self.tab()
        return html, thread

    def test_rows_show_the_ai_wording(self):
        self.reworded()
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        html, _thread = self.tab_starting_runs()
        text = re.search(
            r'<span class="ah-text"[^>]*>Added Jane Doe as a new candidate\.</span>',
            html,
        )
        self.assertIsNotNone(text, html)
        # The system's own wording is on hover; a row added since keeps it.
        self.assertIn(
            'title="As the system recorded it: Created the candidate record for '
            'Jane Doe."',
            text.group(0),
        )
        self.assertIn("Set the city to &quot;Chandigarh&quot;.", html)
        self.assertNotIn("AI overview", html)

    def test_an_older_overview_is_no_longer_shown(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate,
            status="summarized",
            summary="Jane applied on 1 Dec.",
            milestones=["Step one."],
        )
        html = self.tab() + self.status()
        for text in ("Jane applied on 1 Dec.", "Step one.", "AI overview"):
            self.assertNotIn(text, html)
        self.assertIn("Created the candidate record for Jane Doe.", html)
        self.assertNotIn("ah-note", self.status())

    def test_failed_rewording(self):
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="error", error_message="model offline"
        )
        html = self.status()
        self.assertIn("The steps could not be reworded in plain words.", html)
        self.assertIn("model offline", html)
        self.assertIn("Created the candidate record for Jane Doe.", self.tab())

    def test_a_failed_re_analyze_keeps_the_earlier_wording(self):
        good = self.reworded()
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
        self.assertIn(
            "The last rewording by AI failed, so the steps keep their earlier "
            "wording.",
            html,
        )
        self.assertIn("The AI service could not be reached.", html)
        self.assertIn("Added Jane Doe as a new candidate.", self.tab())

    def test_search_also_matches_the_row_as_shown(self):
        # Its date and time in the user's format, and its current wording.
        self.assertIn("row.textContent.toLowerCase()", self.tab())

    def test_finished_panel_doesnt_reload_on_a_click(self):
        self.reworded()
        html = self.status()
        tag = self.panel_tag(html)
        self.assertNotIn("hx-get", tag)
        self.assertNotIn("hx-trigger", tag)
        self.assertNotIn("ah-note", html)

    def test_the_tab_loads_the_panel_without_the_rows(self):
        self.reworded()
        self.assertNotIn('class="ah-text"', self.status())

    def test_a_finished_run_brings_the_rows_new_wording(self):
        self.reworded()
        created = self.candidate.history_set.get(history_type="+")
        html = self.status_rows()
        span = re.search(
            rf'<span class="ah-text" id="ahText{self.candidate.id}-'
            rf'{created.history_id}-created"[^>]*>([^<]*)</span>',
            html,
        )
        self.assertIsNotNone(span, html)
        self.assertIn('hx-swap-oob="true"', span.group(0))
        self.assertEqual(span.group(1), "Added Jane Doe as a new candidate.")
        # The tab's rows carry the same ids, for the swap to find them.
        self.assertIn(
            f'id="ahText{self.candidate.id}-{created.history_id}-created"', self.tab()
        )

    def test_running_panel_refreshes_and_button_waits(self):
        run_lock.claim(_lock_name(self.candidate.id), 600)
        html = self.status_rows()
        tag = self.panel_tag(html)
        self.assertIn('hx-trigger="every 5s"', tag)
        self.assertIn("?rows=1", tag)
        # No note while the AI works: the button's "Analyzing..." says so.
        self.assertNotIn("ah-note", html)
        self.assertNotIn("Rewording the steps", html)
        # The rows wait for the run to end.
        self.assertNotIn('class="ah-text"', html)
        button = re.search(r'<button[^>]*id="historyAnalyzeButton"[^>]*>', html).group(
            0
        )
        self.assertIn('hx-swap-oob="true"', button)
        self.assertIn("disabled", button)
        self.assertNotIn("hx-post", button)
        self.assertIn("Analyzing...", html)

    def test_analyze_starts_the_rewording(self):
        with patch("recruitment.views.ai_history_summary.threading.Thread") as thread:
            resp = self.client.post(
                reverse("candidate-history-summary-trigger", args=[self.candidate.id]),
                HTTP_HX_REQUEST="true",
            )
        self.assertEqual(resp.status_code, 200)
        thread.return_value.start.assert_called_once()
        html = resp.content.decode()
        # The panel polls for the run, with no note: the button shows it.
        self.assertIn('hx-trigger="every 5s"', self.panel_tag(html))
        self.assertNotIn("Rewording the steps", html)
        self.assertIn("Analyzing...", html)
        self.assertIn("Rewording the history in plain words.", html)

    def test_the_lock_lasts_for_every_ai_request_of_a_long_history(self):
        self.candidate.city = "Chandigarh"
        self.candidate.mobile = "9027117336"
        self.candidate.save()
        with patch.object(ai_history_summary, "BATCH_SIZE", 2), patch(
            "recruitment.views.ai_history_summary.threading.Thread"
        ):
            self.client.post(
                reverse("candidate-history-summary-trigger", args=[self.candidate.id]),
                HTTP_HX_REQUEST="true",
            )
        # Three rows, two to a request: longer than one request's time limit.
        with lock_clock(ai_client.run_time_limit(1) + 30):
            self.assertTrue(run_lock.is_running(_lock_name(self.candidate.id)))
        with lock_clock(ai_client.run_time_limit(2) + 1):
            self.assertFalse(run_lock.is_running(_lock_name(self.candidate.id)))

    def test_rows_added_since_are_reworded_when_the_tab_opens(self):
        self.reworded()
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        html, thread = self.tab_starting_runs()
        thread.return_value.start.assert_called_once()
        candidate_id, _token, new_only = thread.call_args.kwargs["args"]
        self.assertEqual((candidate_id, new_only), (self.candidate.id, True))
        self.assertTrue(run_lock.is_running(_lock_name(self.candidate.id)))
        # The tab's status panel polls for the run's wording, and the button
        # shows the run.
        status = self.status()
        self.assertIn('hx-trigger="every 5s"', self.panel_tag(status))
        self.assertIn("Analyzing...", status)
        self.assertIn('hx-trigger="load"', html)

    def test_no_rewording_on_its_own_before_the_first_analyze(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        _html, thread = self.tab_starting_runs()
        thread.assert_not_called()

    def test_no_rewording_when_every_row_has_its_wording(self):
        self.reworded()
        _html, thread = self.tab_starting_runs()
        thread.assert_not_called()

    def test_no_second_run_while_one_is_going(self):
        self.reworded()
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        run_lock.claim(_lock_name(self.candidate.id), 600)
        _html, thread = self.tab_starting_runs()
        thread.assert_not_called()

    def test_a_failed_rewording_is_tried_again_only_after_a_while(self):
        good = self.reworded()
        CandidateHistorySummary.objects.filter(pk=good.pk).update(
            created_at=timezone.now() - datetime.timedelta(hours=2)
        )
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        failed = CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="error", error_message="offline"
        )
        _html, thread = self.tab_starting_runs()
        thread.assert_not_called()

        CandidateHistorySummary.objects.filter(pk=failed.pk).update(
            created_at=timezone.now() - RETRY_AFTER - datetime.timedelta(minutes=1)
        )
        _html, thread = self.tab_starting_runs()
        thread.return_value.start.assert_called_once()

    def test_a_run_killed_by_a_restart_stops_blocking_after_its_time_limit(self):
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
        self.assertIn("Rewording the history in plain words.", resp.content.decode())


class RewordTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.candidate = self.make_candidate(name="BARUNDEV SHARMA")

    def run_reword(self, reply=lambda sentence: f"Plain: {sentence}"):
        """
        reply: the AI's wording of each line (a function of the line), a
        whole reply (a dict), or an error to raise.
        """
        prompts = []

        def fake_chat(prompt, **kwargs):
            prompts.append(prompt)
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, dict):
                return json.dumps(reply)
            lines = prompt.split("Lines:\n", 1)[1].splitlines()
            return json.dumps(
                {
                    number: reply(sentence)
                    for number, sentence in (line.split(". ", 1) for line in lines)
                }
            )

        with patch.object(ai_client, "chat", side_effect=fake_chat):
            result = ai_history_summary.reword_candidate_history(self.candidate)
        return result, prompts

    def test_each_row_is_reworded(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, prompts = self.run_reword(
            lambda sentence: {
                "Created the candidate record for BARUNDEV SHARMA.": (
                    '  "Added Barundev Sharma\n as a new candidate."  '
                ),
                'Set the city to "Chandigarh".': "Added Barundev's city, Chandigarh.",
            }[sentence]
        )
        self.assertEqual(result.status, "summarized")
        self.assertEqual(
            result.plain_steps,
            {
                "Created the candidate record for BARUNDEV SHARMA.": (
                    "Added Barundev Sharma as a new candidate."
                ),
                'Set the city to "Chandigarh".': "Added Barundev's city, Chandigarh.",
            },
        )
        self.assertEqual(result.summary, "")
        self.assertEqual(len(prompts), 1)
        self.assertIn("Barundev Sharma's history", prompts[0])
        self.assertIn("Call the candidate Barundev, never he or she.", prompts[0])
        self.assertIn('2. Set the city to "Chandigarh".', prompts[0])

    def test_the_reply_must_have_every_line(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        with patch.object(ai_client, "chat", return_value="{}") as chat:
            ai_history_summary.reword_candidate_history(self.candidate)
        schema = chat.call_args.kwargs["json_schema"]
        self.assertEqual(schema["required"], ["1", "2"])

    def test_a_wording_that_drops_a_stage_is_not_used(self):
        applied, screening = (
            Stage.objects.get_or_create(
                stage=name,
                recruitment_id=self.recruitment,
                defaults={"stage_type": "test"},
            )[0]
            for name in ("Applied", "Screening")
        )
        self.candidate.stage_id = applied
        self.candidate.save()
        self.candidate.stage_id = screening
        self.candidate.save()
        result, _prompts = self.run_reword(
            lambda sentence: (
                "Moved Barundev to the next round."
                if "Screening" in sentence
                else f"Plain: {sentence}"
            )
        )
        self.assertEqual(result.status, "summarized")
        # Stored as its own wording: the row keeps it, and it isn't sent again.
        dropped = 'Moved the candidate from "Applied" to "Screening".'
        self.assertEqual(result.plain_steps[dropped], dropped)
        self.assertEqual(
            result.plain_steps['Moved the candidate to "Applied".'],
            'Plain: Moved the candidate to "Applied".',
        )
        rows = history_rows(self.candidate)
        self.assertEqual(ai_history_summary.new_steps(rows, result.plain_steps), {})
        apply_wording(rows, result.plain_steps)
        row = [r for r in rows if r.sentence == dropped][0]
        self.assertEqual((row.plain, row.text), ("", dropped))

    def test_a_line_the_ai_left_out_keeps_its_sentence(self):
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, _prompts = self.run_reword({"1": "Added Barundev as a new candidate."})
        self.assertEqual(result.status, "summarized")
        self.assertEqual(
            result.plain_steps['Set the city to "Chandigarh".'],
            'Set the city to "Chandigarh".',
        )

    def test_amounts_and_dates_may_be_written_the_everyday_way(self):
        self.candidate.current_salary = 25000
        self.candidate.joining_date = datetime.date(2026, 12, 20)
        self.candidate.save()
        result, _prompts = self.run_reword(
            lambda sentence: {
                'Set the current salary (per month) to "25000.00".': (
                    "Set Barundev's monthly salary to 25,000."
                ),
                'Set the joining date to "2026-12-20".': (
                    "Set Barundev's joining date to 20 December 2026."
                ),
            }.get(sentence, f"Plain: {sentence}")
        )
        self.assertEqual(
            result.plain_steps['Set the current salary (per month) to "25000.00".'],
            "Set Barundev's monthly salary to 25,000.",
        )
        self.assertEqual(
            result.plain_steps['Set the joining date to "2026-12-20".'],
            "Set Barundev's joining date to 20 December 2026.",
        )

    def test_a_sentence_that_repeats_is_sent_once(self):
        for hired in (True, False, True):
            self.candidate.hired = hired
            self.candidate.save()
        result, prompts = self.run_reword()
        self.assertEqual(prompts[0].count("Marked the candidate as hired."), 1)
        self.assertEqual(
            result.plain_steps["Marked the candidate as hired."],
            "Plain: Marked the candidate as hired.",
        )

    def test_a_long_history_goes_in_batches(self):
        self.candidate.city = "Chandigarh"
        self.candidate.mobile = "9027117336"
        self.candidate.save()
        with patch.object(ai_history_summary, "BATCH_SIZE", 2):
            self.assertEqual(ai_history_summary.ai_calls_needed(self.candidate), 2)
            result, prompts = self.run_reword()
        self.assertEqual(len(prompts), 2)
        self.assertEqual(len(result.plain_steps), 3)
        self.assertIn("1. Created the candidate record", prompts[0])
        self.assertNotIn(
            "Created the candidate record", prompts[1].split("Lines:\n", 1)[1]
        )

    def test_bookkeeping_changes_are_left_out_of_the_prompt(self):
        self.candidate.stage_type_at_rejection = "cancelled"
        self.candidate.canceled = True
        self.candidate.save()
        _result, prompts = self.run_reword()
        self.assertIn("Cancelled the candidate.", prompts[0])
        self.assertNotIn("stage type at rejection", prompts[0].lower())

    def test_a_reply_without_the_lines_is_an_error(self):
        result, _prompts = self.run_reword({"steps": ["a"]})
        self.assertEqual(result.status, "error")
        self.assertEqual(result.plain_steps, {})

    def test_ai_failure_is_an_error(self):
        result, _prompts = self.run_reword(ai_client.AIProviderError("offline"))
        self.assertEqual(result.status, "error")
        self.assertIn("offline", result.error_message)

    def test_an_unreachable_ai_is_reported_in_plain_words(self):
        cause = requests.ConnectionError(
            "HTTPConnectionPool(host='10.0.0.5', port=11434): Max retries exceeded"
        )
        error = ai_client.AIProviderError(str(cause))
        error.__cause__ = cause
        result, _prompts = self.run_reword(error)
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
        result, prompts = self.run_reword(
            lambda sentence: (
                "Moved Barundev from a stage that was later removed to the Final "
                "round stage."
                if "deleted" in sentence
                else f"Plain: {sentence}"
            )
        )
        self.assertIn('from a deleted stage to "Final round"', prompts[0])
        self.assertNotIn("(deleted)", prompts[0])
        self.assertIn(
            'Moved the candidate from a deleted stage to "Final round".',
            result.plain_steps,
        )

    def test_no_history(self):
        self.candidate.history_set.all().delete()
        result, prompts = self.run_reword()
        self.assertEqual(result.status, "no_history")
        self.assertEqual(prompts, [])

    def reworded(self, wording):
        good = CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="summarized", plain_steps=wording
        )
        CandidateHistorySummary.objects.filter(pk=good.pk).update(
            created_at=timezone.now() - datetime.timedelta(hours=1)
        )
        return good

    def run_new_steps(self, reply=lambda sentence: f"Plain: {sentence}"):
        prompts = []

        def fake_chat(prompt, **kwargs):
            prompts.append(prompt)
            if isinstance(reply, Exception):
                raise reply
            lines = prompt.split("Lines:\n", 1)[1].splitlines()
            return json.dumps(
                {
                    number: reply(sentence)
                    for number, sentence in (line.split(". ", 1) for line in lines)
                }
            )

        with patch.object(ai_client, "chat", side_effect=fake_chat):
            result = ai_history_summary.reword_new_steps(self.candidate)
        return result, prompts

    def test_only_rows_added_since_go_to_the_ai(self):
        created = "Created the candidate record for BARUNDEV SHARMA."
        self.reworded({created: "Added Barundev Sharma as a new candidate."})
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, prompts = self.run_new_steps()
        self.assertEqual(len(prompts), 1)
        self.assertEqual(
            prompts[0].split("Lines:\n", 1)[1], '1. Set the city to "Chandigarh".'
        )
        self.assertEqual(result.status, "summarized")
        self.assertEqual(
            result.plain_steps,
            {
                created: "Added Barundev Sharma as a new candidate.",
                'Set the city to "Chandigarh".': (
                    'Plain: Set the city to "Chandigarh".'
                ),
            },
        )
        self.assertEqual(
            ai_history_summary.current_wording(self.candidate.id), result.plain_steps
        )

    def test_wording_of_sentences_no_longer_in_the_history_is_let_go(self):
        self.reworded(
            {
                "Created the candidate record for BARUNDEV SHARMA.": "Added him.",
                "Set the city to nowhere.": "Gone.",
            }
        )
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, _prompts = self.run_new_steps()
        self.assertNotIn("Set the city to nowhere.", result.plain_steps)

    def test_nothing_new_makes_no_call(self):
        self.reworded({"Created the candidate record for BARUNDEV SHARMA.": "Added."})
        result, prompts = self.run_new_steps()
        self.assertIsNone(result)
        self.assertEqual(prompts, [])

    def test_never_reworded_makes_no_call(self):
        # Analyze does the first rewording of all the rows.
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, prompts = self.run_new_steps()
        self.assertIsNone(result)
        self.assertEqual(prompts, [])

    def test_a_failed_rewording_of_new_rows_is_recorded(self):
        self.reworded({"Created the candidate record for BARUNDEV SHARMA.": "Added."})
        self.candidate.city = "Chandigarh"
        self.candidate.save()
        result, _prompts = self.run_new_steps(ai_client.AIProviderError("offline"))
        self.assertEqual(result.status, "error")
        self.assertEqual(
            ai_history_summary.current_wording(self.candidate.id),
            {"Created the candidate record for BARUNDEV SHARMA.": "Added."},
        )

    def test_the_latest_wording_that_worked_is_used(self):
        self.assertEqual(ai_history_summary.current_wording(self.candidate.id), {})
        good = CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="summarized", plain_steps={"a": "b"}
        )
        CandidateHistorySummary.objects.filter(pk=good.pk).update(
            created_at=timezone.now() - datetime.timedelta(hours=1)
        )
        CandidateHistorySummary.objects.create(
            candidate=self.candidate, status="error", error_message="offline"
        )
        self.assertEqual(
            ai_history_summary.current_wording(self.candidate.id), {"a": "b"}
        )
