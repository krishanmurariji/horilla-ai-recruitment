"""
vertex/cbv_bills.py

Bills & Invoices on Ariel HR's list / filter / modal framework: the list with its summary strip, and the
"Mark as paid" and alert-settings modals. The create / edit page (with the document beside the form), the
bill's page and the document itself are in vertex/views_bills.py; the rules are in vertex/bills.py.
"""

from typing import Any

from django.contrib import messages
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv.views import (
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    TemplateView,
)
from vertex import access, bills
from vertex.cbv import RELOAD_PAGE, VertexModal, _filter_indications
from vertex.cbv_appraisals import _modal_attrs
from vertex.filters import BillFilter
from vertex.forms_bills import BillAlertSettingsForm, BillPaymentForm
from vertex.models import Bill, rupees


def can_edit_row(request, instance, *args, **kwargs):
    return access.can_edit_bill(request.user, instance)


def can_pay_row(request, instance, *args, **kwargs):
    return access.can_pay_bill(request.user, instance)


def can_open_document_row(request, instance, *args, **kwargs):
    return access.can_open_bill(request.user, instance)


def manages_all_bills(user):
    return access.sees_all_bills(user) and user.has_perm("vertex.change_bill")


STATUS_DOTS = [
    ("draft", _("Draft"), "#6b7280"),
    ("unpaid", _("Unpaid"), "#3b82f6"),
    ("overdue", _("Overdue"), "#dc2626"),
    ("paid", _("Paid"), "#16a34a"),
    ("cancelled", _("Cancelled"), "#9ca3af"),
]


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_bill"), name="dispatch")
class BillsView(TemplateView):
    template_name = "vertex/cbv/bills.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        summary = access.bill_summary(self.request.user)
        context["summary"] = summary
        context["money"] = {key: rupees(value or 0) for key, value in summary.items() if key.endswith("_amount")}
        context["status_dots"] = STATUS_DOTS
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_bill"), name="dispatch")
class BillsNavView(HorillaNavView):
    nav_title = _("Bills & Invoices")
    filter_form_context_name = "form"
    filter_instance = BillFilter()
    search_swap_target = "#listContainer"
    group_by_fields = ["status", "category", "payment_mode"]
    filter_body_template = "vertex/cbv/bill_filter.html"
    hide_actions_button = True
    create_label = _("Add bill")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("vertex-bill-list")
        if access.can_add_bill(self.request.user):
            self.create_attrs = f"""onclick="event.preventDefault();window.location.href='{reverse("vertex-bill-new")}'" """
        if manages_all_bills(self.request.user):
            self.extra_buttons = (
                '<button type="button" class="px-4 py-2 border border-gray-300 text-gray-700 rounded-md text-xs flex items-center gap-2 hover:bg-gray-100 transition duration-300 cursor-pointer" '
                f'hx-get="{reverse("vertex-bill-alerts")}" hx-target="#genericModalBody" '
                'data-toggle="oh-modal-toggle" data-target="#genericModal">'
                '<ion-icon name="notifications-outline"></ion-icon>'
                f'{_("Alert settings")}</button>'
            )


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("vertex.view_bill"), name="dispatch")
class BillsList(HorillaListView):
    model = Bill
    filter_class = BillFilter
    bulk_select_option = False
    quick_export = False

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset.filter(pk__in=access.visible_bills(self.request.user).values("pk")).select_related(
            "created_by"
        )

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("vertex-bill-list")

    @cached_property
    def columns(self):
        return [
            (_("Vendor"), "get_vendor_display"),
            (_("Bill no."), "get_bill_number_display"),
            (_("Bill date"), "get_bill_date_display"),
            (_("Due date"), "get_due_display"),
            (_("Amount"), "get_total_display"),
            (_("Status"), "get_status_html"),
            (_("Paid by"), "get_payment_display"),
        ]

    @cached_property
    def sortby_mapping(self):
        return [
            (_("Due date"), "due_date"), (_("Bill date"), "bill_date"), (_("Amount"), "total_amount"),
            (_("Created"), "created_at"),
        ]

    row_status_indications = _filter_indications("status", [(key, label) for key, label, _colour in STATUS_DOTS])
    row_status_class = "status-{get_status_key}"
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
            "accessibility": "vertex.cbv_bills.can_edit_row",
            "attrs": """onclick="event.preventDefault();window.location.href='{get_edit_url}'" """,
        },
        {
            "action": _("Mark as paid"),
            "icon": "cash-outline",
            "accessibility": "vertex.cbv_bills.can_pay_row",
            "attrs": _modal_attrs("{get_pay_url}"),
        },
        {
            "action": _("Download document"),
            "icon": "download-outline",
            "accessibility": "vertex.cbv_bills.can_open_document_row",
            "attrs": """onclick="event.preventDefault();window.location.href='{get_document_url}?download=1'" """,
        },
    ]


@method_decorator(login_required, name="dispatch")
class BillPayFormView(VertexModal, HorillaFormView):
    """Modal: mark an unpaid bill paid with its date, mode and reference."""

    model = Bill
    form_class = BillPaymentForm

    def dispatch(self, request, *args, **kwargs):
        bill = access.visible_bills(request.user).filter(pk=kwargs.get("pk")).first()
        if bill is None or not access.can_pay_bill(request.user, bill):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        bill = access.visible_bills(self.request.user).get(pk=self.kwargs["pk"])
        try:
            bills.mark_paid(
                bill, form.cleaned_data["paid_on"], form.cleaned_data["payment_mode"],
                form.cleaned_data["payment_reference"], form.cleaned_data["payment_note"],
            )
        except bills.BillError as error:
            messages.error(self.request, str(error))
        else:
            messages.success(self.request, _("Bill marked as paid."))
        return self.HttpResponse(RELOAD_PAGE)


@method_decorator(login_required, name="dispatch")
class BillAlertSettingsFormView(VertexModal, HorillaFormView):
    """Modal: the days before the due date that get an alert, and how often an overdue bill is reminded."""

    model = Bill
    form_class = BillAlertSettingsForm
    new_display_title = _("Bill alert settings")

    def dispatch(self, request, *args, **kwargs):
        if not manages_all_bills(request.user):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return None

    def form_valid(self, form):
        bills.save_alert_settings(form.cleaned_data["days_before"], form.cleaned_data["overdue_every"])
        messages.success(self.request, _("Alert settings saved."))
        return self.HttpResponse(RELOAD_PAGE)
