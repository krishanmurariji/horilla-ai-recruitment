"""
recruitment/views/ai_history_summary.py

Views for the AI's plain-language wording of the candidate History tab's
rows: the Analyze / Re-analyze trigger, the rewording of rows added since
that the History tab starts on its own (reword_new_rows_in_background),
and the status fragment, which refreshes itself while the AI is working
and then puts the new wording on the rows. Mirrors
recruitment/views/ai_scoring.py.
"""

import datetime
import threading

from django.contrib import messages
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from horilla.background_utils import with_db_cleanup
from horilla.config import logger
from horilla.decorators import login_required
from horilla.http.response import HorillaRedirect
from recruitment import ai_client, run_lock
from recruitment.ai_history_summary import (
    ai_calls_for,
    ai_calls_needed,
    current_wording,
    new_steps,
)
from recruitment.decorators import manager_can_enter
from recruitment.history_feed import apply_wording, history_rows
from recruitment.models import Candidate, CandidateHistorySummary


# After a failed rewording, opening the tab tries the new rows again only
# once this much time has passed, not on every visit.
RETRY_AFTER = datetime.timedelta(minutes=15)


def _lock_name(candidate_id):
    return f"history_summary:{candidate_id}"


@with_db_cleanup
def _run_summary_in_background(candidate_id, token, new_only=False):
    """new_only: reword only the rows added since the last rewording."""
    from recruitment.ai_history_summary import (
        reword_candidate_history,
        reword_new_steps,
    )

    try:
        candidate = Candidate.objects.filter(pk=candidate_id).first()
        if candidate:
            if new_only:
                reword_new_steps(candidate)
            else:
                reword_candidate_history(candidate)
    except Exception:
        logger.exception(
            "Manual AI history wording failed for candidate %s", candidate_id
        )
    finally:
        run_lock.release(_lock_name(candidate_id), token)


def _summary_status_context(candidate_id, refresh_rows=False):
    """
    refresh_rows: the response also brings the rows' wording, for once a
    run has ended (the tab drew the rows with the wording it had then).
    """
    latest = CandidateHistorySummary.objects.filter(candidate_id=candidate_id).first()
    running = run_lock.is_running(_lock_name(candidate_id))
    wording = current_wording(candidate_id)
    rows = []
    if refresh_rows and not running:
        candidate = Candidate.objects.filter(pk=candidate_id).first()
        if candidate:
            rows = apply_wording(history_rows(candidate), wording)
    return {
        "running": running,
        "latest": latest,
        # A failed Re-analyze leaves the rows with their earlier wording.
        "has_wording": bool(wording),
        "rows": rows,
        "candidate_id": candidate_id,
    }


def reword_new_rows_in_background(candidate, rows, wording):
    """
    Called by the History tab with its rows and their wording: once the
    history has been reworded, starts rewording the rows added since, if
    any. Not while a run is going, nor within RETRY_AFTER of a failed one.
    The tab's status panel then shows the run and brings the new wording.
    """
    missing = new_steps(rows, wording)
    if not missing:
        return
    latest = (
        CandidateHistorySummary.objects.filter(candidate_id=candidate.pk)
        .only("status", "created_at")
        .first()
    )
    if (
        latest
        and latest.status == "error"
        and latest.created_at > timezone.now() - RETRY_AFTER
    ):
        return
    token = run_lock.claim(
        _lock_name(candidate.pk), ai_client.run_time_limit(ai_calls_for(len(missing)))
    )
    if token is None:
        return
    threading.Thread(
        target=_run_summary_in_background,
        args=(candidate.pk, token, True),
        daemon=True,
    ).start()


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
def trigger_candidate_history_summary(request, pk):
    """
    Starts (or re-runs) the AI's plain-language wording of one candidate's
    History rows in the background, unless a run for this same candidate is
    already in progress.
    """
    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        messages.error(request, _("Candidate not found"))
        return HorillaRedirect(request)

    # One AI call per batch of rows; the lock expires in case the run is killed.
    token = run_lock.claim(
        _lock_name(pk), ai_client.run_time_limit(ai_calls_needed(candidate_obj))
    )
    if token is None:
        messages.info(request, _("The history is already being reworded."))
    else:
        threading.Thread(
            target=_run_summary_in_background, args=(pk, token), daemon=True
        ).start()
        messages.success(request, _("Rewording the history in plain words."))
    return render(
        request,
        "candidate/history_ai_summary_status.html",
        _summary_status_context(pk, refresh_rows=True),
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
def candidate_history_summary_status(request, pk):
    """
    htmx-polled fragment showing whether the rewording is running and how
    the latest run went - self-refreshes every few seconds, and brings the
    rows' new wording once the run it polled for has ended.
    """
    return render(
        request,
        "candidate/history_ai_summary_status.html",
        _summary_status_context(pk, refresh_rows=bool(request.GET.get("rows"))),
    )
