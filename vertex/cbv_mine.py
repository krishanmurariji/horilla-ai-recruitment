"""
vertex/cbv_mine.py

The My Performance pages. My Appraisals, My Goals and My Learning are the team lists (same columns,
actions, filters and row rules) narrowed to the person's own records, without the Employee column or
the buttons that assign work to others. My Improvement Plans shows the plans as cards with only what
the employee may read, the same as My Summary: never HR's review notes.
"""

from typing import Any

from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required as login_required_fn
from horilla.decorators import permission_required as permission_required_fn
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required, permission_required
from vertex import access
from vertex.cbv_appraisals import (
    AppraisalsList,
    AppraisalsNavView,
    AppraisalsView,
    GoalFormView,
    GoalsList,
    GoalsNavView,
    GoalsView,
    _create_attrs,
)
from vertex.cbv_promotions import TrainingList, TrainingNavView, TrainingView
from vertex.forms_appraisals import MyGoalForm


class _MinePage:
    """The page shell of a list; it loads the nav named by ``nav_name`` instead of the team one."""

    nav_name = ""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["nav_name"] = self.nav_name
        return context


class _MineNav:
    """Searches the "mine" list, and has no create or suggest button: those act on other people."""

    list_name = ""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(self.list_name)
        self.create_attrs = ""
        self.extra_buttons = ""


class _MineList:
    """Only the person's own rows; the Employee column would name them on every row."""

    list_name = ""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(self.list_name)

    def get_queryset(self):
        me = access.employee_of(self.request.user)
        queryset = super().get_queryset()
        return queryset.filter(employee=me) if me else queryset.none()

    @cached_property
    def columns(self):
        return [column for column in super().columns if column[1] != "get_employee_name"]


# ---- My Appraisals --------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_appraisal"), name="dispatch")
class MyAppraisalsView(_MinePage, AppraisalsView):
    nav_name = "vertex-my-appraisal-nav"


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_appraisal"), name="dispatch")
class MyAppraisalsNavView(_MineNav, AppraisalsNavView):
    nav_title = _("My Appraisals")
    list_name = "vertex-my-appraisal-list"


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_appraisal"), name="dispatch")
class MyAppraisalsList(_MineList, AppraisalsList):
    list_name = "vertex-my-appraisal-list"


# ---- My Goals -------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_goal"), name="dispatch")
class MyGoalsView(_MinePage, GoalsView):
    nav_name = "vertex-my-goal-nav"


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_goal"), name="dispatch")
class MyGoalsNavView(_MineNav, GoalsNavView):
    nav_title = _("My Goals")
    list_name = "vertex-my-goal-list"
    group_by_fields = ["status", "cycle", "category"]
    create_label = _("Assign goal to myself")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if access.can_set_own_goal(self.request.user):
            self.create_attrs = _create_attrs("vertex-my-goal-new")


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_goal"), name="dispatch")
class MyGoalsList(_MineList, GoalsList):
    list_name = "vertex-my-goal-list"


@method_decorator(login_required, name="dispatch")
class MyGoalFormView(GoalFormView):
    """A goal for yourself. Editing it later uses the ordinary goal form (``access.can_edit_goal``)."""

    form_class = MyGoalForm
    new_display_title = _("Assign goal to myself")

    def dispatch(self, request, *args, **kwargs):
        if not access.can_set_own_goal(request.user):
            return handle_no_permission(request)
        return super(GoalFormView, self).dispatch(request, *args, **kwargs)


# ---- My Learning ----------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_trainingrecommendation"), name="dispatch")
class MyTrainingView(_MinePage, TrainingView):
    nav_name = "vertex-my-training-nav"


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_trainingrecommendation"), name="dispatch")
class MyTrainingNavView(_MineNav, TrainingNavView):
    nav_title = _("My Learning")
    list_name = "vertex-my-training-list"
    group_by_fields = ["status", "source"]


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_trainingrecommendation"), name="dispatch")
class MyTrainingList(_MineList, TrainingList):
    list_name = "vertex-my-training-list"


# ---- My Improvement Plans -------------------------------------------------


@login_required_fn
@permission_required_fn("vertex.view_myperformance")
def my_improvement_plans(request):
    return render(request, "vertex/my_improvement_plans.html", {"pips": access.my_pips(request.user)})
