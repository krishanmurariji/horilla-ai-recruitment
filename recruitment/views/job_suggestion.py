"""
recruitment/views/job_suggestion.py

Views for the AI job match suggestion card on the AI Score tab: the
manual "Check for a better fit" trigger and its self-refreshing status
fragment. Applying a suggestion (moving the candidate to the suggested
job) is handled by the shared recruitment.cbv.pipeline.CandidateMovePipelineFormView
modal - see the "Move to suggested job" button in job_suggestion_status.html.
"""

import threading

from django.contrib import messages
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _

from horilla.background_utils import with_db_cleanup
from horilla.decorators import login_required, permission_required
from horilla.http.response import HorillaRedirect
from recruitment import ai_client, run_lock
from recruitment.ai_insights import job_fit
from recruitment.models import Candidate, CandidateAIScore, CandidateJobSuggestion


def _lock_name(candidate_id):
    return f"job_match:{candidate_id}"


@with_db_cleanup
def _run_suggestion_in_background(candidate_id, token):
    from recruitment.ai_job_match import suggest_job_match

    try:
        candidate = Candidate.objects.filter(pk=candidate_id).first()
        if candidate:
            suggest_job_match(candidate)
    except Exception:
        from horilla.config import logger

        logger.exception(
            "Job match suggestion failed for candidate %s", candidate_id
        )
    finally:
        run_lock.release(_lock_name(candidate_id), token)


def _suggestion_status_context(candidate_id):
    latest = (
        CandidateJobSuggestion.objects.filter(candidate_id=candidate_id)
        .select_related("current_recruitment", "suggested_recruitment")
        .first()
    )
    candidate = (
        Candidate.objects.filter(pk=candidate_id)
        .select_related("recruitment_id")
        .first()
    )
    current_score = None
    if candidate is not None and candidate.recruitment_id_id:
        current_score = (
            CandidateAIScore.objects.filter(
                candidate_id=candidate_id,
                status="scored",
                scored_against_id=candidate.recruitment_id_id,
            )
            .values_list("score", flat=True)
            .first()
        )
    return {
        "running": run_lock.is_running(_lock_name(candidate_id)),
        "latest": latest,
        "fit": job_fit(candidate, latest, current_score),
        "candidate_id": candidate_id,
    }


@login_required
@permission_required("recruitment.add_candidatejobsuggestion")
def trigger_candidate_job_suggestion(request, pk):
    """
    Starts (or re-runs) the job match check for one candidate in the
    background, unless a check for this same candidate is already running.
    """
    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        messages.error(request, _("Candidate not found"))
        return HorillaRedirect(request)

    # One AI call per check; the lock expires in case the run is killed.
    token = run_lock.claim(_lock_name(pk), ai_client.run_time_limit())
    if token is None:
        messages.info(request, _("Check is already running for this candidate."))
    else:
        threading.Thread(
            target=_run_suggestion_in_background, args=(pk, token), daemon=True
        ).start()
        messages.success(request, _("Checking for a better job match."))
    return render(
        request,
        "candidate/job_suggestion_status.html",
        _suggestion_status_context(pk),
    )


@login_required
@permission_required("recruitment.view_candidatejobsuggestion")
def candidate_job_suggestion_status(request, pk):
    """
    htmx-polled fragment showing whether the check is running and the
    latest result - self-refreshes every few seconds.
    """
    return render(
        request,
        "candidate/job_suggestion_status.html",
        _suggestion_status_context(pk),
    )
