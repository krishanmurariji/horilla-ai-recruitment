"""
chat/sidebar.py

Settings > Chat. Chat has no main-menu entry: it opens from the chat icon in the top bar.
"""

from django.apps import apps
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from horilla.menu import settings_menu


def chat_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("chat.view_chatsetting")


@settings_menu.register
class ChatSettings:
    title = _("Chat")
    order = 10
    condition = lambda self, request: apps.is_installed("chat")
    items = [
        {
            "label": _("Chat Settings"),
            "url": reverse_lazy("chat-settings"),
            "accessibility": chat_settings_accessibility,
        },
    ]
