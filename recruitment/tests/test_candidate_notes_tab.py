"""
Candidate profile "Notes" tab: internal, staff-only notes with per-candidate permissions.

Who may do what (see recruitment/access.py):
  view   - view_candidatenote, or a manager of THIS candidate's job / stage
  add    - add_candidatenote, or a manager of this candidate
  edit   - the author, or change_candidatenote
  delete - the author, or delete_candidatenote
"""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee
from recruitment.cbv import accessibility
from recruitment.models import Candidate, CandidateNote, Recruitment, Stage

HX = {"HTTP_HX_REQUEST": "true"}


def client_for(user):
    client = Client(raise_request_exception=bool(__import__("os").environ.get("CN_RAISE")))
    client.force_login(user)
    return client


PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)  # no collectstatic manifest needed to render pages in tests
class NotesBase(IsolatedTestCase):
    def setUp(self):
        company = Company.objects.create(company="CN Co", address="x", country="x", state="x", city="x", zip="00000")
        dept = Department.objects.create(department="Eng")
        job_a = JobPosition.objects.create(job_position="Job A", department_id=dept)
        job_b = JobPosition.objects.create(job_position="Job B", department_id=dept)
        self.rec_a = Recruitment.objects.create(title="Rec A", company_id=company, job_position_id=job_a)
        self.rec_a.open_positions.add(job_a)
        self.rec_b = Recruitment.objects.create(title="Rec B", company_id=company, job_position_id=job_b)
        self.rec_b.open_positions.add(job_b)
        self.cand_a = Candidate.objects.create(name="Cand A", email="ca@example.com", recruitment_id=self.rec_a, job_position_id=job_a)
        self.cand_b = Candidate.objects.create(name="Cand B", email="cb@example.com", recruitment_id=self.rec_b, job_position_id=job_b)

        self.hr_user, self.hr = make_employee("cn_hr")
        grant(self.hr_user, "recruitment", "view_candidate", "view_candidatenote", "add_candidatenote",
              "change_candidatenote", "delete_candidatenote")
        self.mgr_a_user, self.mgr_a = make_employee("cn_mgr_a")
        self.rec_a.recruitment_managers.add(self.mgr_a)
        self.mgr_b_user, self.mgr_b = make_employee("cn_mgr_b")
        self.rec_b.recruitment_managers.add(self.mgr_b)
        self.stage_mgr_user, self.stage_mgr = make_employee("cn_stage_mgr")
        stage = Stage.objects.filter(recruitment_id=self.rec_a).order_by("sequence").first()
        stage.stage_managers.add(self.stage_mgr)
        self.cand_a.stage_id = stage
        self.cand_a.save()
        self.viewer_user, _v = make_employee("cn_viewer")
        grant(self.viewer_user, "recruitment", "view_candidate", "view_candidatenote")
        self.plain_user, _p = make_employee("cn_plain")

    def make_note(self, author, text="hello", candidate=None):
        return CandidateNote.objects.create(candidate_id=candidate or self.cand_a, description=text, updated_by=author)

    def post(self, user, name, args, data=None):
        return client_for(user).post(reverse(name, args=args), data or {}, **HX)

    def get(self, user, name, args, hx=True):
        return client_for(user).get(reverse(name, args=args), **(HX if hx else {}))


