"""
outlook_auth/forms.py
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm
from base.integration_ui import IntegrationFormMixin, absolute_url
from outlook_auth import models


class OutlookServerForm(IntegrationFormMixin, ModelForm):
    """
    OutlookServerForm
    """

    class Meta:
        """
        Meta
        """

        model = models.AzureApi
        fields = "__all__"
        widgets = {
            "outlook_client_secret": forms.PasswordInput(render_value=False),
        }

    logo = "outlook"
    title_new = _("Add mailbox")
    title_edit = _("Edit mailbox")
    subtitle = _("A Microsoft 365 mailbox HRMS sends mail and creates Teams meetings from.")
    sections = [
        (_("Mailbox"), ["outlook_display_name", "outlook_email", "company", "is_primary"], False),
        (_("App credentials"), ["outlook_client_id", "outlook_tenant_id", "outlook_client_secret"], False),
        (
            _("Advanced"),
            ["outlook_redirect_uri", "outlook_authorization_url", "outlook_token_url", "outlook_api_endpoint"],
            True,
        ),
    ]
    mono_fields = (
        "outlook_client_id", "outlook_tenant_id", "outlook_client_secret", "outlook_redirect_uri",
        "outlook_authorization_url", "outlook_token_url", "outlook_api_endpoint",
    )
    wide_fields = ("outlook_client_secret",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_for_integration_page()
        labels = {
            "outlook_display_name": _("Display name"),
            "outlook_client_secret": _("Client secret"),
            "outlook_email": _("Mailbox email"),
            "is_primary": _("Primary mailbox"),
            "outlook_client_id": _("Application (client) ID"),
            "outlook_tenant_id": _("Directory (tenant) ID"),
            "outlook_redirect_uri": _("Redirect URI"),
            "outlook_authorization_url": _("Authorization endpoint"),
            "outlook_token_url": _("Token endpoint"),
            "outlook_api_endpoint": _("Graph API endpoint"),
        }
        for name, label in labels.items():
            self.fields[name].label = label
        self.fields["is_primary"].help_text = _("Used when no company is selected.")
        self.fields["outlook_redirect_uri"].help_text = _("Add this exact address in Azure under Authentication.")
        if not self.instance.pk and not self.initial.get("outlook_redirect_uri"):
            self.initial["outlook_redirect_uri"] = absolute_url("/outlook/callback/")
        self.fields["outlook_email"].widget.attrs["placeholder"] = "hr@company.com"
        self.fields["outlook_client_id"].widget.attrs["placeholder"] = "00000000-0000-0000-0000-000000000000"
        self.fields["outlook_tenant_id"].widget.attrs["placeholder"] = "00000000-0000-0000-0000-000000000000"
        if self.instance.pk:
            self.fields["outlook_client_secret"].required = False
            self.fields["outlook_client_secret"].help_text = _(
                "Leave blank to keep the current secret unchanged."
            )

    def clean_outlook_client_secret(self):
        value = self.cleaned_data.get("outlook_client_secret")
        if not value and self.instance.pk:
            return self.instance.outlook_client_secret
        return value
