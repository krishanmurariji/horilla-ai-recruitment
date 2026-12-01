"""Learning app: Office Locations."""

from django.apps import AppConfig
from django.conf import settings


class OfficeLocationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "office_locations"
    verbose_name = "Office Locations"

    def ready(self) -> None:
        ready = super().ready()
        from django.urls import include, path

        from horilla.urls import urlpatterns

        settings.APPS.append("office_locations")
        urlpatterns.append(
            path("office-locations/", include("office_locations.urls")),
        )
        return ready
