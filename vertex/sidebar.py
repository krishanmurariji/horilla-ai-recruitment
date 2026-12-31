"""
vertex/sidebar.py

Sidebar menu for Ariel Vertex, in seven sections: Overview (daily work), My Performance (only the
person's own records), Performance and Appraisals & Promotions (a manager's team or, for HR and
leadership, everyone), Reviews & Meetings, Resources, and Bills & Expenses. Visibility follows the
ordinary Ariel HR permissions; superusers always see everything.

A team page is listed only for people who see more than their own records on it, so an employee
finds their goals, learning and appraisals under My Performance once, not twice.
"""

from django.apps import apps
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _

from horilla.menu import settings_menu

MENU = _("Vertex")
IMG_SRC = "images/ui/grid.svg"

OVERVIEW = _("Overview")
MY_PERFORMANCE = _("My Performance")
PERFORMANCE = _("Performance")
APPRAISALS = _("Appraisals & Promotions")
REVIEWS = _("Reviews & Meetings")
RESOURCES = _("Resources")
BILLS = _("Bills & Expenses")


def _item(group, menu, url_name, check):
    return {
        "group": group,
        "menu": menu,
        "redirect": reverse(url_name),
        "accessibility": f"vertex.sidebar.{check}",
    }


SUBMENUS = [
    _item(OVERVIEW, _("Dashboard"), "vertex-overview", "overview_accessibility"),
    _item(OVERVIEW, _("Projects"), "vertex-projects", "projects_accessibility"),
    _item(OVERVIEW, _("Status Updates"), "vertex-status", "status_accessibility"),
    _item(MY_PERFORMANCE, _("My Summary"), "vertex-my-performance", "my_performance_accessibility"),
    _item(MY_PERFORMANCE, _("My Self Feedback"), "vertex-my-self-feedback", "my_self_feedback_accessibility"),
    _item(MY_PERFORMANCE, _("My Appraisals"), "vertex-my-appraisals", "my_appraisals_accessibility"),
    _item(MY_PERFORMANCE, _("My Goals"), "vertex-my-goals", "my_goals_accessibility"),
    _item(MY_PERFORMANCE, _("My Learning"), "vertex-my-training", "my_training_accessibility"),
    _item(MY_PERFORMANCE, _("My Improvement Plans"), "vertex-my-pip", "my_pip_accessibility"),
    _item(PERFORMANCE, _("Goals"), "vertex-goals", "goals_accessibility"),
    _item(PERFORMANCE, _("Feedback"), "vertex-feedback", "feedback_accessibility"),
    _item(PERFORMANCE, _("Self Feedback"), "vertex-self-feedback", "self_feedback_accessibility"),
    _item(PERFORMANCE, _("Improvement Plans"), "vertex-pip", "pip_accessibility"),
    _item(PERFORMANCE, _("Learning"), "vertex-training", "training_accessibility"),
    _item(PERFORMANCE, _("Performance Reports"), "vertex-performance", "performance_accessibility"),
    _item(PERFORMANCE, _("Talent Analytics"), "vertex-analytics", "analytics_accessibility"),
    _item(APPRAISALS, _("Appraisal Cycles"), "vertex-cycles", "cycles_accessibility"),
    _item(APPRAISALS, _("Employee Assessments"), "vertex-appraisals", "appraisals_accessibility"),
    _item(APPRAISALS, _("Promotion & Hike"), "vertex-promotions", "promotions_accessibility"),
    _item(REVIEWS, _("Reviews"), "vertex-reviews", "reviews_accessibility"),
    _item(REVIEWS, _("Meeting Minutes"), "vertex-minutes", "minutes_accessibility"),
    _item(RESOURCES, _("Resource Visibility"), "vertex-resources", "resources_accessibility"),
    _item(RESOURCES, _("Hiring Requests"), "vertex-hiring", "hiring_accessibility"),
    _item(RESOURCES, _("Project Reports"), "vertex-reports", "reports_accessibility"),
    _item(BILLS, _("Expenses"), "vertex-expenses", "expenses_accessibility"),
    _item(BILLS, _("Bills & Invoices"), "vertex-bills", "bills_accessibility"),
]


def _has_team(request):
    """True when someone reports to this person. Asked by several items, so it is read once a request."""
    if not hasattr(request, "_vertex_has_team"):
        from vertex import access

        request._vertex_has_team = access.reports_of(request.user).exists()
    return request._vertex_has_team


def _is_employee(request):
    from vertex import access

    return request.user.is_superuser or access.employee_of(request.user) is not None


# ---- Overview -------------------------------------------------------------


def overview_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_vertexdashboard")


def projects_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_project")


def status_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_statusupdate")


# ---- My Performance: the person's own records -----------------------------


def my_performance_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_myperformance")


def my_self_feedback_accessibility(request, submenu, user_perms, *args, **kwargs):
    """While self feedback is on, for those who may write it; once off, only for those who have some to read."""
    from vertex import access

    if access.can_write_self_feedback(request.user):
        return True
    return access.can_open_self_feedback(request.user) and access.employee_of(
        request.user
    ).vertex_self_feedback.exists()


