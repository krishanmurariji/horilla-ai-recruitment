"""
entra_id/models.py

Microsoft Entra ID (formerly Azure AD): the keys HRMS uses to read the company's Microsoft users, the
link between a Microsoft account and an employee, and the history of the user syncs.
"""

import re
from datetime import timedelta

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from horilla.crypto_fields import UNDECRYPTABLE, EncryptedTextField

GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class EntraConfig(models.Model):
    """
    The one Entra ID set-up of this HRMS (always the row with id 1), in Settings > Microsoft Entra ID.

    sync_started_at doubles as the "a sync is running" marker: a sync claims it in one database update, so
    the automatic sync and a "Sync now" click (from any web worker) never run at the same time.
    """

    tenant_id = models.CharField(max_length=36, blank=True, default="", verbose_name=_("Directory (tenant) ID"))
    client_id = models.CharField(max_length=36, blank=True, default="", verbose_name=_("Application (client) ID"))
    client_secret = EncryptedTextField(blank=True, default="", verbose_name=_("Client secret"))
    auto_sync = models.BooleanField(default=True, verbose_name=_("Sync automatically"))
    sync_every_hours = models.PositiveSmallIntegerField(
        default=3,
        validators=[MinValueValidator(1), MaxValueValidator(24)],
        verbose_name=_("Repeat every (hours)"),
    )
    signin_enabled = models.BooleanField(default=False, verbose_name=_("Sign in with Microsoft"))

    sync_started_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_attempt_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_success_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_status = models.CharField(max_length=20, blank=True, default="", editable=False)
    last_message = models.CharField(max_length=500, blank=True, default="", editable=False)
    failure_notified = models.BooleanField(default=False, editable=False)
    # outcome of the last connection test or sync: True works, False failed, None not checked since the keys changed
    connection_ok = models.BooleanField(null=True, blank=True, editable=False)
    connection_message = models.CharField(max_length=500, blank=True, default="", editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Microsoft Entra ID settings")
        default_permissions = ("view", "change")
        permissions = (
            ("run_entra_sync", _("Run the Microsoft Entra ID user sync")),
            ("test_entra_connection", _("Test the Microsoft Entra ID connection")),
        )

    def __str__(self):
        return str(_("Microsoft Entra ID settings"))

    @classmethod
    def current(cls):
        config, _created = cls.objects.get_or_create(pk=1)
        return config

    @property
    def has_secret(self):
        return bool(self.client_secret) and self.client_secret != UNDECRYPTABLE

    @property
    def is_configured(self):
        return bool(GUID.match(self.tenant_id or "") and GUID.match(self.client_id or "") and self.has_secret)

    @property
    def is_running(self):
        from entra_id.sync import STALE_AFTER

        return bool(self.sync_started_at and self.sync_started_at > timezone.now() - STALE_AFTER)

    @property
    def next_auto_sync_at(self):
        if not (self.auto_sync and self.is_configured):
            return None
        if self.last_attempt_at is None:
            return timezone.now()
        return self.last_attempt_at + timedelta(hours=self.sync_every_hours)


class EntraUserLink(models.Model):
    """Which Microsoft account belongs to which employee; set by the sync, used by Sign in with Microsoft."""

    employee = models.OneToOneField(
        "employee.Employee", on_delete=models.CASCADE, related_name="entra_link", verbose_name=_("Employee")
    )
    object_id = models.CharField(max_length=64, unique=True, verbose_name=_("Microsoft user ID"))
    user_principal_name = models.CharField(max_length=254, blank=True, default="")
    mail = models.CharField(max_length=254, blank=True, default="")
    account_enabled = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = _("Microsoft account link")
        default_permissions = ()

    def __str__(self):
        return f"{self.employee} - {self.user_principal_name}"


class EntraSyncRun(models.Model):
    """One run of the user sync, for the history on the settings page (the newest 100 are kept)."""

    MANUAL, AUTO = "manual", "auto"
    TRIGGERS = ((MANUAL, _("Sync now")), (AUTO, _("Automatic")))
    RUNNING, SUCCESS, PARTIAL, FAILED = "running", "success", "partial", "failed"
    STATUSES = ((RUNNING, _("Running")), (SUCCESS, _("Done")), (PARTIAL, _("Done, with conflicts")), (FAILED, _("Failed")))

    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=10, choices=TRIGGERS, default=MANUAL)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=10, choices=STATUSES, default=RUNNING)
    microsoft_users = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    already_set = models.PositiveIntegerField(default=0)
    different = models.PositiveIntegerField(default=0)
    conflicts = models.PositiveIntegerField(default=0)
    not_matched = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=500, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = _("Microsoft Entra ID sync")
        ordering = ("-started_at", "-id")
        default_permissions = ("view",)

    def __str__(self):
        return f"{self.get_trigger_display()} {self.started_at:%Y-%m-%d %H:%M}"

    @property
    def is_finished(self):
        return self.status != self.RUNNING
