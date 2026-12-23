"""
gmail_auth/forms.py
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm
from base.integration_ui import IntegrationFormMixin, absolute_url
from gmail_auth import models


class GmailServerForm(IntegrationFormMixin, ModelForm):
    """
    GmailServerForm
    """

    class Meta:
        """
        Meta
        """

        model = models.GoogleApi
        fields = "__all__"
        widgets = {
            "google_client_secret": forms.PasswordInput(render_value=False),
        }

    logo = "gmail"
    title_new = _("Add mailbox")
    title_edit = _("Edit mailbox")
    subtitle = _("A Gmail or Google Workspace mailbox HRMS sends mail and reads the recruitment inbox from.")
    sections = [
        (_("Mailbox"), ["google_display_name", "google_email", "company", "is_primary"], False),
        (_("App credentials"), ["google_client_id", "google_project_id", "google_client_secret"], False),
        (_("Advanced"), ["google_redirect_uri", "google_authorization_url", "google_token_url"], True),
    ]
    mono_fields = (
        "google_client_id", "google_project_id", "google_client_secret", "google_redirect_uri",
        "google_authorization_url", "google_token_url",
    )
    wide_fields = ("google_client_secret",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_for_integration_page()
        labels = {
            "google_display_name": _("Display name"),
            "google_client_secret": _("Client secret"),
            "google_email": _("Mailbox email"),
            "is_primary": _("Primary mailbox"),
            "google_client_id": _("Client ID"),
            "google_project_id": _("Project ID"),
            "google_redirect_uri": _("Redirect URI"),
            "google_authorization_url": _("Authorization endpoint"),
            "google_token_url": _("Token endpoint"),
        }
        for name, label in labels.items():
            self.fields[name].label = label
        self.fields["is_primary"].help_text = _("Used when no company is selected.")
        self.fields["google_project_id"].help_text = _("Optional.")
        self.fields["google_redirect_uri"].help_text = _("Add this exact address in Google Cloud under the OAuth client.")
        if not self.instance.pk and not self.initial.get("google_redirect_uri"):
            self.initial["google_redirect_uri"] = absolute_url("/gmail/callback/")
        self.fields["google_email"].widget.attrs["placeholder"] = "hr@company.com"
        self.fields["google_client_id"].widget.attrs["placeholder"] = "1234567890-abc.apps.googleusercontent.com"
        if self.instance.pk:
            self.fields["google_client_secret"].required = False
            self.fields["google_client_secret"].help_text = _(
                "Leave blank to keep the current secret unchanged."
            )

    def clean_google_client_secret(self):
        value = self.cleaned_data.get("google_client_secret")
        if not value and self.instance.pk:
            return self.instance.google_client_secret
        return value
