"""
The Pipeline list's Bulk Update (stage, hired date) saves each candidate on its own,
the way dragging the card on the board does. It used the generic form's
queryset.update(), which wrote no row in the candidate's history (read by the History
tab and its AI overview) and took a stage of any job.
"""

import datetime

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache as CACHE
from django.test import RequestFactory, override_settings
from simple_history.models import HistoricalRecords

from horilla.horilla_middlewares import _thread_locals
from horilla.test_access_control import AccessTestCase, grant
from recruitment.cbv.pipeline import CandidateList
from recruitment.models import Candidate, Recruitment, Stage


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
)
class PipelineBulkUpdateTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.recruitment = Recruitment.objects.bulk_create([Recruitment(title="Dev hiring")])[0]
        other = Recruitment.objects.bulk_create([Recruitment(title="Sales hiring")])[0]
        self.new, self.interview = Stage.objects.bulk_create(
            [
                Stage(recruitment_id=self.recruitment, stage="New", stage_type="initial", sequence=1),
                Stage(recruitment_id=self.recruitment, stage="Interview", stage_type="interview", sequence=2),
            ]
        )
        self.foreign_stage = Stage.objects.bulk_create(
            [Stage(recruitment_id=other, stage="Other", stage_type="initial", sequence=1)]
        )[0]
        self.asha, self.ravi = Candidate.objects.bulk_create(
            [
                Candidate(name="Asha", email="asha@example.com", recruitment_id=self.recruitment, stage_id=self.new),
                Candidate(name="Ravi", email="ravi@example.com", recruitment_id=self.recruitment, stage_id=self.new),
            ]
        )

    def bulk(self, user, ids, **data):
        """Submit the Bulk Update of the list of the "New" stage, as the page does."""
        request = RequestFactory().post("/", {"instance_ids": str(ids), **data})
        request.user = get_user_model().objects.get(pk=user.pk)  # with fresh permissions
        request.session = SessionStore()
        request.session.save()  # a real visitor's session has a key; the page's menus need it
        self.session_key = request.session.session_key
        # the pipeline page caches its candidates for the session; its stage lists need it
        CACHE.set(self.session_key + "pipeline", {"candidates": Candidate.objects.all()})
        request._messages = FallbackStorage(request)
        previous = getattr(_thread_locals, "request", None)
        _thread_locals.request = request
        HistoricalRecords.context.request = request  # what HistoryRequestMiddleware does
        try:
            view = CandidateList(kwargs={"stage_id": self.new.pk, "rec_id": self.recruitment.pk})
            view.queryset = Candidate.objects.filter(stage_id=self.new)  # the list it was opened from
            view.post_bulk_path = "post-bulk-update-test/"
            return view.handle_bulk_submission(request)
        finally:
            _thread_locals.request = previous
            del HistoricalRecords.context.request

    def stage_of(self, candidate):
        return Candidate.objects.get(pk=candidate.pk).stage_id_id

    def test_a_bulk_stage_change_is_in_each_candidates_history(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        response = self.bulk(self.hr_user, [self.asha.pk, self.ravi.pk], stage_id=self.interview.pk)
        self.assertNotIn(b"<form", response.content)  # saved: the modal closes, no form again
        for candidate in (self.asha, self.ravi):
            self.assertEqual(self.stage_of(candidate), self.interview.pk)
            rows = list(candidate.history_set.all())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].stage_id_id, self.interview.pk)
            self.assertEqual(rows[0].history_user_id, self.hr_user.pk)

    def test_the_lists_can_reload_after_a_bulk_stage_change(self):
        # the list reloads each stage's list after saving, and those read the
        # session's pipeline cache: clearing it made every one of them fail (500)
        grant(self.hr_user, "recruitment", "change_candidate")
        self.bulk(self.hr_user, [self.asha.pk], stage_id=self.interview.pk)
        self.assertIsNotNone(CACHE.get(self.session_key + "pipeline"))

    def test_a_bulk_stage_change_runs_the_pipelines_own_stage_change(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        hired = Stage.objects.bulk_create(
            [Stage(recruitment_id=self.recruitment, stage="Hired", stage_type="hired", sequence=3)]
        )[0]
        Candidate.objects.filter(pk=self.asha.pk).update(start_onboard=True)
        self.bulk(self.hr_user, [self.asha.pk], stage_id=hired.pk)
        asha = Candidate.objects.get(pk=self.asha.pk)
        self.assertEqual(asha.stage_id_id, hired.pk)
        self.assertTrue(asha.hired)
        self.assertFalse(asha.start_onboard)

    def test_the_hired_date_is_saved_with_the_stage_in_one_history_row(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        self.bulk(self.hr_user, [self.asha.pk], stage_id=self.interview.pk, hired_date="2026-12-01")
        rows = list(self.asha.history_set.all())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].stage_id_id, self.interview.pk)
        self.assertEqual(rows[0].hired_date, datetime.date(2026, 12, 1))

    def test_a_hired_date_alone_is_in_the_history_too(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        self.bulk(self.hr_user, [self.asha.pk], hired_date="2026-12-01")
        self.assertEqual(Candidate.objects.get(pk=self.asha.pk).hired_date, datetime.date(2026, 12, 1))
        self.assertEqual(self.stage_of(self.asha), self.new.pk)
        self.assertEqual(self.asha.history_set.first().hired_date, datetime.date(2026, 12, 1))

    def test_a_hired_date_alone_stays_in_a_longer_history(self):
        # Its save changes no field a form can edit, and the history's
        # clean-up of duplicate saves (run on every save) used to delete it.
        from recruitment.history_feed import history_rows

        grant(self.hr_user, "recruitment", "change_candidate")
        asha = Candidate.objects.get(pk=self.asha.pk)
        asha.mobile = "9000000001"
        asha.save()
        self.bulk(self.hr_user, [self.asha.pk], hired_date="2026-12-01")
        self.assertEqual(self.asha.history_set.count(), 2)
        sentences = [row.sentence for row in history_rows(asha)]
        self.assertIn('Set the hired date to "2026-12-01".', sentences)

    def test_a_stage_of_another_job_is_refused(self):
        grant(self.hr_user, "recruitment", "change_candidate")
        response = self.bulk(self.hr_user, [self.asha.pk], stage_id=self.foreign_stage.pk)
        self.assertIn(b"<form", response.content)  # the form again, with the error
        self.assertIn(b"Select a valid choice", response.content)
        self.assertEqual(self.stage_of(self.asha), self.new.pk)
        self.assertFalse(self.asha.history_set.exists())

    def test_a_candidate_the_user_may_not_move_refuses_the_whole_update(self):
        # a manager of the New stage only, and one of the two is in another stage
        self.new.stage_managers.add(self.mgr)
        Candidate.objects.filter(pk=self.ravi.pk).update(stage_id=self.interview)
        final = Stage.objects.bulk_create(
            [Stage(recruitment_id=self.recruitment, stage="Final", stage_type="interview", sequence=3)]
        )[0]
        response = self.bulk(self.mgr_user, [self.asha.pk, self.ravi.pk], stage_id=final.pk)
        self.assertIn(b"can not be changed here", response.content)
        self.assertEqual(self.stage_of(self.asha), self.new.pk)
        self.assertEqual(self.stage_of(self.ravi), self.interview.pk)
        self.assertFalse(self.asha.history_set.exists())

    def test_the_manager_of_the_stage_may_move_its_candidates(self):
        self.new.stage_managers.add(self.mgr)
        self.bulk(self.mgr_user, [self.asha.pk], stage_id=self.interview.pk)
        self.assertEqual(self.stage_of(self.asha), self.interview.pk)
        self.assertEqual(self.asha.history_set.first().history_user_id, self.mgr_user.pk)

    def test_someone_who_may_not_bulk_update_changes_nothing(self):
        response = self.bulk(self.stranger_user, [self.asha.pk], stage_id=self.interview.pk)
        self.assertEqual(response.content, b"You dont have permission")
        self.assertEqual(self.stage_of(self.asha), self.new.pk)
