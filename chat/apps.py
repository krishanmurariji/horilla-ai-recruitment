"""
App configuration for the 'chat' app.

Chat: one-to-one and group conversations between employees, and with candidates once someone with the
"Start chats" permission (or the system) opens a conversation with them. Opened from the chat icon in the
top bar. Kept apart from the recruitment pipeline's candidate chat (recruitment.StageNote), which is
unchanged.
"""

from django.apps import AppConfig
from django.conf import settings


class ChatConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "chat"
    verbose_name = "Chat"

    def ready(self) -> None:
        ready = super().ready()
        from django.urls import include, path

        from chat import sidebar, signals  # noqa: F401  Settings > Chat; conversion and RM-change hooks
        from horilla.urls import urlpatterns

        settings.APPS.append("chat")
        urlpatterns.append(path("chat/", include("chat.urls")))
        return ready
