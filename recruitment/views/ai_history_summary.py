"""
recruitment/views/ai_history_summary.py

Views for the AI overview on the candidate History tab: the Analyze /
Re-analyze trigger and its status fragment, which refreshes itself while
the AI is working. Mirrors recruitment/views/ai_scoring.py.
"""

import threading

from django.contrib import messages
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _

from horilla.background_utils import with_db_cleanup
from horilla.config import logger
from horilla.decorators import login_required
from horilla.http.response import HorillaRedirect
from recruitment import ai_client, run_lock
from recruitment.decorators import manager_can_enter
from recruitment.models import Candidate, CandidateHistorySummary


def _lock_name(candidate_id):
    return f"history_summary:{candidate_id}"


@with_db_cleanup
def _run_summary_in_background(candidate_id, token):
    from recruitment.ai_history_summary import summarize_candidate_history

    try:
        candidate = Candidate.objects.filter(pk=candidate_id).first()
        if candidate:
            summarize_candidate_history(candidate)
    except Exception:
        logger.exception(
            "Manual AI history summary failed for candidate %s", candidate_id
        )
    finally:
        run_lock.release(_lock_name(candidate_id), token)


def _summary_status_context(candidate_id):
    summaries = CandidateHistorySummary.objects.filter(candidate_id=candidate_id)
    latest = summaries.first()
    # A failed Re-analyze keeps the last overview that worked on screen.
    last_good = None
    if latest and latest.status == "error":
        last_good = summaries.filter(status="summarized").exclude(summary="").first()
    return {
        "running": run_lock.is_running(_lock_name(candidate_id)),
        "latest": latest,
        "last_good": last_good,
        "candidate_id": candidate_id,
    }


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
def trigger_candidate_history_summary(request, pk):
    """
    Starts (or re-runs) an AI history summary for one candidate in the
    background, unless a run for this same candidate is already in
    progress.
    """
    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        messages.error(request, _("Candidate not found"))
        return HorillaRedirect(request)

    # One AI call per overview; the lock expires in case the run is killed.
    token = run_lock.claim(_lock_name(pk), ai_client.run_time_limit())
    if token is None:
        messages.info(request, _("The AI overview is already being written."))
    else:
        threading.Thread(
            target=_run_summary_in_background, args=(pk, token), daemon=True
        ).start()
        messages.success(request, _("AI overview started."))
    return render(
        request,
        "candidate/history_ai_summary_status.html",
        _summary_status_context(pk),
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
def candidate_history_summary_status(request, pk):
    """
    htmx-polled fragment showing whether summarization is running and
    the latest result - self-refreshes every few seconds.
    """
    return render(
        request,
        "candidate/history_ai_summary_status.html",
        _summary_status_context(pk),
    )
