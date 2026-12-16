"""
The breadcrumbs' section links. They used to be added to urlpatterns when the
breadcrumbs context processor was first imported, so a freshly started worker
answered 404 for them until it had rendered a page.
"""

from django.urls import path

from horilla_crumbs.views import attendance_redirect, leave_redirect, section_redirect

urlpatterns = [
    path("recruitment/", section_redirect("recruitment-dashboard")),
    path("onboarding/", section_redirect("onboarding-dashboard")),
    path("employee/", section_redirect("ess-dashboard")),
    path("attendance/", attendance_redirect),
    path("leave/", leave_redirect),
    path("payroll/", section_redirect("view-payroll-dashboard")),
    path("pms/", section_redirect("dashboard-view")),
    path("asset/", section_redirect("asset-dashboard")),
    path("project/", section_redirect("project-dashboard-view")),
    path("helpdesk/", section_redirect("helpdesk-dashboard")),
]