def my_appraisals_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisal") and _is_employee(request)


def my_goals_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_goal") and _is_employee(request)


def my_training_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_trainingrecommendation") and _is_employee(request)


def my_pip_accessibility(request, submenu, user_perms, *args, **kwargs):
    """Listed only for someone who has (or had) an improvement plan: for everyone else it would stay empty."""
    if request.user.is_superuser:
        return True
    if not request.user.has_perm("vertex.view_myperformance"):
        return False
    from vertex import access

    return access.my_pips(request.user).exists()


# ---- Performance: a manager's team, or everyone for HR / leadership --------


def goals_accessibility(request, submenu, user_perms, *args, **kwargs):
    user = request.user
    return user.has_perm("vertex.view_goal") and (user.has_perm("vertex.view_allgoals") or _has_team(request))


def feedback_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_feedback")


def self_feedback_accessibility(request, submenu, user_perms, *args, **kwargs):
    """
    HR, and reporting managers who may read it when someone in their team writes it. Once it is switched off, only
    when there is some to read.
    """
    from vertex import access, feedback_forms
    from vertex.models import SelfFeedback

    user = request.user
    if access.sees_all_self_feedback(user):
        return feedback_forms.self_feedback_on() or SelfFeedback.objects.exists()
    if not (_has_team(request) and feedback_forms.manager_reads_self()):
        return False
    if feedback_forms.self_feedback_on() and access.team_writes_self_feedback(user):
        return True
    return access.visible_self_feedback(user).exclude(employee=access.employee_of(user)).exists()


def pip_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_pip")


def training_accessibility(request, submenu, user_perms, *args, **kwargs):
    user = request.user
    return user.has_perm("vertex.view_trainingrecommendation") and (
        user.has_perm("vertex.view_alltraining") or _has_team(request)
    )


def performance_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_performancereport")


def analytics_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_talentanalytics")


# ---- Appraisals & Promotions ----------------------------------------------


def cycles_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisalcycle")


def appraisals_accessibility(request, submenu, user_perms, *args, **kwargs):
    """Those who see other people's appraisals: HR / leadership, and the managers who evaluate."""
    user = request.user
    return user.has_perm("vertex.view_appraisal") and (
        user.has_perm("vertex.view_allappraisals") or user.has_perm("vertex.change_appraisal")
    )


def promotions_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_promotion")


# ---- Reviews & Meetings ---------------------------------------------------


def reviews_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_reviewrequest")


def minutes_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_meetingminute")


# ---- Resources ------------------------------------------------------------


def resources_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_resourcevisibility")


def hiring_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_resourcerequest")


def reports_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_managementreport")


# ---- Bills & Expenses -----------------------------------------------------


def expenses_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_expense")


def bills_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_bill")


# ---- Settings > Vertex ----------------------------------------------------


def appraisal_forms_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisalformtemplate")


def feedback_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    user = request.user
    return user.has_perm("vertex.change_feedbacksetting") or user.has_perm("vertex.view_feedbackformtemplate")


def status_forms_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_statusformtemplate")


def scheduled_notices_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_schedulednotice")


def expense_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_expensesetting")


def bill_alert_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    user = request.user
    return user.has_perm("vertex.change_billalertsetting") or user.has_perm("vertex.change_billalertsend")


def teams_notices_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_teamsnoticesetting")


def call_sync_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_callsyncsetting")


@settings_menu.register
class VertexSettings:
    """
    Settings > Vertex: the appraisal form templates, the quarterly feedback (self feedback switches and role forms),
    the status update forms of the departments, the expense settings, scheduled notices, bill alerts,
    the notifications in Teams and what is collected from Teams calls.
    """

    title = _("Vertex")
    order = 9
    condition = lambda self, request: apps.is_installed("vertex")
    items = [
        {
            "label": _("Appraisal Forms"),
            "url": reverse_lazy("vertex-appraisal-forms"),
            "accessibility": appraisal_forms_accessibility,
        },
        {
            "label": _("Quarterly Feedback"),
            "url": reverse_lazy("vertex-feedback-settings"),
            "accessibility": feedback_settings_accessibility,
        },
        {
            "label": _("Status Update Forms"),
            "url": reverse_lazy("vertex-status-forms"),
            "accessibility": status_forms_accessibility,
        },
        {
            "label": _("Vertex Expense"),
            "url": reverse_lazy("vertex-expense-settings"),
            "accessibility": expense_settings_accessibility,
        },
        {
            "label": _("Bill Alerts"),
            "url": reverse_lazy("vertex-bill-alert-settings"),
            "accessibility": bill_alert_settings_accessibility,
        },
        {
            "label": _("Scheduled Notices"),
            "url": reverse_lazy("vertex-scheduled-notices"),
            "accessibility": scheduled_notices_accessibility,
        },
        {
            "label": _("Teams Notifications"),
            "url": reverse_lazy("vertex-teams-notices"),
            "accessibility": teams_notices_accessibility,
        },
        {
            "label": _("Call Documents & Minutes"),
            "url": reverse_lazy("vertex-call-sync"),
            "accessibility": call_sync_accessibility,
        },
    ]
