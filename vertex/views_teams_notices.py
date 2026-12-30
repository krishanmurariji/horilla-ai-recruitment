"""
vertex/views_teams_notices.py

Settings > Vertex > Teams Notifications: who gets the Vertex notices in Microsoft Teams, the app package for IT, a test,
and how the sending goes. One permission per action:

* see the page, download the app package    view_teamsnoticesetting
* change who gets them and the app ID       change_teamsnoticesetting
* send yourself a test notification         add_teamsnotice

``open_page`` is the tab of the Teams app. It is public and shows no data: Teams opens it when a notice is selected, and
it passes the person on to Ariel HR in their own browser, where the usual sign-in and permissions apply.
"""

from django import forms
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.clickjacking import xframe_options_exempt

from employee.models import Employee
from entra_id.models import GUID, EntraConfig
from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from horilla.post_only import post_only
from vertex import access, teams_notices
from vertex.forms_bills import PeopleSelect
from vertex.models import TeamsNotice, TeamsNoticeMode, TeamsNoticeSetting

PAGE = "vertex-teams-notices"
# where Teams may show the tab (Microsoft's list for personal tabs)
FRAME_ANCESTORS = (
    "frame-ancestors https://teams.microsoft.com https://*.teams.microsoft.com https://*.cloud.microsoft "
    "https://*.microsoft365.com https://*.office.com"
)


class TeamsNoticeSettingForm(forms.ModelForm):
    class Meta:
        model = TeamsNoticeSetting
        fields = ["mode", "people", "app_id"]
        widgets = {
            "mode": forms.RadioSelect(),
            "people": PeopleSelect(attrs={"data-placeholder": _("Search by name or e-mail")}),
            "app_id": forms.TextInput(attrs={"class": "oh-input w-100", "autocomplete": "off"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["people"].queryset = Employee.objects.filter(is_active=True).select_related("employee_work_info").order_by(
            "employee_first_name", "employee_last_name"
        )

    def clean_app_id(self):
        app_id = (self.cleaned_data["app_id"] or "").strip()
        if app_id and not GUID.match(app_id):
            raise forms.ValidationError(_("This is not a Teams app ID. Copy it from the Teams admin center."))
        return app_id.lower()

    def clean(self):
        data = super().clean()
        mode = data.get("mode")
        if mode and mode != TeamsNoticeMode.OFF and not EntraConfig.current().is_configured:
            self.add_error("mode", _("Set up Microsoft Entra ID first."))
        if mode == TeamsNoticeMode.TRIAL and "people" not in self.errors and not data.get("people"):
            self.add_error("people", _("Choose at least one person for the trial."))
        return data


@login_required
@permission_required("vertex.view_teamsnoticesetting")
def teams_notices_page(request):
    user = request.user
    setting = TeamsNoticeSetting.current()
    form = TeamsNoticeSettingForm(instance=setting)
    if request.method == "POST":
        if not user.has_perm("vertex.change_teamsnoticesetting"):
            return handle_no_permission(request)
        form = TeamsNoticeSettingForm(request.POST, instance=setting)
        if form.is_valid():
            form.instance.last_error = ""  # tried afresh with the new settings
            setting = form.save()
            if setting.mode == TeamsNoticeMode.OFF:
                TeamsNotice.objects.filter(state=TeamsNotice.PENDING).delete()
                messages.success(request, _("Teams notifications are off. The bell and e-mail go on as before."))
            else:
                messages.success(request, _("Teams notification settings saved."))
            return redirect(PAGE)
        setting = TeamsNoticeSetting.current()  # what is really set, not what was refused
    config = EntraConfig.current()
    return render(request, "vertex/teams_notices.html", {
        "setting": setting,
        "form": form,
        "entra_ready": config.is_configured,
        "can_open_entra": user.has_perm("entra_id.view_entraconfig"),
        "can_change": user.has_perm("vertex.change_teamsnoticesetting"),
        "can_test": user.has_perm("vertex.add_teamsnotice"),
        "https": request.is_secure(),
        **teams_notices.overview(),
    })


@login_required
@permission_required("vertex.add_teamsnotice")
@post_only
def teams_notice_test(request):
    """A test to the person who clicks, whatever is switched on: IT and HR can try it before anybody gets notices."""
    back = PAGE if request.user.has_perm("vertex.view_teamsnoticesetting") else "vertex-overview"
    me = access.employee_of(request.user)
    if me is None or not teams_notices._linked().filter(employee_id=me.pk).exists():
        messages.error(request, _("You have no linked Microsoft account yet. Run the Microsoft Entra ID sync first."))
        return redirect(back)
    notice = teams_notices.send_now(
        TeamsNotice.objects.create(
            employee=me,
            text=str(_("This is a test notification from Ariel HR.")),
            link=request.build_absolute_uri(reverse("vertex-overview"))[:500],
        )
    )
    if notice.state == TeamsNotice.SENT:
        messages.success(request, _("Microsoft accepted the test. It shows in Teams under Activity within a minute."))
    else:
        messages.error(request, _("The test was not sent. %(error)s") % {"error": notice.error})
        TeamsNotice.objects.filter(pk=notice.pk).delete()  # said here: not tried again later
    return redirect(back)


@login_required
@permission_required("vertex.view_teamsnoticesetting")
def teams_app_package(request):
    config = EntraConfig.current()
    if not config.is_configured:
        messages.error(request, _("Set up Microsoft Entra ID first."))
        return redirect(PAGE)
    if not request.is_secure():
        messages.error(request, _("Teams needs an https address. Download the package from the live site."))
        return redirect(PAGE)
    site = request.build_absolute_uri("/").rstrip("/")
    response = HttpResponse(teams_notices.app_package(config, site), content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="ariel-hr-teams-app.zip"'
    return response


@xframe_options_exempt
def open_page(request):
    response = render(request, "vertex/teams_open.html")
    response["Content-Security-Policy"] = FRAME_ANCESTORS
    return response
