"""
recruitment/tests/test_run_lock.py

The "is running" lock of a candidate's background AI jobs
(recruitment/run_lock.py): one run at a time, a lock left by a killed run
expires, simultaneous claims let exactly one run in, and a run that
outlived its lock leaves the next run's lock alone.
"""

import datetime
import threading
from contextlib import contextmanager
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, connections
from django.test import TestCase
from django.utils import timezone

from horilla.isolated_testcase import IsolatedTransactionTestCase
from recruitment import run_lock
from recruitment.models import AIRunLock


@contextmanager
def lock_clock(seconds_from_now):
    """Moves the lock's clock this many seconds ahead (only the lock's)."""
    later = timezone.now() + datetime.timedelta(seconds=seconds_from_now)
    with patch("recruitment.run_lock._now", return_value=later):
        yield


class RunLockTests(TestCase):
    def test_one_run_at_a_time(self):
        token = run_lock.claim("ai_score:1", 60)
        self.assertTrue(token)
        self.assertTrue(run_lock.is_running("ai_score:1"))
        self.assertIsNone(run_lock.claim("ai_score:1", 60))
        # other candidates and other features have their own locks
        self.assertTrue(run_lock.claim("ai_score:2", 60))
        self.assertTrue(run_lock.claim("job_match:1", 60))

        run_lock.release("ai_score:1", token)
        self.assertFalse(run_lock.is_running("ai_score:1"))
        self.assertTrue(run_lock.claim("ai_score:1", 60))

    def test_a_killed_runs_lock_expires(self):
        run_lock.claim("history_summary:1", 60)  # never released
        with lock_clock(59):
            self.assertTrue(run_lock.is_running("history_summary:1"))
            self.assertIsNone(run_lock.claim("history_summary:1", 60))
        with lock_clock(61):
            self.assertFalse(run_lock.is_running("history_summary:1"))
            self.assertTrue(run_lock.claim("history_summary:1", 60))

    def test_a_run_that_outlived_its_lock_leaves_the_next_runs_lock_alone(self):
        first = run_lock.claim("history_summary:1", 60)
        with lock_clock(61):
            second = run_lock.claim("history_summary:1", 60)
            self.assertTrue(second)
            run_lock.release("history_summary:1", first)  # the first run ends late
            self.assertTrue(run_lock.is_running("history_summary:1"))
            self.assertIsNone(run_lock.claim("history_summary:1", 60))
            run_lock.release("history_summary:1", second)
            self.assertFalse(run_lock.is_running("history_summary:1"))

    def test_each_feature_frees_only_its_own_lock(self):
        from recruitment.views import ai_history_summary, ai_scoring, job_suggestion

        for views, run, work in (
            (
                ai_history_summary,
                ai_history_summary._run_summary_in_background,
                "recruitment.ai_history_summary.reword_candidate_history",
            ),
            (
                ai_scoring,
                ai_scoring._run_score_in_background,
                "recruitment.ai_scoring.score_candidate",
            ),
            (
                job_suggestion,
                job_suggestion._run_suggestion_in_background,
                "recruitment.ai_job_match.suggest_job_match",
            ),
        ):
            with self.subTest(views.__name__):
                name = views._lock_name(7)
                stale = run_lock.claim(name, 60)
                with lock_clock(61):
                    current = run_lock.claim(name, 60)
                    with patch(work):
                        # __wrapped__: without the wrapper that closes the
                        # thread's DB connections, which a test can't have
                        run.__wrapped__(7, stale)
                        self.assertTrue(run_lock.is_running(name))
                        run.__wrapped__(7, current)
                        self.assertFalse(run_lock.is_running(name))


@skipUnless(connection.vendor == "postgresql", "needs concurrent connections")
class SimultaneousClaimTests(IsolatedTransactionTestCase):
    """Real threads, each on its own DB connection, claiming at the same instant."""

    def claim_at_once(self, name, count=20):
        barrier = threading.Barrier(count)
        tokens = []

        def claim():
            try:
                barrier.wait()
                tokens.append(run_lock.claim(name, 60))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=claim) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return [token for token in tokens if token]

    def test_one_of_many_simultaneous_claims_wins(self):
        self.assertEqual(len(self.claim_at_once("job_match:1")), 1)

    def test_one_wins_over_a_lock_a_killed_run_left_behind(self):
        AIRunLock.objects.create(
            name="history_summary:1",
            token="killed",
            expires_at=timezone.now() - datetime.timedelta(seconds=5),
        )
        self.assertEqual(len(self.claim_at_once("history_summary:1")), 1)
