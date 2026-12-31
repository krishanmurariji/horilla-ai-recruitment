"""
vertex/views_call_sync.py

Settings > Vertex > Call Documents & Minutes: switch the collecting on, and give the Outlook mailboxes the extra
Microsoft permissions it needs. One permission per action:

* see the page              view_callsyncsetting
* change the switches       change_callsyncsetting
* give a mailbox its permissions: the Outlook Mail permissions, as for every sign-in of a mailbox
"""

from django import forms
from django.apps import apps as django_apps
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from vertex import call_sync
from vertex.models import CallSyncSetting

PAGE = "vertex-call-sync"


class CallSyncSettingForm(forms.ModelForm):
    class Meta:
        model = CallSyncSetting
        fields = ["enabled", "record"]


@login_required
@permission_required("vertex.view_callsyncsetting")
def call_sync_page(request):
    user = request.user
    setting = CallSyncSetting.current()
    if request.method == "POST":
        if not user.has_perm("vertex.change_callsyncsetting"):
            return handle_no_permission(request)
        form = CallSyncSettingForm(request.POST, instance=setting)
        if form.is_valid():
            form.save()
            messages.success(request, _("Settings saved."))
        return redirect(PAGE)
    mailboxes = []
    if django_apps.is_installed("outlook_auth"):
        from outlook_auth.models import AzureApi

        mailboxes = [
            {"pk": m.pk, "name": str(m), "ready": call_sync.granted(m) and not m.reauth_required}
            for m in AzureApi.objects.order_by("-is_primary", "outlook_display_name")
        ]
    return render(request, "vertex/call_sync_settings.html", {
        "setting": setting,
        "mailboxes": mailboxes,
        "scopes": call_sync.SCOPES,
        "can_change": user.has_perm("vertex.change_callsyncsetting"),
        "can_grant": user.has_perm("outlook_auth.add_azureapi") and user.has_perm("outlook_auth.change_azureapi"),
    })
