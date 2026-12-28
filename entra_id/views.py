"""
entra_id/views.py

Settings > Microsoft Entra ID (keys, automatic sync, sign-in, Sync now, history) and the two pages of
Sign in with Microsoft. Every button follows its own permission.
"""

import logging

from django.contrib import messages
from django.contrib.auth import login
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.decorators.http import require_POST

from entra_id import graph, signin, sync
from entra_id.forms import ConnectionForm, SignInForm, SyncForm
from entra_id.models import EntraConfig, EntraSyncRun
from horilla.decorators import any_permission_required, login_required, permission_required

logger = logging.getLogger(__name__)

HISTORY_ROWS = 20
STATUS_PERMS = ["entra_id.view_entraconfig", "entra_id.run_entra_sync"]


def callback_uri(request):
    return request.build_absolute_uri(reverse("entra-callback"))


def _status_context(request, config=None):
    config = config or EntraConfig.current()
    return {
        "config": config,
        "latest": EntraSyncRun.objects.select_related("started_by").first(),
        "can_sync": request.user.has_perm("entra_id.run_entra_sync"),
        "can_history": request.user.has_perm("entra_id.view_entrasyncrun"),
    }


SECTIONS = {"connection": ConnectionForm, "sync": SyncForm, "signin": SignInForm}
SAVED = {
    "sync": gettext_lazy("Sync settings saved."),
    "signin": gettext_lazy("Sign in with Microsoft settings saved."),
}


def connection_message(result):
    """What a passed connection test found, including the one thing that makes a sync match nobody."""
    users, more, others = result["users"], result["more"], result["with_other_emails"]
    if more:
        return _("HRMS can read your directory: more than %(count)s users.") % {"count": users}
    text = ngettext(
        "HRMS can read your directory: %(count)s user.", "HRMS can read your directory: %(count)s users.", users
    ) % {"count": users}
    if users and not others:
        return text + " " + _(
            "None has Other emails yet, so the sync can't match anyone: add each new employee's personal email "
            "to their Microsoft account under Other emails."
        )
    if others:
        text += " " + ngettext("%(count)s has Other emails.", "%(count)s have Other emails.", others) % {"count": others}
    return text


def _run_test(config):
    """Test the keys and remember the outcome on the settings (it drives the page's status)."""
    try:
        message = connection_message(graph.test_connection(config))
        ok = True
    except graph.EntraError as error:
        ok, message = False, str(error)
    except Exception:  # noqa: BLE001
        logger.exception("Entra ID connection test failed")
        ok, message = False, _("Unexpected error; it has been logged.")
    EntraConfig.objects.filter(pk=1).update(connection_ok=ok, connection_message=message[:500])
    return ok


@login_required
@permission_required("entra_id.view_entraconfig")
def settings_page(request):
    """
    Three steps, each saved on its own: 1 connect (saving tests the keys straight away), 2 sync users,
    3 Sign in with Microsoft. Steps 2 and 3 open once the keys are in.
    """
    config = EntraConfig.current()
    can_change = request.user.has_perm("entra_id.change_entraconfig")
    forms_by_section = {name: cls(instance=config, prefix=name) for name, cls in SECTIONS.items()} if can_change else {}
    failed_section = ""
    if request.method == "POST":
        section = request.POST.get("section")
        if not can_change or section not in SECTIONS:
            raise Http404
        form = SECTIONS[section](request.POST, instance=config, prefix=section)
        if form.is_valid():
            form.save()
            if section == "connection":
                graph.forget_token(config)
                _run_test(config)
            else:
                messages.success(request, SAVED[section])
            return redirect("entra-settings")
        forms_by_section[section] = form
        failed_section = section
    context = _status_context(request, config)
    context.update(
        {
            "forms": forms_by_section,
            "failed_section": failed_section,
            "can_change": can_change,
            "can_test": request.user.has_perm("entra_id.test_entra_connection"),
            "callback_uri": callback_uri(request),
            "history": (
                EntraSyncRun.objects.select_related("started_by")[:HISTORY_ROWS] if context["can_history"] else []
            ),
        }
    )
    return render(request, "entra_id/settings.html", context)


@login_required
@any_permission_required(STATUS_PERMS)
def sync_status(request):
    """The status card; it reloads itself every few seconds while a sync runs."""
    context = _status_context(request)
    context["oob"] = True  # also refresh the header pill and the connection notice
    return render(request, "entra_id/_status.html", context)


@login_required
@permission_required("entra_id.run_entra_sync")
@require_POST
def sync_now(request):
    # The notice goes in the status card itself: a flash message would only appear on the next page load.
    config = EntraConfig.current()
    if not config.is_configured:
        notice = _("Enter the tenant ID, client ID and client secret first.")
    elif sync.start_in_background(request.user):
        notice = ""
    else:
        notice = _("A sync was already running; this card updates when it is done.")
    context = _status_context(request)
    context.update(notice=notice, oob=True)
    return render(request, "entra_id/_status.html", context)


@login_required
@permission_required("entra_id.test_entra_connection")
@require_POST
def test_connection(request):
    _run_test(EntraConfig.current())
    return redirect("entra-settings")


@login_required
@permission_required("entra_id.view_entrasyncrun")
def run_detail(request, pk):
    run = get_object_or_404(EntraSyncRun.objects.select_related("started_by"), pk=pk)
    return render(request, "entra_id/_run_detail.html", {"run": run})


# ---------------------------------------------------------------------------
# Sign in with Microsoft (no login needed, of course)
# ---------------------------------------------------------------------------


def _safe_next(request, value):
    if value and url_has_allowed_host_and_scheme(value, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return value
    return "/"


def signin_start(request):
    config = EntraConfig.current()
    if not (config.signin_enabled and config.is_configured):
        messages.error(request, _("Sign in with Microsoft is not switched on."))
        return redirect("login")
    next_url = _safe_next(request, request.GET.get("next"))
    return redirect(signin.authorize_url(config, request, callback_uri(request), next_url))


def signin_callback(request):
    config = EntraConfig.current()
    if not (config.signin_enabled and config.is_configured):
        messages.error(request, _("Sign in with Microsoft is not switched on."))
        return redirect("login")
    try:
        employee, next_url = signin.complete(config, request, callback_uri(request))
        user = getattr(employee, "employee_user_id", None)
        if user is None or not user.is_active or not employee.is_active:
            raise signin.SignInError(_("This account is archived. Please contact the manager for more information."))
    except signin.SignInError as error:
        messages.error(request, str(error))
        return redirect("login")

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    # Microsoft has already checked who this is (with its own MFA where the company uses it): HRMS's own
    # e-mail code and the "set a new HRMS password" step are for password sign-ins only.
    request.session["otp_code_verified"] = True
    request.session["signed_in_with_microsoft"] = True
    messages.success(request, _("Login successful."))
    return redirect(_safe_next(request, next_url))
