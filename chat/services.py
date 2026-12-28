"""
chat/services.py

Everything chat does, kept out of the views so the portal (Phase 3) and the onboarding automation (Phase 2)
use the same rules: starting chats, groups, sending (length, attachment and candidate daily limits),
deleting, read state and unread counts. Every change tells the members' open pages through the websocket
(chat/realtime.py), after the database transaction commits.
"""

import datetime
import os

from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _

from chat import access, realtime
from chat.models import ChatSetting, Conversation, Message, Participant

ALLOWED_EXTENSIONS = {
    "jpg", "jpeg", "png", "gif", "webp",
    "pdf", "txt", "csv",
    "doc", "docx", "xls", "xlsx", "ppt", "pptx",
    "zip",
}
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}
GROUP_TITLE_MAX = 80
GROUP_MAX_MEMBERS = 256


class ChatError(Exception):
    """A rule stopped the action; the message is shown to the person as it is."""


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def person_key(employee=None, candidate=None):
    return f"e{employee.pk}" if employee is not None else f"c{candidate.pk}"


def participant_key(participant):
    return f"e{participant.employee_id}" if participant.employee_id else f"c{participant.candidate_id}"


def _direct_key(key_a, key_b):
    return ":".join(sorted([key_a, key_b]))


def _member_keys(conversation):
    return [
        participant_key(p)
        for p in conversation.participants.filter(left_at__isnull=True).only("employee_id", "candidate_id")
    ]


def _announce(conversation, event, keys=None):
    keys = list(keys if keys is not None else _member_keys(conversation))
    conversation_id = conversation.pk
    transaction.on_commit(lambda: realtime.notify(keys, event, conversation_id))


def _system_message(conversation, text, actor=None):
    """
    A note in the conversation ("Asha created the group"). ``actor``, when given, is who did it: the note is
    recorded as theirs (shown the same, as a note), so it is unread for everyone else but not for them.
    """
    now = timezone.now()
    by = None
    if actor is not None:
        by = Participant.objects.filter(
            actor.participant_filter(), conversation=conversation, left_at__isnull=True
        ).first()
    message = Message.objects.create(
        conversation=conversation, body=text, is_system=True, sender=by, created_at=now
    )
    Conversation.objects.filter(pk=conversation.pk).update(last_message_at=now)
    return message


def join_time():
    """
    The joined time for someone added now. A hair in the past, so a message posted right after (the welcome,
    "Asha added Ravi") is always newer and counts as unread: on a coarse clock both could get the same time.
    """
    return timezone.now() - datetime.timedelta(milliseconds=1)


def _add_participant(conversation, employee=None, candidate=None, is_admin=False):
    """Add someone, or bring back a member who left (their old read state stays)."""
    lookup = {"employee": employee} if employee is not None else {"candidate": candidate, "employee__isnull": True}
    existing = conversation.participants.filter(**lookup).first()
    now = join_time()
    if existing is not None:
        if existing.left_at is None:
            return existing, False
        existing.left_at = None
        existing.joined_at = now
        existing.last_read_at = now
        existing.is_admin = is_admin
        existing.save(update_fields=["left_at", "joined_at", "last_read_at", "is_admin"])
        return existing, True
    participant = Participant.objects.create(
        conversation=conversation,
        employee=employee,
        candidate=candidate if employee is None else None,
        is_admin=is_admin,
        joined_at=now,
    )
    return participant, True


def other_participant(conversation, me):
    """In a one-to-one chat, the other member (even if they have left)."""
    return (
        conversation.participants.exclude(pk=me.pk).select_related("employee", "candidate").first()
    )


def participant_gone(participant):
    """An inactive employee or a rejected/deactivated candidate takes no new messages."""
    if participant is None:
        return True
    if participant.employee_id:
        return not participant.employee.is_active
    return not access.candidate_usable(participant.candidate)


# --------------------------------------------------------------------------
# starting chats and groups
# --------------------------------------------------------------------------


@transaction.atomic
def start_direct(actor, employee=None, candidate=None):
    """
    Open (or reopen) the one-to-one chat between the actor and this person. Needs "Start chats" and a person
    of the actor's company.
    """
    if not access.can_start_chats(actor):
        raise ChatError(_("You do not have permission to start chats."))
    if not access.person_reachable(actor, employee=employee, candidate=candidate):
        raise ChatError(_("You cannot start a chat with this person."))
    key = _direct_key(actor.key, person_key(employee, candidate))
    conversation = Conversation.objects.select_for_update().filter(direct_key=key).first()
    if conversation is None:
        conversation = Conversation.objects.create(
            kind=Conversation.DIRECT,
            direct_key=key,
            company=actor.company(),
            created_by=actor.employee,
        )
        _add_participant(conversation, employee=actor.employee)
        _add_participant(conversation, employee=employee, candidate=candidate)
    else:
        _add_participant(conversation, employee=actor.employee)
    return conversation


