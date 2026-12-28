"""
vertex/cbv_self_feedback.py

Self feedback on Ariel HR's list / filter / modal framework: My Performance > My Self Feedback (the person's own) and
Performance > Self Feedback (what others submitted, for HR and, when they may read it, reporting managers). The
detail page, the workflow actions and the settings page are in vertex/views_self_feedback.py.
"""

from typing import Any

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required
from horilla_views.generic.cbv.views import (
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    TemplateView,
)
from vertex import access
from vertex.cbv import VertexModal, _filter_indications
from vertex.filters import SelfFeedbackFilter
from vertex.forms_performance import SelfFeedbackForm, self_feedback_periods
from vertex.models import SelfFeedback, SelfFeedbackStatus
from vertex.views_self_feedback import submit_self_feedback


class _Allowed:
    """Opens the page only for whom ``allowed`` says so."""

    allowed = staticmethod(access.reads_others_self_feedback)

    def dispatch(self, request, *args, **kwargs):
        if not self.allowed(request.user):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)


def can_edit_self_feedback_row(request, instance, *args, **kwargs):
    return access.can_edit_self_feedback(request.user, instance)


# ---- Performance > Self Feedback: other people's --------------------------


@method_decorator(login_required, name="dispatch")
class SelfFeedbackView(_Allowed, TemplateView):
    template_name = "vertex/cbv/self_feedback.html"
    nav_name = "vertex-self-feedback-nav"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["nav_name"] = self.nav_name
        return context


@method_decorator(login_required, name="dispatch")
class SelfFeedbackNavView(_Allowed, HorillaNavView):
    nav_title = _("Self Feedback")
    filter_form_context_name = "form"
    filter_instance = SelfFeedbackFilter()
    search_swap_target = "#listContainer"
    group_by_fields = ["period", "status"]
    filter_body_template = "vertex/cbv/self_feedback_filter.html"
    hide_actions_button = True
    list_name = "vertex-self-feedback-list"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(self.list_name)


@method_decorator(login_required, name="dispatch")
class SelfFeedbackList(_Allowed, HorillaListView):
    model = SelfFeedback
    filter_class = SelfFeedbackFilter
    bulk_select_option = False
    quick_export = False
    list_name = "vertex-self-feedback-list"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(self.list_name)

    def get_queryset(self):
        """Everyone's this person may read, but not their own: that is on their own page."""
        queryset = super().get_queryset()
        visible = access.visible_self_feedback(self.request.user).exclude(
            employee=access.employee_of(self.request.user)
        )
        return queryset.filter(pk__in=visible.values("pk")).select_related("employee").prefetch_related("answers")

    @cached_property
    def columns(self):
        return [
            (_("Employee"), "get_employee_name"),
            (_("Quarter"), "period"),
            (_("Self rating"), "get_average_display"),
            (_("Status"), "get_status_html"),
            (_("Submitted"), "get_submitted_display"),
        ]

    @cached_property
    def sortby_mapping(self):
        return [(_("Quarter"), "period"), (_("Submitted"), "submitted_at")]

    row_status_indications = _filter_indications("status", SelfFeedbackStatus.choices)
    row_status_class = "status-{status}"
    row_attrs = """ {redirect} """
    actions_menu = True
    actions = [
        {
            "action": _("Open"),
            "icon": "open-outline",
            "attrs": """onclick="event.preventDefault();window.location.href='{get_absolute_url}'" """,
        },
        {
            "action": _("Edit"),
            "icon": "create-outline",
            "accessibility": "vertex.cbv_self_feedback.can_edit_self_feedback_row",
            "attrs": """
                hx-get='{get_update_url}'
                hx-target='#genericModalBody'
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """,
        },
    ]


# ---- My Performance > My Self Feedback ------------------------------------


@method_decorator(login_required, name="dispatch")
class MySelfFeedbackView(SelfFeedbackView):
    allowed = staticmethod(access.can_open_self_feedback)
    nav_name = "vertex-my-self-feedback-nav"

    def get_context_data(self, **kwargs):
        from vertex import feedback_forms

        context = super().get_context_data(**kwargs)
        context["switched_off"] = not feedback_forms.self_feedback_on()
        return context


@method_decorator(login_required, name="dispatch")
class MySelfFeedbackNavView(SelfFeedbackNavView):
    allowed = staticmethod(access.can_open_self_feedback)
    nav_title = _("My Self Feedback")
    list_name = "vertex-my-self-feedback-list"
    create_label = _("Write self feedback")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        user = self.request.user
        # nothing to start when this quarter's and last quarter's are both there already
        if access.can_write_self_feedback(user) and self_feedback_periods(access.employee_of(user)):
            self.create_attrs = f"""
                onclick = "event.stopPropagation();"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-target="#genericModalBody"
                hx-get="{reverse('vertex-self-feedback-new')}"
            """


@method_decorator(login_required, name="dispatch")
class MySelfFeedbackList(SelfFeedbackList):
    allowed = staticmethod(access.can_open_self_feedback)
    list_name = "vertex-my-self-feedback-list"

    def get_queryset(self):
        return (
            HorillaListView.get_queryset(self)
            .filter(employee=access.employee_of(self.request.user))
            .prefetch_related("answers")
        )

    @cached_property
    def columns(self):
        return [column for column in super().columns if column[1] != "get_employee_name"]


@method_decorator(login_required, name="dispatch")
class SelfFeedbackFormView(VertexModal, HorillaFormView):
    """Modal: write about your own quarter, or change a draft or one that was sent back."""

    model = SelfFeedback
    form_class = SelfFeedbackForm
    new_display_title = _("Self feedback")

    def dispatch(self, request, *args, **kwargs):
        pk = kwargs.get("pk")
        if pk:
            found = access.visible_self_feedback(request.user).filter(pk=pk).first()
            allowed = found is not None and access.can_edit_self_feedback(request.user, found)
        else:
            allowed = access.can_write_self_feedback(request.user) and bool(
                self_feedback_periods(access.employee_of(request.user))
            )
        if not allowed:
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        self.form_class.verbose_name = _("Self feedback")
        return context

    def form_valid(self, form):
        submit = form.cleaned_data.get("submit_now")
        try:
            with transaction.atomic():
                self_feedback = form.save(commit=False)
                if not self_feedback.pk:
                    self_feedback.employee = access.employee_of(self.request.user)
                self_feedback.save()
                form.store_answers(self_feedback)
        except IntegrityError:  # the same quarter was saved a moment ago, in another tab or by a double click
            form.add_error("period", _("You already have self feedback for this quarter."))
            return self.form_invalid(form)
        if submit:
            submit_self_feedback(self.request, self_feedback)
        else:
            messages.success(self.request, _("Draft saved. Only you can see it until you submit it."))
        return self.HttpResponse(f"<script>window.location.href='{self_feedback.get_absolute_url()}'</script>")
