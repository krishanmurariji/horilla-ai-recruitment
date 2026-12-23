"""
What the candidate portal needs from chat: the chat button, and the "Your onboarding team" cards (the
Reporting Manager and Buddy: name, designation and photo only, with a button that opens their chat).
"""

from django.utils.translation import gettext_lazy as _

from chat import access
from chat.models import Conversation, Participant


def chat_enabled(request, candidate):
    """
    The chat button shows for the candidate themself, signed in to the portal, while they can still chat
    (not rejected or cancelled). Staff looking at the portal through the managers' view do not get it: the
    panel would show their own chats, not the candidate's.
    """
    if request.user.is_authenticated:
        return False
    if str(request.session.get("candidate_id")) != str(candidate.pk):
        return False
    return access.candidate_usable(candidate)


def _open_chat_with(candidate, employee, purpose):
    conversation_ids = Participant.objects.filter(
        candidate=candidate, left_at__isnull=True
    ).values("conversation_id")
    conversation = (
        Conversation.objects.filter(
            pk__in=conversation_ids,
            purpose=purpose,
            read_only=False,
            participants__employee=employee,
        )
        .order_by("-pk")
        .first()
    )
    return conversation.pk if conversation else None


def onboarding_team(candidate):
    """
    The candidate's Reporting Manager and Buddy, once HR has finalized the onboarding set-up (before that
    the choice is still a draft). One card when the same person holds both roles. Each card:
    {"roles", "name", "designation", "avatar", "conversation_id"}.
    """
    detail = getattr(candidate, "onboarding_detail", None)
    if detail is None or detail.configuration_finalized_at is None or candidate.canceled:
        return []
    cards = []
    seen = {}
    for purpose, employee, role in (
        (Conversation.PURPOSE_REPORTING_MANAGER, detail.reporting_manager_id, _("Reporting Manager")),
        (Conversation.PURPOSE_BUDDY, detail.buddy_id, _("Buddy")),
    ):
        if employee is None or not employee.is_active:
            continue
        if employee.pk in seen:
            seen[employee.pk]["roles"].append(role)
            continue
        position = employee.get_job_position()
        card = {
            "roles": [role],
            "name": employee.get_full_name(),
            "designation": str(position) if position else "",
            "avatar": employee.get_avatar(),
            "conversation_id": _open_chat_with(candidate, employee, purpose),
        }
        seen[employee.pk] = card
        cards.append(card)
    return cards
