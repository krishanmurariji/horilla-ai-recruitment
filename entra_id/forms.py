"""
entra_id/forms.py

The settings page saves in three small steps, each with its own form: the Microsoft connection (keys),
the user sync (automatic on/off and how often) and Sign in with Microsoft (on/off).
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from entra_id.models import GUID, EntraConfig

HOURS = [1, 2, 3, 4, 6, 8, 12, 24]


class ConnectionForm(forms.ModelForm):
    """The keys. The secret is write-only: left blank, the saved one is kept."""

    client_secret = forms.CharField(
        required=False,
        strip=True,
        label=_("Client secret"),
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = EntraConfig
        fields = ["tenant_id", "client_id", "client_secret"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        has_secret = bool(self.instance and self.instance.has_secret)
        placeholder = "00000000-0000-0000-0000-000000000000"
        self.fields["tenant_id"].widget.attrs.update(placeholder=placeholder, spellcheck="false")
        self.fields["client_id"].widget.attrs.update(placeholder=placeholder, spellcheck="false")
        self.fields["client_secret"].widget.attrs["placeholder"] = (
            _("Saved - leave blank to keep it") if has_secret else _("Paste the secret's Value")
        )
        self.fields["tenant_id"].help_text = _("Azure > App registrations > your app > Overview")
        self.fields["client_id"].help_text = _("On the same Overview page")
        self.fields["client_secret"].help_text = _("Certificates & secrets > New client secret > copy the Value (not the Secret ID)")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "ez-input ez-mono")

    def _guid(self, name):
        value = (self.cleaned_data.get(name) or "").strip()
        if not value:
            raise forms.ValidationError(_("This is needed to connect."))
        if not GUID.match(value):
            raise forms.ValidationError(_("This should look like 00000000-0000-0000-0000-000000000000."))
        return value.lower()

    def clean_tenant_id(self):
        return self._guid("tenant_id")

    def clean_client_id(self):
        return self._guid("client_id")

    def clean_client_secret(self):
        value = self.cleaned_data.get("client_secret") or self.instance.client_secret
        if not value:
            raise forms.ValidationError(_("This is needed to connect."))
        return value


class _NeedsConnection(forms.ModelForm):
    """Switching something on needs a working set of keys first."""

    switches = ()

    def clean(self):
        data = super().clean()
        if any(data.get(name) for name in self.switches) and not self.instance.is_configured:
            raise forms.ValidationError(_("Available when Entra ID is connected."))
        return data


class SyncForm(_NeedsConnection):
    switches = ("auto_sync",)
    sync_every_hours = forms.TypedChoiceField(
        coerce=int,
        label=_("Repeat every"),
        choices=[(h, _("1 hour") if h == 1 else _("%(h)s hours") % {"h": h}) for h in HOURS],
    )

    class Meta:
        model = EntraConfig
        fields = ["auto_sync", "sync_every_hours"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = getattr(self.instance, "sync_every_hours", None)
        if current and current not in HOURS:  # a value saved before the list existed stays choosable
            self.fields["sync_every_hours"].choices += [(current, _("%(h)s hours") % {"h": current})]
        self.fields["sync_every_hours"].widget.attrs["class"] = "ez-select"


class SignInForm(_NeedsConnection):
    switches = ("signin_enabled",)

    class Meta:
        model = EntraConfig
        fields = ["signin_enabled"]