def _clean_title(title):
    title = " ".join((title or "").split())
    if not title:
        raise ChatError(_("Give the group a name."))
    if len(title) > GROUP_TITLE_MAX:
        raise ChatError(_("The group name can be at most %(n)s characters.") % {"n": GROUP_TITLE_MAX})
    return title


def _check_people(actor, employees, candidates):
    for employee in employees:
        if not access.person_reachable(actor, employee=employee):
            raise ChatError(_("%(name)s cannot be added to this chat.") % {"name": employee.get_full_name()})
    for candidate in candidates:
        if not access.person_reachable(actor, candidate=candidate):
            raise ChatError(_("%(name)s cannot be added to this chat.") % {"name": candidate.name})


@transaction.atomic
def create_group(actor, title, employees=(), candidates=()):
    if not access.can_create_groups(actor):
        raise ChatError(_("You do not have permission to create groups."))
    title = _clean_title(title)
    employees = [e for e in employees if e.pk != actor.employee.pk]
    candidates = list(candidates)
    if not employees and not candidates:
        raise ChatError(_("Add at least one person to the group."))
    if len(employees) + len(candidates) + 1 > GROUP_MAX_MEMBERS:
        raise ChatError(_("A group can have at most %(n)s members.") % {"n": GROUP_MAX_MEMBERS})
    _check_people(actor, employees, candidates)
    conversation = Conversation.objects.create(
        kind=Conversation.GROUP, title=title, company=actor.company(), created_by=actor.employee
    )
    _add_participant(conversation, employee=actor.employee, is_admin=True)
    for employee in employees:
        _add_participant(conversation, employee=employee)
    for candidate in candidates:
        _add_participant(conversation, candidate=candidate)
    _system_message(
        conversation,
        _("%(name)s created the group \"%(title)s\"") % {"name": actor.employee.get_full_name(), "title": title},
        actor=actor,
    )
    _announce(conversation, "conversation")
    return conversation


@transaction.atomic
def add_members(actor, conversation, employees=(), candidates=()):
    if not access.can_manage_group(actor, conversation):
        raise ChatError(_("Only the group's admins can add people."))
    _check_people(actor, employees, candidates)
    active = conversation.participants.filter(left_at__isnull=True).count()
    added = []
    for employee in employees:
        participant, created = _add_participant(conversation, employee=employee)
        if created:
            added.append(participant)
    for candidate in candidates:
        participant, created = _add_participant(conversation, candidate=candidate)
        if created:
            added.append(participant)
    if active + len(added) > GROUP_MAX_MEMBERS:
        raise ChatError(_("A group can have at most %(n)s members.") % {"n": GROUP_MAX_MEMBERS})
    if added:
        names = ", ".join(p.display_name() for p in added)
        _system_message(
            conversation,
            _("%(name)s added %(people)s") % {"name": actor.employee.get_full_name(), "people": names},
            actor=actor,
        )
        _announce(conversation, "conversation")
    return added


@transaction.atomic
def remove_member(actor, conversation, participant):
    if participant.conversation_id != conversation.pk or participant.left_at is not None:
        raise ChatError(_("This person is not in the group."))
    me = access.membership(actor, conversation)
    if me is not None and me.pk == participant.pk:
        return leave_group(actor, conversation)
    if not access.can_manage_group(actor, conversation, me):
        raise ChatError(_("Only the group's admins can remove people."))
    keys = _member_keys(conversation)
    participant.left_at = timezone.now()
    participant.is_admin = False
    participant.save(update_fields=["left_at", "is_admin"])
    _system_message(
        conversation,
        _("%(name)s removed %(person)s") % {"name": actor.employee.get_full_name(), "person": participant.display_name()},
        actor=actor,
    )
    _ensure_admin(conversation)
    _announce(conversation, "conversation", keys)


@transaction.atomic
def leave_group(actor, conversation):
    if conversation.kind != Conversation.GROUP:
        raise ChatError(_("You can only leave a group."))
    me = access.membership(actor, conversation)
    if me is None:
        raise ChatError(_("You are not in this group."))
    keys = _member_keys(conversation)
    me.left_at = timezone.now()
    me.is_admin = False
    me.save(update_fields=["left_at", "is_admin"])
    _system_message(conversation, _("%(name)s left") % {"name": me.display_name()})
    _ensure_admin(conversation)
    _announce(conversation, "conversation", keys)


