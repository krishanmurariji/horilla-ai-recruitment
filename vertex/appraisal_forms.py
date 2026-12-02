"""
vertex/appraisal_forms.py

Role-based appraisal forms, ported from the DEV branch of ArielVertex (AppraisalFormCatalog, AppraisalScoring and
AppraisalFormsController).

HR keeps, for each role, two forms:

* Self    - the employee's own assessment: a few rated areas plus open reflective questions;
* Manager - the reporting manager's scorecard: rated areas, optionally weighted.

A role without a saved form uses the built-in one (a generic form for a role the catalogue does not know), so an
appraisal is never blank. Each stage's ratings become a 0-100 score; the two scores are blended with an HR-set
split (the employee's share is a setting, 30% by default) into the rating HR starts from when it releases.
"""

from collections import namedtuple
from decimal import Decimal

from vertex.models import AppraisalAreaType, AppraisalFormTemplate, AppraisalFormVariant, VertexSetting

Area = namedtuple("Area", "name type weight allow_na")

SELF_WEIGHT_KEY = "appraisal.selfWeightPct"
DEFAULT_SELF_WEIGHT = 30
RATING, TEXT = AppraisalAreaType.RATING, AppraisalAreaType.TEXT


def _r(name, weight=0, allow_na=False):
    return Area(name, RATING, weight, allow_na)


def _t(name):
    return Area(name, TEXT, 0, False)


# the reflective block every self assessment ends with
REFLECTIVE = [
    _t("Key achievements this cycle"),
    _t("Challenges or blockers I faced"),
    _t("Goals I met / missed and why"),
    _t("Skills I developed"),
    _t("Areas I want to improve"),
    _t("Training or support I need"),
    _t("My goals for the next cycle"),
]

# role -> (weighted, the areas a reporting manager rates 1-5)
MANAGER_FORMS = {
    "Software Engineer": (False, [
        _r("Technical Knowledge", 10), _r("Code Quality", 10), _r("Productivity", 8), _r("Timely Task Delivery", 10),
        _r("Problem-Solving Skills", 8), _r("Bug Resolution", 8), _r("Communication", 6), _r("Team Collaboration", 6),
        _r("Ownership & Accountability", 10), _r("Learning & Skill Development", 6), _r("Documentation", 5),
        _r("Client Handling & Professionalism", 5, True), _r("Initiative & Continuous Improvement", 8),
    ]),
    "Project Coordinator": (False, [
        _r("Task & Schedule Coordination", 12), _r("Documentation & Reporting", 10), _r("Stakeholder Communication", 10),
        _r("Meeting & Follow-up Discipline", 8), _r("Resource & Timesheet Tracking", 8), _r("Risk & Issue Escalation", 8),
        _r("Process & Compliance Adherence", 8), _r("Tracker / PMS Hygiene", 8), _r("Team Collaboration", 7),
        _r("Ownership & Accountability", 9), _r("Learning & Skill Development", 5),
        _r("Client Handling & Professionalism", 4, True), _r("Initiative & Continuous Improvement", 3),
    ]),
    "Project Manager": (True, [
        _r("Project Planning & Estimation", 12), _r("Delivery & Milestone Management", 14), _r("Scope & Change Management", 9),
        _r("Risk & Issue Management", 9), _r("Resource Utilization & Budget", 9), _r("Client & Stakeholder Management", 12),
        _r("Team Leadership & Mentoring", 10), _r("Quality Governance", 7), _r("Communication & Reporting", 7),
        _r("Conflict Resolution", 4), _r("Process & Compliance Adherence", 4), _r("Vendor / Cross-team Coordination", 3, True),
    ]),
    "HR Manager": (True, [
        _r("Recruitment & Talent Acquisition", 15), _r("Onboarding & Induction", 9), _r("Employee Engagement", 12),
        _r("Performance Management Process", 12), _r("Policy Compliance & Documentation", 10),
        _r("Employee Relations & Grievance Handling", 10), _r("Learning & Development Enablement", 8),
        _r("HR Analytics & Reporting", 7), _r("Confidentiality & Professional Ethics", 8),
        _r("Leadership & Stakeholder Partnering", 6), _r("Payroll & Attendance Accuracy", 3, True),
    ]),
    "Business Development Executive": (True, [
        _r("Lead Generation & Prospecting", 14), _r("Target / Quota Achievement", 16), _r("Client Relationship Management", 12),
        _r("Proposal & Presentation Quality", 9), _r("Negotiation & Deal Closure", 12), _r("Market & Competitor Awareness", 7),
        _r("CRM Hygiene & Reporting", 7), _r("Follow-up Discipline", 8), _r("Communication & Professionalism", 7),
        _r("Cross-team Coordination (Pre-sales / Delivery)", 5), _r("Learning & Skill Development", 3),
    ]),
    "QA Engineer": (False, [
        _r("Test Coverage & Case Design", 12), _r("Defect Detection Effectiveness", 12), _r("Automation Contribution", 10),
        _r("Regression & Release Readiness", 10), _r("Attention to Detail", 9), _r("Timely Test Delivery", 9),
        _r("Documentation & Reporting", 8), _r("Communication", 7), _r("Team Collaboration", 7),
        _r("Ownership & Accountability", 9), _r("Learning & Skill Development", 7),
    ]),
}

