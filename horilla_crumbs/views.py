"""
The section links of the breadcrumbs (/recruitment/, /leave/, ...): each sends
the user on to that section's landing page.
"""

from django.shortcuts import redirect
from django.urls import reverse


def section_redirect(url_name):
    """Return a named redirect view that stores its destination for breadcrumb permission checks."""

    def _redirect(request):
        return redirect(url_name)

    _redirect._redirect_to = url_name
    return _redirect


def leave_redirect(request):
    return redirect(reverse("leave-employee-dashboard") + "?dashboard=true")


def attendance_redirect(request):
    from base.templatetags.basefilters import is_reportingmanager

    if (
        request.user.is_superuser
        or request.user.has_perm("attendance.view_attendance")
        or is_reportingmanager(request.user)
    ):
        return redirect("attendance-dashboard")
    return redirect("attendance-view")
