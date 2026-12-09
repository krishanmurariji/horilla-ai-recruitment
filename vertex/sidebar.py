"""
vertex/sidebar.py

Sidebar menu for Ariel Vertex. Each phase appends submenus; visibility follows the
ordinary Ariel HR permissions (superusers always see everything).
"""

from django.apps import apps
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _

from horilla.menu import settings_menu

MENU = _("Vertex")
IMG_SRC = "images/ui/grid.svg"

SUBMENUS = [
    {
        "group": _("Overview"),
        "menu": _("Dashboard"),
        "redirect": reverse("vertex-overview"),
        "accessibility": "vertex.sidebar.overview_accessibility",
    },
    {
        "group": _("Overview"),
        "menu": _("Projects"),
        "redirect": reverse("vertex-projects"),
        "accessibility": "vertex.sidebar.projects_accessibility",
    },
    {
        "group": _("Overview"),
        "menu": _("Status Updates"),
        "redirect": reverse("vertex-status"),
        "accessibility": "vertex.sidebar.status_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("Reviews"),
        "redirect": reverse("vertex-reviews"),
        "accessibility": "vertex.sidebar.reviews_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("Meeting Minutes"),
        "redirect": reverse("vertex-minutes"),
        "accessibility": "vertex.sidebar.minutes_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("Feedback"),
        "redirect": reverse("vertex-feedback"),
        "accessibility": "vertex.sidebar.feedback_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("My Performance"),
        "redirect": reverse("vertex-my-performance"),
        "accessibility": "vertex.sidebar.my_performance_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("Performance Reports"),
        "redirect": reverse("vertex-performance"),
        "accessibility": "vertex.sidebar.performance_accessibility",
    },
    {
        "group": _("Review & Growth"),
        "menu": _("Improvement Plans"),
        "redirect": reverse("vertex-pip"),
        "accessibility": "vertex.sidebar.pip_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Appraisals"),
        "redirect": reverse("vertex-appraisals"),
        "accessibility": "vertex.sidebar.appraisals_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Goals"),
        "redirect": reverse("vertex-goals"),
        "accessibility": "vertex.sidebar.goals_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Appraisal Cycles"),
        "redirect": reverse("vertex-cycles"),
        "accessibility": "vertex.sidebar.cycles_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Promotion & Hike"),
        "redirect": reverse("vertex-promotions"),
        "accessibility": "vertex.sidebar.promotions_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Learning"),
        "redirect": reverse("vertex-training"),
        "accessibility": "vertex.sidebar.training_accessibility",
    },
    {
        "group": _("Performance"),
        "menu": _("Talent Analytics"),
        "redirect": reverse("vertex-analytics"),
        "accessibility": "vertex.sidebar.analytics_accessibility",
    },
    {
        "group": _("People & Resources"),
        "menu": _("Resource Visibility"),
        "redirect": reverse("vertex-resources"),
        "accessibility": "vertex.sidebar.resources_accessibility",
    },
    {
        "group": _("People & Resources"),
        "menu": _("Hiring Requests"),
        "redirect": reverse("vertex-hiring"),
        "accessibility": "vertex.sidebar.hiring_accessibility",
    },
    {
        "group": _("People & Resources"),
        "menu": _("Expenses"),
        "redirect": reverse("vertex-expenses"),
        "accessibility": "vertex.sidebar.expenses_accessibility",
    },
    {
        "group": _("People & Resources"),
        "menu": _("Reports"),
        "redirect": reverse("vertex-reports"),
        "accessibility": "vertex.sidebar.reports_accessibility",
    },
]


def projects_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_project")


def reviews_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_reviewrequest")


def minutes_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_meetingminute")


def status_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_statusupdate")


def hiring_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_resourcerequest")


def resources_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_resourcevisibility")


def feedback_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_feedback")


def performance_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_performancereport")


def pip_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_pip")


def my_performance_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_myperformance")


def cycles_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisalcycle")


def appraisal_forms_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisalformtemplate")


def scheduled_notices_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_schedulednotice")


def appraisals_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_appraisal")


def goals_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_goal")


def promotions_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_promotion")


def training_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_trainingrecommendation")


def expenses_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_expense")


def expense_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_expensesetting")


def overview_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_vertexdashboard")


def analytics_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_talentanalytics")


def reports_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("vertex.view_managementreport")


@settings_menu.register
class VertexSettings:
    """Settings > Vertex: where the appraisal form templates and the expense settings are managed."""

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
            "label": _("Vertex Expense"),
            "url": reverse_lazy("vertex-expense-settings"),
            "accessibility": expense_settings_accessibility,
        },
        {
            "label": _("Scheduled Notices"),
            "url": reverse_lazy("vertex-scheduled-notices"),
            "accessibility": scheduled_notices_accessibility,
        },
    ]