class TabVisibility(NotesBase):
    def test_tab_registered_on_the_candidate_profile(self):
        from recruitment.cbv.candidate_profile import CandidateProfileView

        titles = [str(t["title"]) for t in CandidateProfileView.tabs]
        self.assertIn("Notes", titles)

    def accessible(self, user, candidate):
        class R:
            pass

        r = R()
        r.user = user
        return accessibility.candidate_notes_accessibility(r, candidate)

    def test_tab_shown_to_note_viewers_and_managers_of_this_candidate_only(self):
        self.assertTrue(self.accessible(self.hr_user, self.cand_a))
        self.assertTrue(self.accessible(self.viewer_user, self.cand_a))
        self.assertTrue(self.accessible(self.mgr_a_user, self.cand_a))
        self.assertTrue(self.accessible(self.stage_mgr_user, self.cand_a))
        self.assertFalse(self.accessible(self.mgr_b_user, self.cand_a))  # manager of another job
        self.assertFalse(self.accessible(self.plain_user, self.cand_a))
        self.assertTrue(self.accessible(self.mgr_b_user, self.cand_b))

    def test_tab_content_is_refused_to_the_wrong_people(self):
        self.assertEqual(self.get(self.mgr_a_user, "candidate-notes-tab", [self.cand_a.pk]).status_code, 200)
        self.assertEqual(self.get(self.mgr_b_user, "candidate-notes-tab", [self.cand_a.pk]).status_code, 403)
        self.assertEqual(self.get(self.plain_user, "candidate-notes-tab", [self.cand_a.pk]).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        r = Client().get(reverse("candidate-notes-tab", args=[self.cand_a.pk]), **HX)
        self.assertIn(r.status_code, (204, 302, 401, 403))
        self.assertNotIn(b"Internal notes", r.content)

    def test_missing_candidate_is_404_not_500(self):
        self.assertEqual(self.get(self.hr_user, "candidate-notes-tab", [99999999]).status_code, 404)

    def test_tab_lists_only_this_candidates_notes(self):
        self.make_note(self.hr, "visible-for-a")
        self.make_note(self.hr, "belongs-to-b", self.cand_b)
        body = self.get(self.hr_user, "candidate-notes-tab", [self.cand_a.pk]).content.decode()
        self.assertIn("visible-for-a", body)
        self.assertNotIn("belongs-to-b", body)

    def test_buttons_follow_the_permissions(self):
        mine = self.make_note(self.mgr_a, "mine")
        theirs = self.make_note(self.hr, "theirs")
        body = self.get(self.mgr_a_user, "candidate-notes-tab", [self.cand_a.pk]).content.decode()
        self.assertIn(reverse("candidate-notes-edit", args=[mine.pk]), body)
        self.assertNotIn(reverse("candidate-notes-edit", args=[theirs.pk]), body)
        self.assertNotIn(reverse("candidate-notes-remove", args=[theirs.pk]), body)
        # a read-only viewer sees notes but no add form
        body = self.get(self.viewer_user, "candidate-notes-tab", [self.cand_a.pk]).content.decode()
        self.assertIn("theirs", body)
        self.assertNotIn(reverse("candidate-notes-create", args=[self.cand_a.pk]), body)

    def test_note_text_is_escaped(self):
        self.make_note(self.hr, '<script>alert(1)</script>\nline two')
        body = self.get(self.hr_user, "candidate-notes-tab", [self.cand_a.pk]).content.decode()
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)
        self.assertIn("line two", body)


