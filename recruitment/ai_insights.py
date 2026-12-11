"""
recruitment/ai_insights.py

Turns a CandidateAIScore, and the candidate's latest AI job-match check,
into ready-to-draw values for the AI Insights tab on the candidate
profile (candidate/ai_score_status.html, candidate/job_suggestion_status.html):
SVG gauge and ring lengths, colours, labels and the experience card, so
the templates hold no arithmetic.

Gauges and rings are SVG paths drawn with pathLength="100", so a meter's
`dash` is simply its value out of 100.
"""

from django.utils.translation import gettext_lazy as _

from recruitment.ai_job_match import NO_OTHER_JOBS_MESSAGE

# Same bands as the score on the Candidates grid and Pipeline cards.
GOOD_FROM = 75
FAIR_FROM = 50

GOOD = "#22a06b"
FAIR = "#e8a317"
WEAK = "#d64545"
EMPTY = "#c3c8d0"
EDUCATION_ACCENT = "#3b82f6"
APPLIED_GREY = "#a0a6b1"

TOP_SKILLS = 5

RINGS = (
    ("skills", _("Skills Match"), GOOD),
    ("experience", _("Experience Match"), GOOD),
    ("education", _("Education Match"), EDUCATION_ACCENT),
    ("keyword_match", _("Job Fit (Keyword Match)"), GOOD),
)


def band_color(value, accent=GOOD):
    """`accent` for a good value, amber for a fair one, red for a weak one."""
    if value is None:
        return EMPTY
    if value >= GOOD_FROM:
        return accent
    if value >= FAIR_FROM:
        return FAIR
    return WEAK


def tone(value):
    """The band a value falls in, for CSS classes (aii-tone-good etc.)."""
    if value is None:
        return "none"
    if value >= GOOD_FROM:
        return "good"
    if value >= FAIR_FROM:
        return "fair"
    return "weak"


def meter(value, accent=GOOD, color=None):
    """One gauge, ring or bar: its value, band, colour and drawn length."""
    return {
        "value": value,
        "tone": tone(value),
        "color": color or band_color(value, accent),
        "dash": value or 0,
    }


def _format_years(years):
    return f"{years:.1f}"


def _experience_card(breakdown):
    sub_score = (breakdown.get("sub_scores") or {}).get("experience")
    experience = breakdown.get("experience") or {}
    candidate_years = experience.get("candidate_years")
    required_years = experience.get("required_years")

    if candidate_years is None:
        have = "—"
    elif candidate_years == 0:
        have = str(_("Fresher"))
    else:
        have = _format_years(candidate_years)

    if required_years is None:
        relevant_label = (
            have if candidate_years in (None, 0) else f"{have} {_('years')}"
        )
        relevant = None
    elif required_years == 0:
        relevant_label = (
            f"{have} {_('years')} · {_('open to freshers')}"
            if candidate_years
            else f"{have} · {_('open to freshers')}"
        )
        relevant = meter(100)
    else:
        relevant_label = f"{have} / {required_years:g}+ {_('years')}"
        percent = (
            min(100, round(100 * candidate_years / required_years))
            if candidate_years is not None
            else None
        )
        relevant = meter(percent)

    technical = experience.get("technical")
    return {
        "score": meter(sub_score),
        "relevant_label": relevant_label,
        "relevant": relevant,
        "technical": meter(technical) if technical is not None else None,
    }


def score_insight(score):
    """
    Display values for one scored CandidateAIScore, or None when the
    attempt didn't produce a score (no resume, parse failure, error).
    Scores saved before breakdowns existed get has_breakdown=False, and
    the template falls back to their plain key points.
    """
    if score is None or score.status != "scored":
        return None

    breakdown = score.breakdown or {}
    insight = {
        "gauge": meter(score.score),
        "has_breakdown": bool(breakdown.get("version")),
    }
    if not insight["has_breakdown"]:
        return insight

    sub_scores = breakdown.get("sub_scores") or {}
    rings = []
    for key, label, accent in RINGS:
        value = sub_scores.get(key)
        if value is not None:
            display = f"{value}%"
        elif key == "education":
            display = str(_("N/A"))
        else:
            display = "—"
        rings.append({"label": label, "display": display, **meter(value, accent)})

    matched = breakdown.get("matched_skills") or []
    job_skill_count = breakdown.get("job_skill_count") or 0
    if breakdown.get("keyword_source") == "job_skills" and job_skill_count:
        rings[3]["note"] = _("%(found)s of %(total)s job skills in resume") % {
            "found": len(matched),
            "total": job_skill_count,
        }

    concerns = breakdown.get("concerns") or []
    missing = breakdown.get("missing_skills") or []
    insight.update(
        {
            "rings": rings,
            "experience": _experience_card(breakdown),
            "top_skills": matched[:TOP_SKILLS],
            "other_skills": matched[TOP_SKILLS:],
            "job_skill_count": job_skill_count,
            "strengths": breakdown.get("strengths") or [],
            "concerns": concerns,
            "missing_skills": missing,
            # Breakdowns saved before missing skills came from the resume
            # text have no missing_source: their list is the AI's own.
            "missing_from_resume_text": (
                breakdown.get("missing_source") == "resume_text"
            ),
            "concern_count": len(concerns) + len(missing),
        }
    )
    return insight


def job_fit(candidate, latest, current_score):
    """
    Display values for the AI Job Match panel: how well the candidate fits
    the job they're in now and what the latest better-match check means
    for it. `current_score` is their newest AI score against that job
    (None if there isn't one) - not Candidate.latest_ai_score, which can
    still be a score against a job they've since left.
    """
    current_job = getattr(candidate, "recruitment_id", None)
    status = getattr(latest, "status", None)

    moved = bool(latest and status == "suggested" and latest.acted_on)
    # A check made while the candidate was in another job says nothing
    # about the job they're in now.
    stale = bool(
        latest
        and not moved
        and candidate is not None
        and latest.current_recruitment_id != candidate.recruitment_id_id
    )
    no_better = bool(latest and not stale and status == "no_better_match")
    return {
        "current": meter(current_score),
        "current_job": current_job,
        "moved": moved,
        "stale": stale,
        "best_match": no_better,
        # Nothing fits better, but that alone isn't praise: the badge needs
        # a known fit for this job that isn't weak.
        "best_match_badge": no_better and tone(current_score) in ("good", "fair"),
        "weak_fit": tone(current_score) == "weak",
        "scored_for_other_job": (
            current_score is None
            and getattr(candidate, "latest_ai_score", None) is not None
        ),
        "no_other_jobs": no_better and latest.error_message == NO_OTHER_JOBS_MESSAGE,
        "suggested": bool(
            latest and not stale and status == "suggested" and not latest.acted_on
        ),
        "applied_meter": (
            meter(latest.current_score, color=APPLIED_GREY) if latest else None
        ),
        "suggested_meter": (
            meter(latest.suggested_score) if latest and status == "suggested" else None
        ),
    }