def _ensure_admin(conversation):
    """A group whose last admin left gets its longest-standing employee member as admin."""
    members = conversation.participants.filter(left_at__isnull=True)
    if members.filter(is_admin=True).exists():
        return
    heir = members.filter(employee__isnull=False).order_by("joined_at", "pk").first()
    if heir is not None:
        heir.is_admin = True
        heir.save(update_fields=["is_admin"])


@transaction.atomic
def make_admin(actor, conversation, participant):
    if not access.can_manage_group(actor, conversation):
        raise ChatError(_("Only the group's admins can do this."))
    if participant.conversation_id != conversation.pk or participant.left_at is not None:
        raise ChatError(_("This person is not in the group."))
    if participant.is_candidate():
        raise ChatError(_("A candidate cannot be a group admin."))
    participant.is_admin = True
    participant.save(update_fields=["is_admin"])
    _announce(conversation, "conversation")


@transaction.atomic
def rename_group(actor, conversation, title):
    if not access.can_manage_group(actor, conversation):
        raise ChatError(_("Only the group's admins can rename it."))
    title = _clean_title(title)
    if title == conversation.title:
        return
    conversation.title = title
    conversation.save(update_fields=["title"])
    _system_message(
        conversation,
        _("%(name)s renamed the group to \"%(title)s\"") % {"name": actor.employee.get_full_name(), "title": title},
        actor=actor,
    )
    _announce(conversation, "conversation")


# --------------------------------------------------------------------------
# sending, deleting, reading
# --------------------------------------------------------------------------


def _local_midnight():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def candidate_messages_today(candidate, setting=None):
    """How many messages the candidate sent since midnight (all their chats; system messages never count)."""
    setting = setting or ChatSetting.current()
    sent = Message.objects.filter(
        sender__candidate=candidate,
        sender__employee__isnull=True,
        is_system=False,
        created_at__gte=_local_midnight(),
    )
    if not setting.candidate_limit_in_onboarding_chats:
        sent = sent.filter(conversation__purpose="")
    return sent.count()


def candidate_messages_left(actor, conversation, setting=None):
    """None when no daily limit applies to this actor here, else how many they may still send today."""
    if not actor.is_candidate:
        return None
    setting = setting or ChatSetting.current()
    if conversation.purpose and not setting.candidate_limit_in_onboarding_chats:
        return None
    return max(setting.candidate_daily_limit - candidate_messages_today(actor.candidate, setting), 0)


def send_blocked_reason(actor, conversation, member):
    """Why this person cannot send here right now, or None."""
    if member is None:
        return _("You are not part of this chat.")
    if conversation.read_only:
        return conversation.read_only_reason or _("This chat is closed. You can still read it.")
    if conversation.kind == Conversation.DIRECT:
        other = other_participant(conversation, member)
        if participant_gone(other):
            return _("%(name)s is no longer available on chat.") % {"name": other.display_name() if other else _("This person")}
    return None


@transaction.atomic
def send_message(actor, conversation, body="", upload=None):
    member = access.membership(actor, conversation)
    reason = send_blocked_reason(actor, conversation, member)
    if reason:
        raise ChatError(reason)
    setting = ChatSetting.current()
    body = (body or "").strip()
    if not body and upload is None:
        raise ChatError(_("Type a message or attach a file."))
    if len(body) > setting.max_message_length:
        raise ChatError(
            _("A message can be at most %(n)s characters.") % {"n": setting.max_message_length}
        )
    left = candidate_messages_left(actor, conversation, setting)
    if left is not None and left <= 0:
        raise ChatError(
            _("You have reached today's limit of %(n)s messages. You can send more tomorrow.")
            % {"n": setting.candidate_daily_limit}
        )
    attachment_name = ""
    if upload is not None:
        attachment_name = os.path.basename(upload.name)[:255]
        extension = attachment_name.rsplit(".", 1)[-1].lower() if "." in attachment_name else ""
        if extension not in ALLOWED_EXTENSIONS:
            raise ChatError(_("This type of file cannot be sent."))
        if upload.size > setting.max_attachment_mb * 1024 * 1024:
            raise ChatError(_("A file can be at most %(n)s MB.") % {"n": setting.max_attachment_mb})
    now = timezone.now()
    message = Message(conversation=conversation, sender=member, body=body, created_at=now)
    if upload is not None:
        message.attachment = upload
        message.attachment_name = attachment_name
    message.save()
    Conversation.objects.filter(pk=conversation.pk).update(last_message_at=now)
    Participant.objects.filter(pk=member.pk).update(last_read_at=now)
    _announce(conversation, "message")
    return message


