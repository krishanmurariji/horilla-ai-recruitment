"""
vertex/dashboard.py

The Vertex home page for one person: their own cards, what is waiting on them, the health of the
projects they can see and the next calls. Every number is built from the same access rules the
lists use, so the dashboard never shows more than the person could open.
"""

from collections import Counter
from datetime import timedelta

from django.db.models import Avg
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from vertex import access
from vertex.models import (
    AppraisalStage,
    Feedback,
    FeedbackStatus,
    GoalStatus,
    PipStatus,
    ProjectHealth,
    ProjectMember,
    ProjectRole,
    ProjectStatus,
    PromotionStage,
    ResourceRequest,
    ResourceRequestStatus,
    ReviewRequest,
    ReviewRequestStatus,
    StatusUpdate,
    TrainingStatus,
)

UPCOMING_CALLS = 5
UPCOMING_ITEMS = 6
RECENT_ACTIVITY = 6
HEALTH_ROWS = 12
REPORTED_ROLES = (ProjectRole.DEVELOPER, ProjectRole.QA)
OCCUPANCY_AUDIENCES = ("admin", "hr", "delivery")
ACTIVITY_AUDIENCES = ("admin", "hr")
OCCUPANCY_COLOURS = {"Free": "#94a3b8", "Partially Available": "#1E7FD4", "Fully Allocated": "#10b981", "Overloaded": "#f43f5e"}
HEALTH_ORDER = {ProjectHealth.RED: 0, ProjectHealth.AMBER: 1, ProjectHealth.GREEN: 2}


def _has_any(user, *codenames):
    return any(user.has_perm(f"vertex.{code}") for code in codenames)


def my_cards(user):
    """The person's own numbers; a card appears only when its module is open to them."""
    me = access.employee_of(user)
    cards = []
    if me is None:
        return cards

    if user.has_perm("vertex.view_goal"):
        goals = me.vertex_goals.exclude(status=GoalStatus.CANCELLED)
        average = goals.aggregate(value=Avg("progress"))["value"]
        cards.append(
            {
                "label": _("My goals"),
                "value": f"{round(average)}%" if average is not None else "-",
                "hint": _("%(count)s goal(s)") % {"count": goals.count()},
                "url": reverse("vertex-goals"),
                "icon": "flag-outline",
            }
        )
    if user.has_perm("vertex.view_appraisal"):
        latest = me.vertex_appraisals.select_related("cycle").order_by("-cycle__start_date", "-pk").first()
        stage = AppraisalStage(latest.stage).label if latest else _("No appraisal yet")
        cards.append(
            {
                "label": _("My appraisal"),
                "value": stage,
                "hint": latest.cycle.name if latest else "",
                "url": reverse("vertex-appraisals"),
                "icon": "ribbon-outline",
                "small": True,
            }
        )
    if user.has_perm("vertex.view_myperformance"):
        published = access.my_published_feedback(user).count()
        cards.append(
            {
                "label": _("My feedback"),
                "value": published,
                "hint": _("published"),
                "url": reverse("vertex-my-performance"),
                "icon": "chatbubbles-outline",
            }
        )
        active_plans = access.my_pips(user).filter(status__in=(PipStatus.OPEN, PipStatus.IN_PROGRESS)).count()
        cards.append(
            {
                "label": _("My improvement plans"),
                "value": active_plans,
                "hint": _("active"),
                "url": reverse("vertex-my-performance"),
                "icon": "trending-up-outline",
                "alert": bool(active_plans),
            }
        )
    if user.has_perm("vertex.view_trainingrecommendation"):
        open_training = access.my_training(user).exclude(status=TrainingStatus.COMPLETED).count()
        cards.append(
            {
                "label": _("My training"),
                "value": open_training,
                "hint": _("open"),
                "url": reverse("vertex-training"),
                "icon": "school-outline",
            }
        )
    return cards


