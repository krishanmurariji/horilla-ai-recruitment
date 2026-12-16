"""
horilla_views/urls.py
"""

from django.urls import include, path

from horilla_views import views
from horilla_views.generic.cbv import history
from horilla_views.generic.cbv.views import HorillaListView, ReloadMessages

urlpatterns = [
    # Profile view tabs, such as /candidateprofileview-About/<pk>/
    path("", include("horilla_views.profile_tab_urls")),
    path("toggle-columns/", views.ToggleColumn.as_view(), name="toggle-columns"),
    path("active-tab/", views.ActiveTab.as_view(), name="active-tab"),
    path("active-group/", views.ActiveGroup.as_view(), name="cbv-active-group"),
    path("reload-field/", views.ReloadField.as_view(), name="reload-field"),
    path("reload-messages/", ReloadMessages.as_view(), name="reload-messages"),
    path("saved-filter/", views.SavedFilter.as_view(), name="saved-filter"),
    path(
        "saved-filter/<int:pk>/",
        views.SavedFilter.as_view(),
        name="saved-filter-update",
    ),
    path(
        "delete-saved-filter/<int:pk>/",
        views.DeleteSavedFilter.as_view(),
        name="delete-saved-filter",
    ),
    path(
        "active-hnv-view-type/",
        views.ActiveView.as_view(),
        name="active-hnv-view-type",
    ),
    path(
        "search-in-instance-ids/",
        views.SearchInIds.as_view(),
        name="search-in-instance-ids",
    ),
    path(
        "last-applied-filter/",
        views.LastAppliedFilter.as_view(),
        name="last-applied-filter",
    ),
    path(
        "generic-delete/",
        views.HorillaDeleteConfirmationView.as_view(),
        name="generic-delete",
    ),
    path(
        "horilla-history-revert/<int:pk>/<int:history_id>/",
        history.HorillaHistoryView.as_view(),
        name="history-revert",
    ),
    path(
        "update-kanban-sequence/",
        views.update_kanban_sequence,
        name="update-kanban-sequence",
    ),
    path(
        "update-kanban-item-group/",
        views.update_kanban_item_group,
        name="update-kanban-item-group",
    ),
    path(
        "get-kanban-card-count/",
        views.get_kanban_card_count,
        name="get-kanban-card-count",
    ),
    path(
        "update-kanban-group-sequence/",
        views.update_kanban_group_sequence,
        name="update-kanban-group-sequence",
    ),
    path(
        "dynamic-path/<str:field>/<str:session_key>/",
        views.DynamicView.as_view(),
        name="dynamic-path",
    ),
    path("export-list-view/<slug:short_id>/", views.export_data, name="export-list"),
    # Requests after a generic page, served by whichever server process gets them:
    # what they need is in the cache or in the URL, not in a URL added while the
    # page was served.
    path(
        "list-action/<str:token>/<str:action>/",
        views.list_action,
        name="list-action",
    ),
    path(
        "dynamic-create/<str:field>/",
        views.dynamic_create,
        name="dynamic-create",
    ),
    path(
        "generic-delete-related/<str:delete_model>/<str:delete_pk>/<str:related_model>/",
        views.generic_delete_related_list,
        name="generic-delete-related",
    ),
]
