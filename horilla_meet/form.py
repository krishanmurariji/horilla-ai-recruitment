from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm, forms
from base.integration_ui import IntegrationFormMixin, absolute_url
from horilla_meet.models import *
from recruitment.models import Candidate


class GoogleCloudCredentialForm(IntegrationFormMixin, ModelForm):
    logo = "meet"
    title_new = _("Add Google app")
    title_edit = _("Edit Google app")
    subtitle = _("The OAuth client employees sign in through to create Google Meet links.")
    sections = [
        (_("Account"), ["company_id"], False),
        (_("App credentials"), ["client_id", "project_id", "client_secret"], False),
        (_("Advanced"), ["redirect_uris"], True),
    ]
    mono_fields = ("client_id", "project_id", "client_secret", "redirect_uris")
    wide_fields = ("client_secret", "redirect_uris", "company_id")

    class Meta:
        model = GoogleCloudCredential
        fields = "__all__"
        widgets = {
            "client_secret": forms.PasswordInput(render_value=False),
            "redirect_uris": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_for_integration_page()
        self.fields["company_id"].label = _("Company")
        self.fields["company_id"].empty_label = _("All companies")
        self.fields["company_id"].help_text = _("Employees of this company sign in through this app.")
        self.fields["client_id"].label = _("Client ID")
        self.fields["project_id"].label = _("Project ID")
        self.fields["project_id"].help_text = _("Optional.")
        self.fields["client_secret"].label = _("Client secret")
        self.fields["redirect_uris"].label = _("Redirect URIs")
        self.fields["redirect_uris"].help_text = _("Comma separated. Add the same addresses in Google Cloud under the OAuth client.")
        if not self.instance.pk and not self.initial.get("redirect_uris"):
            self.initial["redirect_uris"] = absolute_url("/meet/auth-callback/")
        self.fields["client_id"].widget.attrs["placeholder"] = "1234567890-abc.apps.googleusercontent.com"
        if self.instance.pk:
            self.fields["client_secret"].required = False
            self.fields["client_secret"].help_text = _(
                "Leave blank to keep the current secret unchanged."
            )

    def clean_client_secret(self):
        value = self.cleaned_data.get("client_secret")
        if not value and self.instance.pk:
            return self.instance.client_secret
        return value


class GoogleMeetingForm(ModelForm):
    attendees = forms.MultipleChoiceField(choices=[], widget=forms.SelectMultiple)

    class Meta:
        model = GoogleMeeting
        fields = ["title", "description", "start_time", "duration", "attendees"]
        widgets = {
            "start_time": forms.DateTimeInput(
                attrs={"type": "datetime-local", "class": "form-control oh-input"}
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        employees = [
            (emp.get_mail(), emp.get_full_name()) for emp in Employee.objects.all()
        ]
        candidates = [(cand.get_mail(), cand.name) for cand in Candidate.objects.all()]

        self.fields["attendees"].choices = [
            ("Employees", employees),
            ("Candidates", candidates),
        ]