def pending_actions(user):
    """What is waiting on this person; rows with nothing waiting are left out."""
    rows = []

    def add(label, count, url_name):
        if count:
            rows.append({"label": label, "count": count, "url": reverse(url_name)})

    me = access.employee_of(user)

    if access.can_approve_feedback(user):
        add(
            _("Feedback waiting for approval"),
            access.visible_feedback(user).filter(status=FeedbackStatus.SUBMITTED).count(),
            "vertex-feedback",
        )
    if user.has_perm("vertex.view_appraisal"):
        appraisals = list(access.visible_appraisals(user).exclude(stage=AppraisalStage.RELEASED))
        add(_("Self assessments to complete"), sum(access.can_self_assess(user, a) for a in appraisals), "vertex-appraisals")
        add(_("Appraisals to evaluate"), sum(access.can_evaluate(user, a) for a in appraisals), "vertex-appraisals")
        add(_("Appraisals to release"), sum(access.can_release(user, a) for a in appraisals), "vertex-appraisals")
    if user.has_perm("vertex.view_promotion"):
        promotions = list(
            access.visible_promotions(user).exclude(stage__in=(PromotionStage.COMPLETED, PromotionStage.REJECTED))
        )
        add(_("Promotions to validate"), sum(access.can_validate(user, p) for p in promotions), "vertex-promotions")
        add(_("Promotions to approve"), sum(access.can_approve(user, p) for p in promotions), "vertex-promotions")
        add(_("Promotions to complete"), sum(access.can_complete(user, p) for p in promotions), "vertex-promotions")
    if user.has_perm("vertex.view_expense"):
        expenses = list(access.visible_expenses(user).exclude(status__in=("paid", "rejected")))
        add(_("Expenses to approve"), sum(access.can_approve_expense(user, e) for e in expenses), "vertex-expenses")
        add(_("Expenses to pay"), sum(access.can_pay_expense(user, e) for e in expenses), "vertex-expenses")
    if me is not None and user.has_perm("vertex.view_pip"):
        add(
            _("Improvement plans that need you"),
            access.my_pips(user).filter(status__in=(PipStatus.OPEN, PipStatus.IN_PROGRESS)).count(),
            "vertex-my-performance",
        )
    return rows


def project_health(user):
    """Counts by status and by health over the projects this person can open."""
    projects = list(access.visible_projects(user).values_list("status", "health"))
    by_status = Counter(status for status, _health in projects)
    by_health = Counter(health for _status, health in projects)
    return {
        "total": len(projects),
        "status": [{"label": label, "count": by_status.get(value, 0), "value": value} for value, label in ProjectStatus.choices],
        "health": [{"label": label, "count": by_health.get(value, 0), "value": value} for value, label in ProjectHealth.choices],
    }


def upcoming_calls(user):
    from vertex.models import ProjectCall

    return list(
        ProjectCall.objects.filter(
            project__in=access.visible_projects(user).values("pk"), scheduled_at__gte=timezone.now()
        )
        .select_related("project")
        .order_by("scheduled_at")[:UPCOMING_CALLS]
    )


# ---------------------------------------------------------------------------
# The Vertex dashboard of ArielVertex: audience-based stat cards, project health with missing updates,
# resource occupancy, "needs your attention" and recent activity
# ---------------------------------------------------------------------------


def audience(user):
    """Which dashboard a person gets (ArielVertex: admin, hr, delivery, business or employee), from their permissions."""
    if user.is_superuser:
        return "admin"
    if user.has_perm("vertex.change_feedbackapproval"):
        return "hr"
    if user.has_perm("vertex.view_talentanalytics"):
        return "admin"
    if user.has_perm("vertex.add_project"):
        return "delivery"
    if user.has_perm("vertex.view_statusupdate") and not user.has_perm("vertex.add_statusupdate"):
        return "business"
    return "employee"


def missing_updates(projects):
    """{project id: how many developers / testers on it sent no status update since yesterday} (active projects only)."""
    ids = [p.pk for p in projects if p.status == ProjectStatus.ACTIVE]
    missing = {pk: 0 for pk in ids}
    if not ids:
        return missing
    since = timezone.localdate() - timedelta(days=1)
    expected = ProjectMember.objects.filter(
        project_id__in=ids, is_active=True, role_on_project__in=REPORTED_ROLES
    ).values_list("project_id", "employee_id")
    reported = set(
        StatusUpdate.objects.filter(project_id__in=ids, update_date__gte=since).values_list("project_id", "employee_id")
    )
    for project_id, employee_id in expected:
        if (project_id, employee_id) not in reported:
            missing[project_id] += 1
    return missing


