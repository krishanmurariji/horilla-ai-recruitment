"""
vertex/forms_bills.py

Forms of Bills & Invoices: the bill's details (entered by hand or checked after the document was read),
"Mark as paid", and the due-date alert settings (Settings > Vertex > Bill Alerts).
"""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from employee.models import Employee
from vertex import bills
from vertex.forms import ModelForm, cap_text
from vertex.models import Bill, PaymentMethod

DESCRIPTION_LIMIT = 500
NOTE_LIMIT = 500
REFERENCE_LIMIT = 100


class PeopleSelect(forms.SelectMultiple):
    """
    Several employees, shown as chips (select2, set up by vertex/modal_form.html for ``data-vm-people``):
    typing finds a person by name, badge id or e-mail, their own or their work address.
    """

    def __init__(self, attrs=None, choices=()):
        super().__init__({"data-vm-people": "", **(attrs or {})}, choices)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        person = getattr(value, "instance", None)
        if person is not None:
            work = getattr(person, "employee_work_info", None)
            emails = [person.email, getattr(work, "email", "") or ""]
            option["attrs"]["data-email"] = " ".join(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
        return option


class BillForm(ModelForm):
    """The bill's own details. The document is optional: a bill can be entered by hand and its file added later."""

    document_file = forms.FileField(
        label=_("Bill / invoice document"), required=False,
        help_text=_("PDF, PNG or JPG, up to 10 MB. A new file replaces the old one."),
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg,.jpeg"}),
    )

    class Meta:
        model = Bill
        fields = [
            "vendor_name", "vendor_gstin", "bill_number", "bill_date", "due_date", "category",
            "subtotal", "tax_amount", "total_amount", "description",
        ]
        widgets = {
            "bill_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vendor_name"].required = True
        self.fields["total_amount"].required = True
        self.fields["vendor_gstin"].widget.attrs["placeholder"] = "22AAAAA0000A1Z5"
        self.fields["vendor_gstin"].help_text = _("15 characters, optional.")
        self.fields["due_date"].help_text = _("Alerts are sent before this date and while the bill stays unpaid.")
        cap_text(self, "description", DESCRIPTION_LIMIT)
        for name in ("bill_date", "due_date"):
            # the base form puts today in every date: a bill's dates come from the bill or stay empty
            if not (self.instance and getattr(self.instance, name)):
                self.initial[name] = None
                self.fields[name].initial = None

    def clean_vendor_name(self):
        value = self.cleaned_data["vendor_name"].strip()
        if not value:
            raise forms.ValidationError(_("Enter the vendor."))
        return value

    def clean_vendor_gstin(self):
        value = "".join(self.cleaned_data.get("vendor_gstin", "").split()).upper()
        if value and not bills.GSTIN.match(value):
            raise forms.ValidationError(_("A GSTIN has 15 characters, like 22AAAAA0000A1Z5."))
        return value

    def clean_bill_number(self):
        return self.cleaned_data.get("bill_number", "").strip()

    def clean_document_file(self):
        upload = self.cleaned_data.get("document_file")
        if upload:
            try:
                bills.check_document(upload)
            except bills.BillError as error:
                raise forms.ValidationError(str(error))
        return upload

    def clean(self):
        cleaned = super().clean()
        bill_date, due_date = cleaned.get("bill_date"), cleaned.get("due_date")
        if bill_date and due_date and due_date < bill_date:
            self.add_error("due_date", _("The due date cannot be before the bill date."))
        if bill_date and bill_date > timezone.localdate():
            self.add_error("bill_date", _("The bill date cannot be in the future."))
        return cleaned


class BillPaymentForm(forms.Form):
    """Modal: the payment of a bill, without who paid it (the audit trail keeps that)."""

    vm_icon = "cash-outline"
    vm_hint = "When and how the bill was paid."
    vm_add_another = False
    vm_submit = _("Mark as paid")
    cols = {"paid_on": 6, "payment_mode": 6, "payment_reference": 12, "payment_note": 12}
    verbose_name = _("Mark as paid")

    paid_on = forms.DateField(
        label=_("Paid on"), widget=forms.DateInput(attrs={"type": "date", "class": "oh-input w-100"}, format="%Y-%m-%d"),
    )
    payment_mode = forms.ChoiceField(
        label=_("Payment mode"), choices=PaymentMethod.choices,
        widget=forms.Select(attrs={"class": "oh-select oh-select-2 w-100"}),
    )
    payment_reference = forms.CharField(
        label=_("Payment reference"), required=False, max_length=REFERENCE_LIMIT,
        help_text=_("UTR, cheque or transaction number"),
        widget=forms.TextInput(attrs={"class": "oh-input w-100", "maxlength": REFERENCE_LIMIT}),
    )
    payment_note = forms.CharField(
        label=_("Note (optional)"), required=False, max_length=NOTE_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "maxlength": NOTE_LIMIT, "class": "oh-input w-100"}),
    )

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance
        self.fields["paid_on"].initial = timezone.localdate()

    def clean_paid_on(self):
        value = self.cleaned_data["paid_on"]
        if value > timezone.localdate():
            raise forms.ValidationError(_("The payment date cannot be in the future."))
        return value

    def clean_payment_reference(self):
        return self.cleaned_data.get("payment_reference", "").strip()