@transaction.atomic
def delete_message(actor, message):
    """Delete for everyone: the text and file go, a "This message was deleted" placeholder stays."""
    if not access.can_delete_message(actor, message):
        raise ChatError(_("You can only delete your own messages."))
    if message.attachment:
        message.attachment.delete(save=False)
    message.body = ""
    message.attachment = None
    message.attachment_name = ""
    message.deleted_at = timezone.now()
    message.save(update_fields=["body", "attachment", "attachment_name", "deleted_at"])
    _announce(message.conversation, "message")


def mark_read(actor, conversation):
    member = access.membership(actor, conversation)
    if member is None:
        return
    Participant.objects.filter(pk=member.pk).update(last_read_at=timezone.now())
    # the person's other open tabs refresh their unread dot
    realtime.notify([actor.key], "read", conversation.pk)


def visible_messages(conversation, member):
    """A group member sees the messages from when they joined."""
    messages = conversation.messages.select_related("sender__employee", "sender__candidate")
    if conversation.kind == Conversation.GROUP:
        messages = messages.filter(created_at__gte=member.joined_at)
    return messages


# --------------------------------------------------------------------------
# lists and unread
# --------------------------------------------------------------------------


def _unread_q(prefix="conversation__messages__"):
    since = Coalesce(F("last_read_at"), F("joined_at"))
    return (
        Q(**{f"{prefix}created_at__gt": since})
        & Q(**{f"{prefix}deleted_at__isnull": True})
        & (Q(**{f"{prefix}sender__isnull": True}) | ~Q(**{f"{prefix}sender": F("pk")}))
    )


def memberships(actor):
    if actor is None:
        return Participant.objects.none()
    return Participant.objects.filter(actor.participant_filter(), left_at__isnull=True)


def has_unread(actor):
    """True when any of the actor's conversations has a message they have not read (the top-bar dot)."""
    return (
        memberships(actor)
        .annotate(unread=Count("conversation__messages", filter=_unread_q()))
        .filter(unread__gt=0)
        .exists()
    )


def conversation_rows(actor, query=""):
    """The actor's conversations, newest first, each with its title, avatar, last message and unread count."""
    # the preview shows the newest message still there: a deleted one would only say "This message was deleted"
    last_message = Message.objects.filter(conversation=OuterRef("conversation"), deleted_at__isnull=True).order_by(
        "-created_at", "-id"
    )
    rows = (
        memberships(actor)
        .select_related("conversation")
        .annotate(
            unread=Count("conversation__messages", filter=_unread_q()),
            last_message_id=Subquery(last_message.values("id")[:1]),
        )
        .order_by("-conversation__last_message_at", "-conversation__id")
    )
    rows = list(rows)
    last_ids = [r.last_message_id for r in rows if r.last_message_id]
    last_by_id = {
        m.pk: m
        for m in Message.objects.filter(pk__in=last_ids).select_related("sender__employee", "sender__candidate")
    }
    direct_ids = [r.conversation_id for r in rows if r.conversation.kind == Conversation.DIRECT]
    others = {}
    for participant in Participant.objects.filter(conversation_id__in=direct_ids).select_related(
        "employee__employee_work_info__job_position_id", "candidate"
    ):
        others.setdefault(participant.conversation_id, []).append(participant)
    result = []
    query = (query or "").strip().lower()
    for row in rows:
        conversation = row.conversation
        other = None
        if conversation.kind == Conversation.DIRECT:
            other = next((p for p in others.get(conversation.pk, []) if p.pk != row.pk), None)
            title = other.display_name() if other else _("Unknown")
        else:
            title = conversation.title
        if query and query not in str(title).lower():
            continue
        last = last_by_id.get(row.last_message_id)
        tag = ""
        if conversation.purpose:
            from chat.onboarding import purpose_label

            holder = min((p.pk for p in others.get(conversation.pk, [])), default=None)
            tag = purpose_label(conversation, row, holder)
        result.append(
            {
                "conversation": conversation,
                "member": row,
                "other": other,
                "title": title,
                "avatar": other.avatar() if other else None,
                "initials": _initials(title),
                "last": last,
                "preview": message_preview(last, row),
                "unread": row.unread,
                "tag": tag,
            }
        )
    return result


def _initials(title):
    parts = [p for p in str(title).split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def message_preview(message, member):
    if message is None:
        return ""
    if message.is_deleted:
        return _("This message was deleted")
    text = message.body or (("📎 " + message.attachment_name) if message.attachment_name else "")
    if message.is_system:
        return text
    if message.sender_id == member.pk:
        return _("You: %(text)s") % {"text": text}
    if member.conversation.kind == Conversation.GROUP and message.sender is not None:
        first = message.sender.display_name().split()[0] if message.sender.display_name() else ""
        return f"{first}: {text}"
    return text


def is_image(message):
    name = message.attachment_name or ""
    return "." in name and name.rsplit(".", 1)[-1].lower() in IMAGE_EXTENSIONS
