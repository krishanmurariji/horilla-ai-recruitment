from django.urls import path

from chat.consumers import ChatInboxConsumer

websocket_urlpatterns = [
    path("ws/chat-inbox/", ChatInboxConsumer.as_asgi()),
]
