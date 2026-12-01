"""STEP 5 - routes (view + name)."""

from django.urls import path

from office_locations import views

urlpatterns = [
    path("", views.location_list, name="ol-list"),
    path("new/", views.location_create, name="ol-new"),
    path("<int:pk>/edit/", views.location_edit, name="ol-edit"),
    path("<int:pk>/delete/", views.location_delete, name="ol-delete"),
]
