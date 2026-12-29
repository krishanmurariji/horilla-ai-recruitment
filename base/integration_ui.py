"""
base/integration_ui.py

Shared pieces for the integration settings pages (Outlook Mail, Gmail Mail,
Google Meet). They all keep a list of OAuth app credentials, so they share
one page layout (templates/integrations/accounts_page.html) and one add/edit
form layout (templates/integrations/account_form.html).

A form opts in with IntegrationFormMixin and lists its fields in `sections`:
    sections = [(title, [field names], collapsed), ...]
A collapsed section is shown folded under its title (used for "Advanced",
the endpoints that almost never change) and opens by itself when one of its
fields has an error.
"""

from django import forms

from horilla.horilla_middlewares import _thread_locals

STATUS_OK, STATUS_WARN, STATUS_BAD, STATUS_OFF = "ok", "warn", "bad", "muted"


def absolute_url(path):
    """Full address of a path on this site, for default redirect URIs."""
    request = getattr(_thread_locals, "request", None)
    if request is None:
        return ""
    return request.build_absolute_uri(path)


class IntegrationFormMixin:
    """Gives a ModelForm the shared modal layout and plain input styling."""

    sections = []
    mono_fields = ()  # IDs, secrets and addresses: shown in a monospace font
    wide_fields = ()  # take the full width of the two-column grid
    title_new = ""
    title_edit = ""
    subtitle = ""
    logo = "google"

    def style_for_integration_page(self):
        """Call first in __init__; set any real placeholders after it."""
        for name, field in self.fields.items():
            widget = field.widget
            widget.attrs.pop("placeholder", None)  # the base form repeats the label here
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = ""
                continue
            classes = "ez-input"
            if name in self.mono_fields:
                classes += " ez-mono"
            widget.attrs["class"] = classes
            if isinstance(widget, forms.Select):
                # a native select: select2 is not set up inside this modal
                widget.attrs.pop("style", None)

    def section_fields(self):
        """[(title, [bound fields], collapsed, has_error)] in the order of `sections`."""
        result = []
        for title, names, collapsed in self.sections:
            bound = [self[name] for name in names if name in self.fields]
            has_error = any(field.errors for field in bound)
            result.append((title, bound, collapsed, has_error))
        return result

    @property
    def form_title(self):
        return self.title_edit if self.instance.pk else self.title_new


def action(label, icon, kind, url, style="", confirm="", target=""):
    """One button on an account card. kind: link, modal, delete, post."""
    return {
        "label": label,
        "icon": icon,
        "kind": kind,
        "url": url,
        "style": style,
        "confirm": confirm,
        "target": target,
    }


def initials(text):
    words = [word for word in str(text or "").replace("@", " ").split() if word]
    return "".join(word[0] for word in words[:2]).upper() or "?"


def mailbox_status(account):
    """(status, label) for an Outlook or Gmail mailbox row."""
    from django.utils.translation import gettext as _

    if getattr(account, "reauth_required", False):
        return STATUS_BAD, _("Reconnect needed")
    if not account.token:
        return STATUS_OFF, _("Not signed in")
    try:
        expired = account.is_token_expired()
    except Exception:  # noqa: BLE001 - a bad token is shown as expired
        expired = True
    if expired:
        return STATUS_WARN, _("Token expired")
    return STATUS_OK, _("Connected")


def mailbox_card(account, *, display_name, email, company, user, perm_prefix, model_label,
                 login_url, refresh_url, edit_url, test_url=None, describe_error=None):
    """
    One account card for the shared page, from an Outlook or Gmail mailbox row.
    describe_error turns the stored sign-in error into plain words; the raw error is kept for the card's tooltip.
    """
    from django.urls import reverse
    from django.utils import timezone
    from django.utils.formats import date_format
    from django.utils.translation import gettext as _

    status, status_label = mailbox_status(account)
    # the last sign-in error, while the mailbox is not connected
    last_error = (getattr(account, "last_error", "") or "") if status != STATUS_OK else ""
    facts = [("business-outline", str(company))] if company else []
    if account.last_refreshed:
        facts.append((
            "time-outline",
            _("Last sign-in %(when)s") % {"when": date_format(timezone.localtime(account.last_refreshed), "d M Y, H:i")},
        ))
    actions = []
    can_change = user.has_perm(f"{perm_prefix}.change_{model_label.split('.')[1].lower()}")
    if user.has_perm(f"{perm_prefix}.add_{model_label.split('.')[1].lower()}") and status != STATUS_OK:
        label = _("Reconnect") if account.token else _("Sign in")
        actions.append(action(label, "log-in-outline", "link", login_url, "ez-btn--primary"))
    if can_change and account.token:
        actions.append(action(_("Refresh token"), "refresh-outline", "link", refresh_url, "ez-btn--icon"))
    if test_url:
        actions.append(action(_("Send test email"), "mail-unread-outline", "modal", test_url, "ez-btn--icon", target="mailServerModal"))
    if can_change:
        actions.append(action(_("Edit"), "create-outline", "modal", edit_url, "ez-btn--icon"))
    if user.has_perm(f"{perm_prefix}.delete_{model_label.split('.')[1].lower()}"):
        url = f"{reverse('generic-delete')}?pk={account.pk}&model={model_label}"
        actions.append(action(_("Remove"), "trash-outline", "delete", url, "ez-btn--icon"))
    return {
        "initials": initials(display_name),
        "title": display_name,
        "subtitle": email,
        "primary": account.is_primary,
        "tag": _("Primary") if account.is_primary else "",
        "status": status,
        "status_label": status_label,
        "facts": facts,
        "note": describe_error(last_error) if describe_error and last_error else last_error,
        "note_detail": last_error if describe_error else "",
        "actions": actions,
    }


def mailbox_page_pill(cards):
    from django.utils.translation import gettext as _

    if not cards:
        return (STATUS_OFF, _("Not set up"))
    primary = next((card for card in cards if card["primary"]), cards[0])
    if primary["status"] == STATUS_OK:
        return (STATUS_OK, _("Connected"))
    if primary["status"] == STATUS_BAD:
        return (STATUS_BAD, _("Reconnect needed"))
    return (STATUS_WARN, _("Sign-in needed"))