# short role-specific self ratings; the reflective block is appended to all of them
SELF_RATINGS = {
    "Software Engineer": ["Technical Knowledge", "Quality of My Work", "Timely Delivery", "Collaboration & Communication", "Ownership"],
    "Project Coordinator": ["Coordination & Follow-up", "Documentation Accuracy", "Communication", "Ownership"],
    "Project Manager": ["Delivery Ownership", "Client Management", "Team Leadership", "Risk Handling"],
    "HR Manager": ["Recruitment Delivery", "Employee Engagement", "Compliance & Ethics", "Stakeholder Partnering"],
    "Business Development Executive": ["Target Achievement", "Client Relationships", "Follow-up Discipline", "Market Awareness"],
    "QA Engineer": ["Test Coverage", "Defect Detection", "Automation Contribution", "Ownership"],
}
GENERIC_SELF = ["Quality of My Work", "Timely Delivery", "Collaboration & Communication", "Ownership"]
GENERIC_MANAGER = [
    _r("Quality of Work", 20), _r("Productivity", 15), _r("Timely Delivery", 15), _r("Communication", 10),
    _r("Team Collaboration", 10), _r("Ownership & Accountability", 15), _r("Learning & Skill Development", 10),
    _r("Initiative & Continuous Improvement", 5),
]


def _by_role(table, role):
    wanted = (role or "").strip().lower()
    for name, value in table.items():
        if name.lower() == wanted:
            return value
    return None


def catalog_roles():
    return sorted(MANAGER_FORMS)


def default_form(role, variant):
    """(weighted, areas) the catalogue gives a role: its own form, or the generic one."""
    if variant == AppraisalFormVariant.MANAGER:
        found = _by_role(MANAGER_FORMS, role)
        return found if found else (False, list(GENERIC_MANAGER))
    names = _by_role(SELF_RATINGS, role) or GENERIC_SELF
    return False, [_r(name) for name in names] + list(REFLECTIVE)


def saved_template(role, variant):
    return (
        AppraisalFormTemplate.objects.filter(role__iexact=(role or "").strip(), variant=variant, is_active=True)
        .prefetch_related("areas").first()
    )


def resolve_form(role, variant):
    """What a rater fills in: HR's saved form for the role if there is one, else the built-in one."""
    template = saved_template(role, variant)
    if template is not None:
        areas = [Area(a.name, a.area_type, a.weight, a.allow_na) for a in template.areas.all()]
        return {"weighted": template.weighted, "areas": areas, "saved": True}
    weighted, areas = default_form(role, variant)
    return {"weighted": weighted, "areas": areas, "saved": False}


