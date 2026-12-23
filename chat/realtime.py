"""
chat/realtime.py

Tells a person's open pages that something changed in one of their chats, so they refetch instead of
waiting for the fallback poll. Each person has one websocket group (chat/consumers.py): chat_inbox_e<id>
for an employee, chat_inbox_c<id> for a candidate. Nothing about the message itself goes over the socket.
The page asks the server again, and the server checks access as usual.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)


def group_name(key):
    return f"chat_inbox_{key}"


def notify(keys, event, conversation_id):
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    for key in set(keys):
        try:
            async_to_sync(channel_layer.group_send)(
                group_name(key),
                {"type": "chat.event", "event": event, "conversation": conversation_id},
            )
        except Exception:  # a down Redis must never fail the send itself; pages still poll
            logger.exception("chat: could not notify %s", key)
