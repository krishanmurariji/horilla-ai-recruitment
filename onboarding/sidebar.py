"""
onboarding/sidebar.py

To set Horilla sidebar for onboarding
"""

from django.contrib.auth.context_processors import PermWrapper
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from onboarding.templatetags.onboardingfilters import is_taskmanager

MENU = _("Onboarding")
ACCESSIBILITY = "onboarding.sidebar.menu_accessibilty"
IMG_SRC = "images/ui/rocket.svg"

SUBMENUS = [
    {
        "menu": _("Dashboard"),
        "redirect": reverse("onboarding-dashboard"),
    },
    {
        "menu": _("My Tasks"),
        "redirect": reverse("my-checklist-tasks"),
    },
    # Retired from the menu - legacy Kanban pipeline, kept fully working
    # (code/views/models untouched) but not offered to anyone anymore.
    # {
    #     "menu": _("Onboarding Tasks"),
    #     "redirect": reverse("cbv-pipeline-onboarding") + "?closed=false",
    #     "accessibility": "onboarding.sidebar.onboarding_view_accessibility",
    # },
    {
        "menu": _("Candidates"),
        "redirect": reverse("candidates-view"),
        "accessibility": "onboarding.sidebar.candidates_view_accessibility",
    },
    {
        "menu": _("Task Templates"),
        "redirect": reverse("task-template-list"),
        "accessibility": "onboarding.sidebar.task_templates_view_accessibility",
    },
]


def menu_accessibilty(
    request, _menu: str = "", user_perms: PermWrapper = [], *args, **kwargs
) -> bool:
    return (
        "recruitment" in user_perms
        or "onboarding" in user_perms
        or is_taskmanager(request.user)
    )


def onboarding_view_accessibility(
    request, _submenu: dict = {}, user_perms: PermWrapper = [], *args, **kwargs
) -> bool:
    return request.user.has_perm("onboarding.view_onboardingstage") or is_taskmanager(
        request.user
    )


def candidates_view_accessibility(
    request, _submenu: dict = {}, user_perms: PermWrapper = [], *args, **kwargs
) -> bool:
    return request.user.has_perm("onboarding.view_onboardingcandidate")


def task_templates_view_accessibility(
    request, _submenu: dict = {}, user_perms: PermWrapper = [], *args, **kwargs
) -> bool:
    return request.user.has_perm("onboarding.view_tasktemplate")
