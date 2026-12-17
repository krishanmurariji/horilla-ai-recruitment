"""
vertex/views_bills.py

The pages of Bills & Invoices outside the list: "Add bill" (upload a document, or type the details), the
form with the document beside it (filled in by the reading, for a person to check), the bill's own page,
the document itself (only for people who can see the bill), marking a bill cancelled or discarding a draft,
and Settings > Vertex > Bill Alerts.
"""

import os

from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.clickjacking import xframe_options_sameorigin

from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from horilla.post_only import post_only
from vertex import access, audit, bills
from vertex.forms_bills import BillForm
from vertex.cbv import RELOAD_PAGE
from vertex.models import BillReading, BillStatus

KINDS = {"pdf": "application/pdf", "png": "image/png", "jpeg": "image/jpeg"}


def _bill_or_404(request, pk):
    bill = access.visible_bills(request.user).filter(pk=pk).first()
    if bill is None:
        raise Http404
    return bill


def _reading_state(bill):
    """("reading" | "failed" | "", the message to show when it failed)."""
    if bill is None:
        return "", ""
    if bill.reading == BillReading.READING:
        if not bills.reading_is_stuck(bill):
            return "reading", ""
        return "failed", _("The reading did not finish. Enter the details by hand or read the document again.")
    if bill.reading == BillReading.FAILED:
        return "failed", bill.reading_error or _("The document could not be read. Enter the details by hand.")
    return "", ""


def _form_page(request, form, bill=None):
    state, error = _reading_state(bill)
    return render(
        request,
        "vertex/bill_form.html",
        {
            "form": form,
            "bill": bill,
            "reading": state == "reading",
            "reading_failed": state == "failed",
            "reading_error": error,
            "filled": set(bill.filled_fields or []) if bill else set(),
            "warnings": bills.warnings_for(bill) if bill and bill.pk else [],
            "can_discard": bool(bill and bill.pk and access.can_discard_bill(request.user, bill)),
        },
    )


@transaction.atomic
def _save(request, form):
    bill = form.save(commit=False)
    if bill.pk is None:
        bill.created_by = access.employee_of(request.user)
    upload = form.cleaned_data.get("document_file")
    if upload:
        bills.attach_document(bill, upload)
    bills.save_details(bill)
    return bill


@login_required
@permission_required("vertex.add_bill")
def bill_new(request):
    """Add a bill: the details typed in (the document is optional); the upload box posts to bill_upload."""
    if not access.can_add_bill(request.user):
        return handle_no_permission(request)
    form = BillForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        bill = _save(request, form)
        messages.success(request, _("Bill saved."))
        return redirect(bill.get_absolute_url())
    return _form_page(request, form)


@login_required
@permission_required("vertex.add_bill")
@post_only
def bill_upload(request):
    """Upload a document: a draft bill is made and read in the background; its form opens straight away."""
    if not access.can_add_bill(request.user):
        return handle_no_permission(request)
    upload = request.FILES.get("document")
    if not upload:
        messages.error(request, _("Choose a PDF, PNG or JPG file."))
        return redirect("vertex-bill-new")
    try:
        bill = bills.upload_bill(upload, access.employee_of(request.user))
    except bills.BillError as error:
        messages.error(request, str(error))
        return redirect("vertex-bill-new")
    return redirect(bill.get_edit_url())


@login_required
def bill_edit(request, pk):
    """change_bill, or add_bill for a draft one uploaded oneself: see access.can_edit_bill."""
    bill = _bill_or_404(request, pk)
    if not access.can_edit_bill(request.user, bill):
        return handle_no_permission(request)
    form = BillForm(request.POST or None, request.FILES or None, instance=bill)
    if request.method == "POST" and form.is_valid():
        bill = _save(request, form)
        messages.success(request, _("Bill saved."))
        return redirect(bill.get_absolute_url())
    return _form_page(request, form, bill)