def _stat(label, value, tone, icon, hint=""):
    return {"label": label, "value": value, "tone": tone, "icon": icon, "hint": hint}


def _hiring_open():
    return ResourceRequest.objects.exclude(
        status__in=(ResourceRequestStatus.CLOSED, ResourceRequestStatus.FULFILLED, ResourceRequestStatus.REJECTED)
    )


def stat_cards(user, kind, projects, missing_total, calls):
    """The four cards at the top, by audience."""
    from employee.models import Employee

    me = access.employee_of(user)
    active = sum(1 for p in projects if p.status == ProjectStatus.ACTIVE)
    open_reviews = ReviewRequest.objects.exclude(status__in=(ReviewRequestStatus.COMPLETED, ReviewRequestStatus.CANCELLED))
    if kind == "admin":
        return [
            _stat(_("Active projects"), active, "info", "folder-outline"),
            _stat(_("Employees"), Employee.objects.filter(is_active=True).count(), "brand", "people-outline"),
            _stat(_("Open reviews"), ReviewRequest.objects.filter(status=ReviewRequestStatus.OPEN).count(), "warn", "clipboard-outline"),
            _stat(_("Missing updates"), missing_total, "danger" if missing_total else "good", "alert-circle-outline"),
        ]
    if kind == "hr":
        waiting = Feedback.objects.filter(status=FeedbackStatus.SUBMITTED).count()
        return [
            _stat(_("Open review requests"), open_reviews.count(), "info", "clipboard-outline"),
            _stat(_("Feedback to approve"), waiting, "warn" if waiting else "good", "checkmark-done-outline"),
            _stat(_("Active hiring requests"), _hiring_open().count(), "brand", "person-add-outline"),
            _stat(_("Projects"), len(projects), "info", "folder-outline"),
        ]
    if kind == "delivery":
        mine = open_reviews.filter(assigned_to=me).count() if me else 0
        return [
            _stat(_("My projects"), len(projects), "brand", "folder-outline"),
            _stat(_("Missing updates"), missing_total, "danger" if missing_total else "good", "alert-circle-outline"),
            _stat(_("Reviews to run"), mine, "warn", "clipboard-outline"),
            _stat(_("Upcoming calls"), len(calls), "info", "calendar-outline"),
        ]
    if kind == "business":
        healthy = sum(1 for p in projects if p.health == ProjectHealth.GREEN)
        return [
            _stat(_("My projects"), len(projects), "brand", "folder-outline"),
            _stat(_("Upcoming calls"), len(calls), "info", "calendar-outline"),
            _stat(_("Healthy projects"), healthy, "good", "heart-outline"),
            _stat(_("At-risk projects"), len(projects) - healthy, "warn", "alert-circle-outline"),
        ]
    reports = list(access.my_published_reports(user)) if user.has_perm("vertex.view_myperformance") else []
    latest = reports[-1] if reports else None
    return [
        _stat(_("My projects"), len(projects), "brand", "folder-outline"),
        _stat(_("My updates"), StatusUpdate.objects.filter(employee=me).count() if me else 0, "info", "create-outline"),
        _stat(_("Latest score"), f"{latest.overall_score:g}" if latest else "-", "good", "trending-up-outline",
              latest.get_rating_display() if latest else ""),
        _stat(_("Upcoming calls"), len(calls), "info", "calendar-outline"),
    ]


