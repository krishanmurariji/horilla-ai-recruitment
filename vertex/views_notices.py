"""
vertex/views_notices.py

Settings > Vertex > Scheduled Notices: write a message, pick a time, and it goes once to the reporting
managers or to all employees (bell and e-mail) when that time comes. A notice can be cancelled until it is sent.
"""

from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from horilla.post_only import post_only
from vertex import scheduled_notices
from vertex.models import NoticeAudience, NoticeStatus, ScheduledNotice


class ScheduledNoticeForm(forms.ModelForm):
    audience = forms.ChoiceField(
        label=_("Send to"), choices=NoticeAudience.choices, initial=NoticeAudience.REPORTING_MANAGERS, widget=forms.RadioSelect
    )
    send_at = forms.DateTimeField(
        label=_("Send at"),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )

    class Meta:
        model = ScheduledNotice
        fields = ["title", "message", "audience", "send_at"]
        widgets = {"message": forms.Textarea(attrs={"rows": 5}), "audience": forms.RadioSelect()}

    def clean_title(self):
        return (self.cleaned_data["title"] or "").strip()

    def clean_message(self):
        message = (self.cleaned_data["message"] or "").strip()
        if not message:
            raise forms.ValidationError(_("Write the message to send."))
        return message

    def clean_send_at(self):
        send_at = self.cleaned_data["send_at"]
        if send_at <= timezone.now():
            raise forms.ValidationError(_("Choose a time in the future."))
        return send_at


@login_required
@permission_required("vertex.view_schedulednotice")
def scheduled_notices_page(request):
    form = ScheduledNoticeForm()
    if request.method == "POST":
        if not request.user.has_perm("vertex.add_schedulednotice"):
            return handle_no_permission(request)
        form = ScheduledNoticeForm(request.POST)
        if form.is_valid():
            notice = form.save(commit=False)
            notice.created_by = getattr(request.user, "employee_get", None)
            notice.save()
            messages.success(
                request,
                _("Scheduled: '%(title)s' goes to %(who)s on %(when)s.")
                % {"title": notice.title, "who": notice.get_audience_display().lower(), "when": timezone.localtime(notice.send_at).strftime("%d %b %Y, %H:%M")},
            )
            return redirect("vertex-scheduled-notices")
    return render(
        request,
        "vertex/scheduled_notices.html",
        {
            "form": form,
            "notices": ScheduledNotice.objects.all()[:100],
            "manager_count": scheduled_notices.reporting_managers().count(),
            "employee_count": scheduled_notices.all_employees().count(),
            "can_add": request.user.has_perm("vertex.add_schedulednotice"),
            "can_cancel": request.user.has_perm("vertex.change_schedulednotice"),
        },
    )


@login_required
@permission_required("vertex.change_schedulednotice")
@post_only
def scheduled_notice_cancel(request, pk):
    notice = get_object_or_404(ScheduledNotice, pk=pk)
    cancelled = ScheduledNotice.objects.filter(pk=notice.pk, status=NoticeStatus.SCHEDULED).update(
        status=NoticeStatus.CANCELLED
    )
    if cancelled:
        messages.success(request, _("'%(title)s' was cancelled. Nothing will be sent.") % {"title": notice.title})
    else:
        messages.error(request, _("Only a notice that has not been sent can be cancelled."))
    return redirect("vertex-scheduled-notices")
