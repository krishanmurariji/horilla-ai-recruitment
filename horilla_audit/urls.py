"""URL routes for the horilla_audit app."""

from django.urls import path

from horilla_audit import views

urlpatterns = [
    # Was added to urlpatterns when the context processor was first imported,
    # so a freshly started worker answered 404 until it had rendered a page.
    path("horilla-audit-log", views.dynamic_tag, name="horilla-audit-log"),
    path(
        "settings/audit-history/",
        views.audit_history_settings_view,
        name="audit-history-view",
    ),
    path(
        "settings/audit-tracking/",
        views.audit_model_settings,
        name="audit-model-settings",
    ),
    path(
        "settings/audit-tracking/save/",
        views.save_audit_models,
        name="audit-model-settings-save",
    ),
    path(
        "settings/audit-tracking/<int:pk>/fields/",
        views.edit_audit_model_fields,
        name="audit-model-fields-edit",
    ),
]
