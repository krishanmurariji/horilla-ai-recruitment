"""entra_id/urls.py (mounted at /entra/)"""

from django.urls import path

from entra_id import views

urlpatterns = [
    path("settings/", views.settings_page, name="entra-settings"),
    path("settings/test/", views.test_connection, name="entra-test-connection"),
    path("sync/", views.sync_now, name="entra-sync-now"),
    path("sync/status/", views.sync_status, name="entra-sync-status"),
    path("sync/<int:pk>/", views.run_detail, name="entra-sync-run"),
    path("signin/", views.signin_start, name="entra-signin"),
    path("callback/", views.signin_callback, name="entra-callback"),
]