class BillAlertSettingsForm(forms.Form):
    """Modal: whether the due-date alerts go out, and when."""

    vm_icon = "notifications-outline"
    vm_hint = "Each alert goes in the bell and by e-mail to the person who entered the bill, and to the people picked below."
    vm_add_another = False
    vm_submit = _("Save settings")
    cols = {"alerts_on": 12, "alert_time": 12, "days_before": 12, "overdue_every": 12, "also_to": 12}

    alerts_on = forms.BooleanField(
        label=_("Send due-date alerts"), required=False,
        help_text=_("Switch off to stop every bill alert. Nothing is lost: they start again when switched back on."),
    )
    alert_time = forms.TimeField(
        label=_("Send at"), input_formats=["%H:%M", "%H:%M:%S"],
        widget=forms.TimeInput(attrs={"type": "time", "class": "oh-input w-100"}, format="%H:%M"),
        help_text=_("The time of day the alerts go out, within 15 minutes after it."),
    )
    verbose_name = _("Bill alert settings")

    days_before = forms.CharField(
        label=_("Alert this many days before the due date"), required=False, max_length=40,
        help_text=_("Comma separated, for example 7,3,1. An alert is also sent on the due date."),
        widget=forms.TextInput(attrs={"class": "oh-input w-100", "maxlength": 40}),
    )
    overdue_every = forms.IntegerField(
        label=_("While overdue, remind every (days)"), min_value=1, max_value=30,
        widget=forms.NumberInput(attrs={"class": "oh-input w-100"}),
    )
    also_to = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(), required=False, label=_("Also send alerts to"),
        widget=PeopleSelect(attrs={"data-placeholder": _("Search by name or e-mail")}),
        help_text=_(
            "Optional, for example the accounts team. Each person gets the alerts of the bills they can open: "
            "for every bill, they need Bills (all) to view."
        ),
    )

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance
        days, every = bills.alert_settings()
        self.fields["alerts_on"].initial = bills.alerts_on()
        self.fields["alert_time"].initial = bills.alert_time()
        self.fields["days_before"].initial = ",".join(str(d) for d in days)
        self.fields["overdue_every"].initial = every
        self.fields["also_to"].queryset = (
            Employee.objects.filter(is_active=True)
            .select_related("employee_work_info")
            .order_by("employee_first_name", "employee_last_name")
        )
        self.fields["also_to"].initial = list(bills.alert_also_to())

    def clean_days_before(self):
        text = self.cleaned_data.get("days_before", "")
        parts = [part.strip() for part in text.split(",") if part.strip()]
        if any(not part.isdigit() or not 1 <= int(part) <= 60 for part in parts):
            raise forms.ValidationError(_("Use whole numbers from 1 to 60, separated by commas."))
        return bills.parse_alert_days(text)