def roles_with_forms(extra=()):
    """Roles HR can edit: the built-in ones, the ones with a saved form, and any designation passed in."""
    saved = AppraisalFormTemplate.objects.values_list("role", flat=True).distinct()
    seen, out = set(), []
    for name in [*catalog_roles(), *saved, *extra]:
        name = (name or "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return sorted(out, key=str.lower)


def self_weight():
    row = VertexSetting.objects.filter(key=SELF_WEIGHT_KEY).values_list("value", flat=True).first()
    try:
        return max(0, min(100, int(row)))
    except (TypeError, ValueError):
        return DEFAULT_SELF_WEIGHT


def set_self_weight(percent):
    percent = max(0, min(100, int(percent)))
    VertexSetting.objects.update_or_create(key=SELF_WEIGHT_KEY, defaults={"value": str(percent)})
    return percent


# ------------------------------------------------------------------ scoring


def score(rows, weighted):
    """
    0-100 from (rating, weight, not applicable) rows, or None when nothing usable was rated. Areas marked Not
    Applicable drop out and their weight is shared across the rest, so nobody is marked down for something that does
    not apply to them.
    """
    usable = [(rating, weight) for rating, weight, na in rows if not na and rating is not None and 1 <= rating <= 5]
    if not usable:
        return None
    plain = sum(Decimal(r) for r, _w in usable) / len(usable) / 5 * 100
    total = sum(w for _r_, w in usable)
    if not weighted or total <= 0:  # a weighted form with no weights falls back to a plain average
        return int(plain.quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
    acc = sum(Decimal(r) / 5 * 100 * (Decimal(w) / total) for r, w in usable)
    return int(acc.quantize(Decimal("1"), rounding="ROUND_HALF_UP"))


def blend(self_score, manager_score, self_weight_pct):
    """The employee's and the manager's 0-100 scores combined with the HR-set split."""
    if self_score is None and manager_score is None:
        return None
    if self_score is None:
        return manager_score
    if manager_score is None:
        return self_score
    share = max(0, min(100, self_weight_pct))
    return int((Decimal(self_score) * share / 100 + Decimal(manager_score) * (100 - share) / 100).quantize(
        Decimal("1"), rounding="ROUND_HALF_UP"))


def to_five_point(score_100):
    """0-100 back to the 1-5 scale an appraisal stores (one decimal)."""
    return (Decimal(score_100) / 20).quantize(Decimal("0.1"), rounding="ROUND_HALF_UP")


def from_five_point(rating):
    return None if rating is None else int((Decimal(rating) * 20).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))


def role_of(employee):
    """The role an employee is appraised as: their designation in Ariel HR."""
    position = employee.get_job_position() if employee is not None else None
    return getattr(position, "job_position", "") or ""


# ------------------------------------------------------------------ what was answered


def stored_rows(appraisal, variant):
    return [a for a in appraisal.area_scores.all() if a.variant == variant]


def stage_score(appraisal, variant):
    """The 0-100 score of one stage, worked out again from the answers that were stored with the appraisal."""
    rows = [a for a in stored_rows(appraisal, variant) if a.area_type == RATING]
    if not rows:
        stored = appraisal.self_rating if variant == AppraisalFormVariant.SELF else appraisal.manager_rating
        return from_five_point(stored)
    return score([(a.rating, a.weight, a.not_applicable) for a in rows], _form_weighted(appraisal, variant))


def suggested_final(appraisal):
    """The rating HR starts from: the two stage scores blended with the HR-set split, on the 1-5 scale in half steps."""
    mixed = blend(
        stage_score(appraisal, AppraisalFormVariant.SELF),
        stage_score(appraisal, AppraisalFormVariant.MANAGER),
        self_weight(),
    )
    if mixed is None:
        return None
    return (Decimal(mixed) / 20 * 2).quantize(Decimal("1"), rounding="ROUND_HALF_UP") / 2


def store_answers(appraisal, variant, areas, answers):
    """
    Replace the stored answers of one stage. ``answers`` is a list aligned with ``areas`` of
    (rating, not applicable, text). Returns the stage score (0-100) or None.
    """
    from vertex.models import AppraisalAreaScore

    appraisal.area_scores.filter(variant=variant).delete()
    rows = []
    for position, (area, (rating, na, text)) in enumerate(zip(areas, answers)):
        rows.append(AppraisalAreaScore(
            appraisal=appraisal, variant=variant, name=area.name, area_type=area.type, weight=area.weight,
            allow_na=area.allow_na, position=position, rating=None if na else rating, not_applicable=bool(na), text=text or "",
        ))
    for row in rows:
        row.save()  # one by one so the audit trail sees them
    return score(
        [(r.rating, r.weight, r.not_applicable) for r in rows if r.area_type == RATING],
        _form_weighted(appraisal, variant),
    )


def _form_weighted(appraisal, variant):
    return resolve_form(role_of(appraisal.employee), variant)["weighted"]
