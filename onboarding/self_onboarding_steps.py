"""
onboarding/self_onboarding_steps.py

Single source of truth for the candidate self-onboarding wizard's step
order, labels, and URL names - used by every step's view (to build the
sidebar) and by the base template (to render it). Previously each of the
six step templates hard-coded its own copy of this list, so adding,
removing, or reordering a step meant editing markup in every file.

Bank Details was removed as a step (data collection moved to the
HR-facing Employee "Bank Info" tab, employee/forms.py). Education and
Experience - formerly two formsets sharing the "Personal Details" page -
are now their own steps.

Two steps are optional and show only for some candidates: Do's & Don'ts
(when HR wrote any) and Reporting Manager & Buddy (when at least one is
assigned). OnboardingPortal.count numbers only the steps everyone has;
an optional step is done once its own date on the portal is set.
"""

from django.utils.translation import gettext_lazy as _

from onboarding.portal_team import has_team


def _has_dos_donts(candidate):
    detail = getattr(candidate, "onboarding_detail", None)
    return bool(detail and (detail.dos or detail.donts))


STEPS = [
    {"key": "account", "label": _("Account Setup"), "url_name": "user-creation", "icon": "lock-closed-outline"},
    {"key": "profile", "label": _("Profile"), "url_name": "profile-view", "icon": "person-outline"},
    {"key": "roles", "label": _("Roles & Responsibility"), "url_name": "roles-responsibility", "icon": "document-text-outline"},
    {"key": "dos_donts", "label": _("Do's & Don'ts"), "url_name": "onboarding-dos-donts", "icon": "checkmark-circle-outline",
     "shown": _has_dos_donts, "done_field": "dos_donts_accepted_at"},
    {"key": "team", "label": _("Reporting Manager & Buddy"), "url_name": "onboarding-team", "icon": "people-outline",
     "shown": has_team, "done_field": "team_seen_at"},
    {"key": "documents", "label": _("Documents"), "url_name": "document-upload", "icon": "cloud-upload-outline"},
    {"key": "personal", "label": _("Personal Details"), "url_name": "employee-creation", "icon": "id-card-outline"},
    {"key": "education", "label": _("Education"), "url_name": "employee-education", "icon": "school-outline"},
    {"key": "experience", "label": _("Experience"), "url_name": "employee-experience", "icon": "briefcase-outline"},
]

STEP_KEYS = [step["key"] for step in STEPS]
# the steps every candidate has, in the order OnboardingPortal.count counts them
FIXED_KEYS = [step["key"] for step in STEPS if "shown" not in step]


def _is_done(portal, step):
    if "done_field" in step:
        return getattr(portal, step["done_field"]) is not None
    return FIXED_KEYS.index(step["key"]) < portal.count


def portal_steps(portal):
    """The steps this candidate has, in order, each with whether it is done."""
    candidate = portal.candidate_id
    return [
        {**step, "done": _is_done(portal, step)}
        for step in STEPS
        if "shown" not in step or step["shown"](candidate)
    ]


def is_step_shown(portal, key):
    return any(step["key"] == key for step in portal_steps(portal))


def next_step_url_name(portal, key):
    """URL name of the step this candidate has after `key`, or None if there is none."""
    position = STEP_KEYS.index(key)
    for step in portal_steps(portal):
        if STEP_KEYS.index(step["key"]) > position:
            return step["url_name"]
    return None


def pending_step_url_name(portal, key):
    """URL name of the first optional step before `key` that the candidate still has to do, or None."""
    position = STEP_KEYS.index(key)
    for step in portal_steps(portal):
        if "shown" in step and not step["done"] and STEP_KEYS.index(step["key"]) < position:
            return step["url_name"]
    return None


def resume_step_url_name(portal):
    """
    URL name of the first step a returning candidate hasn't finished, or None when they haven't
    started (or have already been through the whole form).
    """
    if not 0 < portal.count < len(FIXED_KEYS):
        return None
    for step in portal_steps(portal):
        if not step["done"]:
            return step["url_name"]
    return None


def sidebar_context(current_key, company, portal):
    """
    The context every self-onboarding step template needs to render
    self_onboarding_base.html's left-rail stepper and mobile progress bar -
    built once here so a step's view only has to merge this in, rather
    than each hand-computing "am I done/current/upcoming" per step.

    What the candidate has actually completed decides the checkmarks,
    kept separate from `current_key` (the page actually being viewed)
    because step order here is only soft-enforced (see
    onboarding.views._resume_redirect) - a candidate can open a later
    step's URL directly without having finished the ones before it, and
    the sidebar should show that honestly rather than checking off every
    step that merely comes before whichever one you're looking at.
    """
    steps = portal_steps(portal)
    idx = next(i for i, step in enumerate(steps) if step["key"] == current_key)
    total = len(steps)
    return {
        "steps": steps,
        "current_step_key": current_key,
        "current_step_number": idx + 1,
        "current_step_label": steps[idx]["label"],
        "total_steps": total,
        "progress_pct": round((idx + 1) / total * 100),
        "company": company,
    }