def attention_cards(user, kind, missing_total):
    """Needs your attention: a big count and a line of words each - what is waiting on this person."""
    rows = [{"title": row["label"], "count": row["count"], "detail": ""} for row in pending_actions(user)]
    if kind == "delivery" and missing_total:
        rows.append({"title": _("Missing status updates"), "count": missing_total, "detail": _("Follow up with the team")})
    if kind in ("hr", "admin") and user.has_perm("vertex.view_resourcerequest"):
        open_requests = _hiring_open().count()
        if open_requests:
            rows.append({"title": _("Hiring requests"), "count": open_requests, "detail": _("Open in the pipeline")})
    if kind == "employee" and user.has_perm("vertex.add_statusupdate") and access.employee_of(user) is not None:
        mine = access.assignable_projects(user).count()
        if mine:
            rows.append({"title": _("Submit today's status"), "count": mine, "detail": _("Keep your projects updated")})
    return rows


def health_rows(projects, missing):
    rows = [
        {
            "code": p.code, "name": p.name, "health": p.health, "health_label": p.get_health_display(), "status": p.status,
            "missing": missing.get(p.pk, 0),
        }
        for p in projects
    ]
    rows.sort(key=lambda r: (HEALTH_ORDER.get(r["health"], 3), r["name"].lower()))
    return rows


def occupancy_buckets():
    _rows, buckets = access.occupancy()
    return [{"bucket": b["name"], "count": b["count"], "colour": OCCUPANCY_COLOURS[b["name"]]} for b in buckets]


def upcoming_items(user):
    """The next calls and review meetings on the projects this person can open."""
    from vertex.models import ReviewMeeting

    ids = access.visible_projects(user).values("pk")
    meetings = list(
        ReviewMeeting.objects.filter(scheduled_at__gte=timezone.now(), review_request__project__in=ids)
        .select_related("review_request__project").order_by("scheduled_at")[:UPCOMING_CALLS]
    )
    items = [
        {"kind": _("Call"), "title": c.title, "detail": c.project.name, "when": c.scheduled_at} for c in upcoming_calls(user)
    ] + [
        {"kind": _("Review"), "title": m.title, "detail": m.review_request.project.name, "when": m.scheduled_at} for m in meetings
    ]
    return sorted(items, key=lambda i: i["when"])[:UPCOMING_ITEMS]


def recent_activity(user):
    """The latest changes recorded in the audit trail (admin and HR only: it names records the person may not see)."""
    from auditlog.models import LogEntry

    entries = (
        LogEntry.objects.filter(content_type__app_label="vertex").select_related("actor", "content_type")
        .order_by("-timestamp")[:RECENT_ACTIVITY]
    )
    verbs = {0: _("created"), 1: _("updated"), 2: _("deleted"), 3: _("viewed")}
    rows = []
    for entry in entries:
        model = entry.content_type.model_class()
        noun = model._meta.verbose_name.capitalize() if model is not None else entry.content_type.model
        actor = entry.actor
        who = (actor.get_full_name() if actor is not None and hasattr(actor, "get_full_name") else "") or (
            getattr(actor, "username", "") or _("Ariel Vertex")
        )
        rows.append(
            {"title": f"{noun} {verbs.get(entry.action, '')}".strip(), "detail": f"{entry.object_repr[:80]} - {who}", "when": entry.timestamp}
        )
    return rows


def dashboard_for(user):
    """Everything the Overview shows; each block appears only when the person may see it."""
    can_projects = user.has_perm("vertex.view_project")
    kind = audience(user)
    projects = list(access.visible_projects(user)) if can_projects else []
    missing = missing_updates(projects)
    missing_total = sum(missing.values())
    calls = upcoming_calls(user) if can_projects else []
    return {
        "audience": kind,
        "stats": stat_cards(user, kind, projects, missing_total, calls),
        "attention": attention_cards(user, kind, missing_total),
        "projects_health": health_rows(projects, missing)[:HEALTH_ROWS] if can_projects else None,
        "projects_more": max(0, len(projects) - HEALTH_ROWS),
        "occupancy": occupancy_buckets() if kind in OCCUPANCY_AUDIENCES and can_projects else [],
        "upcoming": upcoming_items(user) if can_projects else [],
        "activity": recent_activity(user) if kind in ACTIVITY_AUDIENCES else None,
        # our own personal numbers, kept below the Vertex dashboard
        "cards": my_cards(user),
        "pending": pending_actions(user),
        "health": project_health(user) if can_projects else None,
        "calls": calls,
    }
