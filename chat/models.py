"""
chat/models.py

A conversation is one-to-one ("direct") or a group. Its members are Participants, and each member is an
employee or a candidate. A candidate is not a login user: the portal keeps them in the session. So a member
points at the person, not at a user account. When a candidate later becomes an employee, the same
Participant row gets the employee filled in as well, and the conversation history stays with them
(Phase 2).

Permissions (Settings > Users > Permissions, "Chat" group). Each action has its own permission:

* change_startchat          search people (employees and candidates of the same company) and open a
                            one-to-one chat with them
* change_creategroupchat    create group chats
* change_moderatechat       delete anyone's message and manage any group
* view_chatsetting          open Settings > Chat
* change_chatsetting        change Settings > Chat

Reading and replying in a conversation you are a member of needs no permission. That is how candidates, and
everyone without "Start chats", use chats that someone else (or the system) opened with them.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from horilla.models import sensitive_upload_path


class ChatSetting(models.Model):
    """The one row of chat settings (Settings > Chat)."""

    candidate_daily_limit = models.PositiveIntegerField(
        default=20,
        verbose_name=_("Messages a candidate can send per day"),
        help_text=_("Counted across all of a candidate's chats, from midnight to midnight."),
    )
    max_message_length = models.PositiveIntegerField(
        default=2000, verbose_name=_("Longest message (characters)")
    )
    max_attachment_mb = models.PositiveIntegerField(
        default=10, verbose_name=_("Largest attachment (MB)")
    )
    candidate_limit_in_onboarding_chats = models.BooleanField(
        default=True,
        verbose_name=_("Daily limit also applies in Reporting Manager and Buddy chats"),
    )

    _no_permission_model = False

    class Meta:
        verbose_name = _("Chat settings")
        verbose_name_plural = _("Chat settings")

    def __str__(self):
        return "Chat settings"

    @classmethod
    def current(cls):
        setting, _created = cls.objects.get_or_create(pk=1)
        return setting


class Conversation(models.Model):
    DIRECT = "direct"
    GROUP = "group"
    KINDS = [(DIRECT, _("One-to-one")), (GROUP, _("Group"))]

    # set by the system (Phase 2): the Reporting Manager / Buddy chats made when onboarding is finalized
    PURPOSE_NONE = ""
    PURPOSE_REPORTING_MANAGER = "reporting_manager"
    PURPOSE_BUDDY = "buddy"
    PURPOSES = [
        (PURPOSE_NONE, _("Chat")),
        (PURPOSE_REPORTING_MANAGER, _("Reporting Manager")),
        (PURPOSE_BUDDY, _("Buddy")),
    ]

    kind = models.CharField(max_length=10, choices=KINDS)
    title = models.CharField(max_length=80, blank=True, default="")
    company = models.ForeignKey(
        "base.Company", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(
        "employee.Employee", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # newest message first in the list; set on every send
    last_message_at = models.DateTimeField(default=timezone.now, db_index=True)
    purpose = models.CharField(max_length=20, choices=PURPOSES, blank=True, default="")
    # a frozen conversation keeps its history but takes no new messages
    read_only = models.BooleanField(default=False)
    read_only_reason = models.CharField(max_length=200, blank=True, default="")
    # one-to-one chats only: the two people, sorted ("c12:e3", "e3:e9"), so the same pair never gets two
    direct_key = models.CharField(max_length=40, null=True, blank=True, unique=True)

    _no_permission_model = True

    class Meta:
        ordering = ["-last_message_at", "-id"]

    def __str__(self):
        return self.title or f"Conversation {self.pk}"


class Participant(models.Model):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="participants"
    )
    employee = models.ForeignKey(
        "employee.Employee",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chat_memberships",
    )
    candidate = models.ForeignKey(
        "recruitment.Candidate",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chat_memberships",
    )
    is_admin = models.BooleanField(default=False)
    joined_at = models.DateTimeField(default=timezone.now)
    left_at = models.DateTimeField(null=True, blank=True)
    last_read_at = models.DateTimeField(null=True, blank=True)

    _no_permission_model = True

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(employee__isnull=False) | Q(candidate__isnull=False),
                name="chat_participant_is_someone",
            ),
        ]

    def __str__(self):
        return self.display_name()

    @property
    def active(self):
        return self.left_at is None

    def person(self):
        """The employee once there is one (a converted candidate counts as the employee), else the candidate."""
        return self.employee or self.candidate

    def is_candidate(self):
        return self.employee_id is None

    def display_name(self):
        if self.employee_id:
            return self.employee.get_full_name()
        return self.candidate.name or _("Candidate")

    def avatar(self):
        return self.person().get_avatar()

    def subtitle(self):
        if self.employee_id:
            position = self.employee.get_job_position()
            return str(position) if position else ""
        return str(_("Candidate"))


class Message(models.Model):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    # None for a system message ("Priya is your Reporting Manager", "Asha added Ravi")
    sender = models.ForeignKey(
        Participant, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages"
    )
    body = models.TextField(blank=True, default="")
    attachment = models.FileField(upload_to=sensitive_upload_path, null=True, blank=True)
    attachment_name = models.CharField(max_length=255, blank=True, default="")
    is_system = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    _no_permission_model = True

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.body[:50]

    @property
    def is_deleted(self):
        return self.deleted_at is not None


# --------------------------------------------------------------------------
# Permission switches only (no table of their own). Each gives one action its own row in the permission grid.
# --------------------------------------------------------------------------


class StartChat(Conversation):
    """``change_startchat``: search employees and candidates of your company and start one-to-one chats."""

    _no_permission_model = False

    class Meta:
        proxy = True
        verbose_name = _("Start chats")
        verbose_name_plural = _("Start chats")


class CreateGroupChat(Conversation):
    """``change_creategroupchat``: create group chats."""

    _no_permission_model = False

    class Meta:
        proxy = True
        verbose_name = _("Create group chats")
        verbose_name_plural = _("Create group chats")


class ModerateChat(Conversation):
    """``change_moderatechat``: delete anyone's message and manage any group's members."""

    _no_permission_model = False

    class Meta:
        proxy = True
        verbose_name = _("Moderate chats")
        verbose_name_plural = _("Moderate chats")
