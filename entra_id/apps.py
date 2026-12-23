from django.apps import AppConfig


class EntraIdConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "entra_id"
    verbose_name = "Microsoft Entra ID"

    def ready(self):
        from django.urls import include, path

        from horilla.urls import urlpatterns

        urlpatterns.append(path("entra/", include("entra_id.urls")))
        from entra_id import scheduler  # noqa: F401  starts the automatic sync check

        return super().ready()