class AddNote(NotesBase):
    def add(self, user, data, cand=None):
        return self.post(user, "candidate-notes-create", [(cand or self.cand_a).pk], data)

    def test_a_manager_of_the_candidate_can_add(self):
        r = self.add(self.mgr_a_user, {"description": "  first note  "})
        self.assertEqual(r.status_code, 200)
        note = CandidateNote.objects.get()
        self.assertEqual(note.description, "first note")
        self.assertEqual(note.updated_by, self.mgr_a)
        self.assertEqual(note.candidate_id, self.cand_a)

    def test_the_permission_holder_can_add_to_any_candidate(self):
        self.add(self.hr_user, {"description": "x"}, self.cand_b)
        self.assertEqual(CandidateNote.objects.filter(candidate_id=self.cand_b).count(), 1)

    def test_nobody_else_can_add(self):
        for user, cand in ((self.mgr_b_user, self.cand_a), (self.plain_user, self.cand_a), (self.viewer_user, self.cand_a)):
            self.assertEqual(self.add(user, {"description": "x"}, cand).status_code, 403)
        self.assertEqual(CandidateNote.objects.count(), 0)

    def test_get_does_not_create(self):
        r = client_for(self.hr_user).get(reverse("candidate-notes-create", args=[self.cand_a.pk]), **HX)
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(CandidateNote.objects.count(), 0)

    def test_empty_blank_and_oversized_notes_are_refused_with_a_message(self):
        for text in ("", "   \n\t ", chr(0), "x" * 5001):
            r = self.add(self.hr_user, {"description": text})
            self.assertEqual(r.status_code, 200)
            self.assertIn("cn-error", r.content.decode())
        self.assertEqual(CandidateNote.objects.count(), 0)

    def test_nul_characters_are_refused_not_stored(self):
        r = self.add(self.hr_user, {"description": "ab" + chr(0) + "cd"})
        self.assertIn("cn-error", r.content.decode())
        self.assertEqual(CandidateNote.objects.count(), 0)

    def test_missing_candidate_is_404(self):
        self.assertEqual(self.post(self.hr_user, "candidate-notes-create", [99999999], {"description": "x"}).status_code, 404)

    def test_file_rules(self):
        ok = SimpleUploadedFile("cv.pdf", b"%PDF-1.4 hi")
        self.add(self.hr_user, {"description": "with file", "note_files": ok})
        self.assertEqual(CandidateNote.objects.get().note_files.count(), 1)
        CandidateNote.objects.all().delete()
        bad = SimpleUploadedFile("evil.exe", b"MZ")
        r = self.add(self.hr_user, {"description": "x", "note_files": bad})
        # an upstream upload guard may already answer 400 for executables; either way nothing is stored
        self.assertTrue(r.status_code == 400 or "not an allowed file type" in r.content.decode())
        big = SimpleUploadedFile("big.pdf", b"0" * (10 * 1024 * 1024 + 1))
        r = self.add(self.hr_user, {"description": "x", "note_files": big})
        self.assertTrue(r.status_code == 400 or "larger than" in r.content.decode())
        many = [SimpleUploadedFile(f"f{i}.txt", b"a") for i in range(6)]
        r = self.add(self.hr_user, {"description": "x", "note_files": many})
        self.assertIn("at most 5", r.content.decode())
        self.assertEqual(CandidateNote.objects.count(), 0)


class EditNote(NotesBase):
    def test_author_can_edit_own_note(self):
        note = self.make_note(self.mgr_a, "old")
        r = self.post(self.mgr_a_user, "candidate-notes-edit", [note.pk], {"description": "new"})
        self.assertEqual(r.status_code, 200)
        note.refresh_from_db()
        self.assertEqual(note.description, "new")

    def test_change_permission_can_edit_anyones(self):
        note = self.make_note(self.mgr_a, "old")
        self.post(self.hr_user, "candidate-notes-edit", [note.pk], {"description": "by hr"})
        note.refresh_from_db()
        self.assertEqual(note.description, "by hr")

    def test_a_colleague_manager_cannot_edit_someone_elses_note(self):
        note = self.make_note(self.hr, "keep me")
        for user in (self.mgr_a_user, self.viewer_user, self.plain_user, self.mgr_b_user):
            self.assertEqual(self.post(user, "candidate-notes-edit", [note.pk], {"description": "hacked"}).status_code, 403)
            self.assertEqual(self.get(user, "candidate-notes-edit", [note.pk]).status_code, 403)
        note.refresh_from_db()
        self.assertEqual(note.description, "keep me")

    def test_an_author_who_lost_access_to_the_candidate_cannot_edit(self):
        note = self.make_note(self.mgr_b, "old", self.cand_a)  # mgr_b manages another job
        self.assertEqual(self.post(self.mgr_b_user, "candidate-notes-edit", [note.pk], {"description": "x"}).status_code, 403)

    def test_empty_edit_keeps_the_old_text_and_shows_the_error(self):
        note = self.make_note(self.hr, "old")
        r = self.post(self.hr_user, "candidate-notes-edit", [note.pk], {"description": " "})
        self.assertIn("cn-error", r.content.decode())
        note.refresh_from_db()
        self.assertEqual(note.description, "old")

    def test_edit_form_opens_with_the_note_text(self):
        note = self.make_note(self.hr, "open me")
        r = self.get(self.hr_user, "candidate-notes-edit", [note.pk])
        self.assertContains(r, "open me")
        self.assertContains(r, reverse("candidate-notes-edit", args=[note.pk]))

    def test_missing_note_is_404(self):
        self.assertEqual(self.post(self.hr_user, "candidate-notes-edit", [99999999], {"description": "x"}).status_code, 404)


