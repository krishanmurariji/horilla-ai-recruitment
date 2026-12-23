"""
chat/consumers.py

One websocket per open page (ws/chat-inbox/), joined to the person's own group (chat/realtime.py). It only
says "something changed in conversation N, refetch" and relays typing. It never carries message text, so a
page always gets messages from the server, through the normal access checks.

Who connects follows access.actor_from_request: a logged-in, active employee, or a portal candidate (the
session's candidate_id) whose application is still open.
"""

from asgiref.sync import async_to_sync
from channels.generic.websocket import JsonWebsocketConsumer

from horilla.background_utils import with_db_cleanup


class _ScopeRequest:
    """Just enough of a request for access.actor_from_request."""

    def __init__(self, scope):
        self.user = scope.get("user")
        self.session = scope.get("session") or {}


class ChatInboxConsumer(JsonWebsocketConsumer):
    @with_db_cleanup
    def connect(self):
        from chat import access, realtime

        actor = access.actor_from_request(_ScopeRequest(self.scope))
        if actor is None:
            self.close()
            return
        self.actor_key = actor.key
        self.actor_name = (
            actor.employee.get_full_name() if actor.employee else (actor.candidate.name or "")
        )
        self.group = realtime.group_name(self.actor_key)
        async_to_sync(self.channel_layer.group_add)(self.group, self.channel_name)
        self.accept()

    def disconnect(self, close_code):
        if getattr(self, "group", None):
            async_to_sync(self.channel_layer.group_discard)(self.group, self.channel_name)

    @with_db_cleanup
    def receive_json(self, content, **kwargs):
        """{"type": "typing", "conversation": id}: tell the conversation's other members."""
        if content.get("type") != "typing" or not getattr(self, "actor_key", None):
            return
        try:
            conversation_id = int(content.get("conversation"))
        except (TypeError, ValueError):
            return
        from chat import realtime
        from chat.models import Participant

        members = Participant.objects.filter(conversation_id=conversation_id, left_at__isnull=True).only(
            "employee_id", "candidate_id"
        )
        keys = [f"e{p.employee_id}" if p.employee_id else f"c{p.candidate_id}" for p in members]
        if self.actor_key not in keys:
            return
        for key in set(keys) - {self.actor_key}:
            async_to_sync(self.channel_layer.group_send)(
                realtime.group_name(key),
                {
                    "type": "chat.typing",
                    "conversation": conversation_id,
                    "name": self.actor_name,
                },
            )

    def chat_event(self, event):
        self.send_json({"type": event["event"], "conversation": event["conversation"]})

    def chat_typing(self, event):
        self.send_json({"type": "typing", "conversation": event["conversation"], "name": event["name"]})
