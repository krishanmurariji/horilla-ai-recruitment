"""
The "Notes" tab on the candidate profile.

Internal, staff-only notes about a candidate - never shown on the candidate portal
(that is the Chat, a different feature). Every action re-checks the rules in
recruitment/access.py on the server; hiding a button is never the only guard.

Every action answers with the whole notes panel (validation problems too, as a banner,
because HTMX does not swap 4xx bodies) so the page always shows the true state.
"""

from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext_lazy as _

from horilla.decorators import hx_request_required, login_required
from horilla.post_only import post_only
from recruitment import access
from recruitment.forms import CandidateNoteForm
from recruitment.models import Candidate, CandidateNote, CandidateNoteFiles

PANEL = "cbv/candidates/profile_candidate_notes_tab.html"


def _deny():
    return HttpResponseForbidden(_("You are not allowed to do this."))


def _panel(request, candidate, draft="", error=None, editing=None):
    user = request.user
    notes = list(
        candidate.candidate_note.select_related("updated_by").prefetch_related("note_files")
    )
    for note in notes:
        note.user_can_edit = access.can_edit_candidate_note(user, note)
        note.user_can_delete = access.can_delete_candidate_note(user, note)
    return render(
        request,
        PANEL,
        {
            "candidate": candidate,
            "notes": notes,
            "draft": draft,
            "error": error,
            "editing": editing,
            "can_add": access.can_add_candidate_note(user, candidate),
            "max_files": CandidateNoteForm.MAX_FILES,
            "max_chars": CandidateNoteForm.MAX_LENGTH,
            "max_mb": CandidateNoteForm.MAX_FILE_MB,
        },
    )


def _first_error(form):
    for errors in form.errors.values():
        if errors:
            return errors[0]
    return _("Could not save the note.")


@login_required
def candidate_notes_tab(request, pk, **kwargs):
    """The Notes tab of the candidate profile."""
    candidate = get_object_or_404(Candidate, pk=pk)
    if not access.can_view_candidate_notes(request.user, candidate):
        return _deny()
    return _panel(request, candidate)


@post_only
@login_required
@hx_request_required
def candidate_note_create(request, pk):
    candidate = get_object_or_404(Candidate, pk=pk)
    if not (
        access.can_view_candidate_notes(request.user, candidate)
        and access.can_add_candidate_note(request.user, candidate)
    ):
        return _deny()
    form = CandidateNoteForm(request.POST, request.FILES)
    if not form.is_valid():
        return _panel(request, candidate, draft=request.POST.get("description", ""), error=_first_error(form))
    note, attachment_ids = form.save(commit=False)
    note.candidate_id = candidate
    note.updated_by = request.user.employee_get
    note.save()
    note.note_files.add(*attachment_ids)
    return _panel(request, candidate)


def _own_note(request, note_id):
    note = get_object_or_404(
        CandidateNote.objects.select_related("candidate_id"), pk=note_id
    )
    candidate = note.candidate_id
    if not access.can_view_candidate_notes(request.user, candidate):
        return None, None
    return note, candidate


@login_required
@hx_request_required
def candidate_note_edit(request, note_id):
    """GET shows the panel with that note open for editing; POST saves it."""
    note, candidate = _own_note(request, note_id)
    if note is None or not access.can_edit_candidate_note(request.user, note):
        return _deny()
    if request.method != "POST":
        return _panel(request, candidate, editing=note.pk)
    form = CandidateNoteForm(
        request.POST,
        request.FILES,
        instance=note,
        existing_files=note.note_files.count(),
    )
    if not form.is_valid():
        return _panel(
            request, candidate, draft=request.POST.get("description", ""), error=_first_error(form), editing=note.pk
        )
    note, attachment_ids = form.save(commit=False)
    note.modified_by = request.user
    note.save()
    note.note_files.add(*attachment_ids)
    return _panel(request, candidate)


@post_only
@login_required
@hx_request_required
def candidate_note_remove(request, note_id):
    note, candidate = _own_note(request, note_id)
    if note is None or not access.can_delete_candidate_note(request.user, note):
        return _deny()
    note.delete()
    return _panel(request, candidate)


@post_only
@login_required
@hx_request_required
def candidate_note_file_remove(request, file_id):
    """Removes one attachment; allowed to whoever may edit the note it belongs to."""
    attachment = get_object_or_404(CandidateNoteFiles, pk=file_id)
    note = attachment.candidatenote_set.select_related("candidate_id").first()
    if note is None:
        return _deny()
    candidate = note.candidate_id
    if not access.can_view_candidate_notes(request.user, candidate):
        return _deny()
    if not access.can_edit_candidate_note(request.user, note):
        return _deny()
    attachment.delete()
    return _panel(request, candidate)