class DeleteNote(NotesBase):
    def test_author_deletes_own(self):
        note = self.make_note(self.mgr_a)
        self.assertEqual(self.post(self.mgr_a_user, "candidate-notes-remove", [note.pk]).status_code, 200)
        self.assertFalse(CandidateNote.objects.filter(pk=note.pk).exists())

    def test_delete_permission_deletes_anyones(self):
        note = self.make_note(self.mgr_a)
        self.post(self.hr_user, "candidate-notes-remove", [note.pk])
        self.assertFalse(CandidateNote.objects.filter(pk=note.pk).exists())

    def test_others_cannot_delete(self):
        note = self.make_note(self.hr)
        for user in (self.mgr_a_user, self.viewer_user, self.plain_user, self.mgr_b_user, self.stage_mgr_user):
            self.assertEqual(self.post(user, "candidate-notes-remove", [note.pk]).status_code, 403)
        self.assertTrue(CandidateNote.objects.filter(pk=note.pk).exists())

    def test_get_never_deletes(self):
        note = self.make_note(self.hr)
        r = client_for(self.hr_user).get(reverse("candidate-notes-remove", args=[note.pk]), **HX)
        self.assertNotEqual(r.status_code, 200)
        self.assertTrue(CandidateNote.objects.filter(pk=note.pk).exists())

    def test_missing_note_is_404(self):
        self.assertEqual(self.post(self.hr_user, "candidate-notes-remove", [99999999]).status_code, 404)


class Attachments(NotesBase):
    def note_with_file(self, author):
        note = self.make_note(author)
        self.post(author == self.hr and self.hr_user or self.mgr_a_user, "candidate-notes-edit", [note.pk],
                  {"description": "t", "note_files": SimpleUploadedFile("a.txt", b"hello")})
        note.refresh_from_db()
        self.assertEqual(note.note_files.count(), 1)
        return note

    def test_author_can_remove_an_attachment(self):
        note = self.note_with_file(self.mgr_a)
        f = note.note_files.get()
        self.assertEqual(self.post(self.mgr_a_user, "candidate-notes-file-remove", [f.pk]).status_code, 200)
        self.assertEqual(note.note_files.count(), 0)

    def test_others_cannot_remove_an_attachment(self):
        note = self.note_with_file(self.hr)
        f = note.note_files.get()
        for user in (self.mgr_a_user, self.viewer_user, self.plain_user, self.mgr_b_user):
            self.assertEqual(self.post(user, "candidate-notes-file-remove", [f.pk]).status_code, 403)
        self.assertEqual(note.note_files.count(), 1)

    def test_missing_attachment_is_404(self):
        self.assertEqual(self.post(self.hr_user, "candidate-notes-file-remove", [99999999]).status_code, 404)


class PipelineNotesAreHardenedToo(NotesBase):
    """The older pipeline Notes tab shares the same rules and no longer 500s on missing rows."""

    def test_view_requires_access_to_that_candidate(self):
        self.assertEqual(self.get(self.mgr_a_user, "view-candidate-notes", [self.cand_a.pk]).status_code, 200)
        self.assertEqual(self.get(self.mgr_b_user, "view-candidate-notes", [self.cand_a.pk]).status_code, 403)
        self.assertEqual(self.get(self.hr_user, "view-candidate-notes", [99999999]).status_code, 404)

    def test_add_and_delete_follow_the_same_rules(self):
        self.assertEqual(self.post(self.mgr_b_user, "add-candidate-note", [self.cand_a.pk], {"description": "x"}).status_code, 403)
        self.post(self.mgr_a_user, "add-candidate-note", [self.cand_a.pk], {"description": "from pipeline"})
        note = CandidateNote.objects.get()
        self.assertEqual(self.post(self.mgr_b_user, "candidate-note-delete", [note.pk]).status_code, 403)
        self.assertEqual(self.post(self.hr_user, "candidate-note-delete", [99999999]).status_code, 404)
        self.assertEqual(self.post(self.mgr_a_user, "candidate-note-delete", [note.pk]).status_code, 200)
        self.assertEqual(CandidateNote.objects.count(), 0)

    def test_notes_never_reach_the_candidate_portal_chat(self):
        self.make_note(self.hr, "internal-secret")
        from recruitment.models import StageNote

        self.assertFalse(StageNote.objects.filter(description__contains="internal-secret").exists())