@login_required
@permission_required("vertex.view_bill")
def bill_reading(request, pk):
    """Asked every few seconds while the document is read; once it is done the page reloads with the form filled in."""
    bill = _bill_or_404(request, pk)
    if _reading_state(bill)[0] == "reading":
        return HttpResponse("")
    return HttpResponse(RELOAD_PAGE)


@login_required
@post_only
def bill_read_again(request, pk):
    bill = _bill_or_404(request, pk)
    if not access.can_edit_bill(request.user, bill) or not bill.document:
        return handle_no_permission(request)
    with transaction.atomic():
        bills.start_reading(bill)
    return redirect(bill.get_edit_url())


@login_required
@permission_required("vertex.view_bill")
def bill_detail(request, pk):
    bill = _bill_or_404(request, pk)
    if bill.status == BillStatus.DRAFT and access.can_edit_bill(request.user, bill):
        return redirect(bill.get_edit_url())  # a draft is finished on its form
    return render(
        request,
        "vertex/bill_detail.html",
        {
            "bill": bill,
            "can_edit": access.can_edit_bill(request.user, bill),
            "can_pay": access.can_pay_bill(request.user, bill),
            "can_cancel": access.can_cancel_bill(request.user, bill),
            "can_discard": access.can_discard_bill(request.user, bill),
            "can_open": access.can_open_bill(request.user, bill),
            "warnings": bills.warnings_for(bill) if bill.status == BillStatus.UNPAID else [],
        },
    )


@login_required
@permission_required("vertex.view_bill")
@xframe_options_sameorigin
def bill_document(request, pk):
    """The document, shown on the bill's pages (or downloaded with ?download=1), only to those who see the bill."""
    bill = _bill_or_404(request, pk)
    if not access.can_open_bill(request.user, bill):
        raise Http404
    handle = bill.document.open("rb")
    kind = bills.document_kind(handle.read(8))
    handle.seek(0)
    if kind is None:
        handle.close()
        raise Http404
    name = bill.document_name or f"bill{os.path.splitext(bill.document.name)[1]}"
    download = request.GET.get("download") == "1"
    response = FileResponse(handle, as_attachment=download, filename=name, content_type=KINDS[kind])
    response["X-Content-Type-Options"] = "nosniff"
    if download:
        audit.log_access(bill, "downloaded the bill document")
    return response


@login_required
@permission_required("vertex.change_billcancellation")
@post_only
def bill_cancel(request, pk):
    bill = _bill_or_404(request, pk)
    if not access.can_cancel_bill(request.user, bill):
        return handle_no_permission(request)
    try:
        bills.cancel(bill)
    except bills.BillError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, _("Bill marked as cancelled. It stays in the list and gets no more alerts."))
    return redirect(bill.get_absolute_url())


@login_required
@permission_required("vertex.change_billalertsetting")
def bill_alert_settings(request):
    """Settings > Vertex > Bill Alerts: the one permission (Bill alert settings) both shows and changes them."""
    from vertex.jobs import BILL_ALERTS_FROM_HOUR

    days, every = bills.alert_settings()
    # each picked person, and what they get: the alerts of the bills they can open, every bill only with Bills (all)
    also_to = []
    for person in bills.alert_also_to().select_related("employee_user_id"):
        user = person.employee_user_id
        if user is None or not user.has_perm("vertex.view_bill"):
            reach = "none"
        elif access.sees_all_bills(user):
            reach = "all"
        else:
            reach = "own"
        also_to.append((person, reach))
    return render(
        request,
        "vertex/bill_alert_settings.html",
        {
            "alerts_on": bills.alerts_on(), "days": days, "every": every, "also_to": also_to,
            "hour": f"{BILL_ALERTS_FROM_HOUR:02d}:00",
        },
    )


@login_required
@permission_required("vertex.delete_bill")
@post_only
def bill_discard(request, pk):
    bill = _bill_or_404(request, pk)
    if not access.can_discard_bill(request.user, bill):
        return handle_no_permission(request)
    bills.discard(bill)
    messages.success(request, _("Draft discarded."))
    return redirect("vertex-bills")

