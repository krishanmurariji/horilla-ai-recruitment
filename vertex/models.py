"""
vertex/models.py

Ariel Vertex projects, ported from ArielVertex (Project, ProjectMember, ProjectDocument,
ProjectComment, ProjectCall). ArielVertex is the source of truth.

Access is plain Ariel HR Groups and Permissions. Every model gets the standard
view/add/change/delete permissions, which appear in the existing permission grid:

* view_project         see the Vertex Projects pages (only projects the user is a member of)
* view_allprojects     see every project   (proxy model "Project - all projects")
* add_project          create projects
* change_project       edit a project the user manages (PM / PC on it)
* change_allprojects   edit any project
* add/change/delete_projectmember, add/delete_projectdocument, add_projectcall ...

Superusers (admin) always pass every permission check, as in the rest of Ariel HR.
"""

import os
from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Coalesce
from django.utils.html import conditional_escape
from django.utils.translation import gettext_lazy as _


def _person(employee, missing="-"):
    """A person's name for a table cell. Lists print what a ``get_*`` method returns as trusted HTML,
    so the name is escaped here: a name with markup in it must show as text, never run."""
    return conditional_escape(employee.get_full_name()) if employee else missing


def _day(value):
    """A date for a list column, '-' when empty. The page puts it in the company's own date format."""
    return value or "-"


class ProjectStatus(models.TextChoices):
    PLANNING = "planning", _("Planning")
    ACTIVE = "active", _("Active")
    ON_HOLD = "on_hold", _("On hold")
    COMPLETED = "completed", _("Completed")
    CANCELLED = "cancelled", _("Cancelled")


class ProjectHealth(models.TextChoices):
    GREEN = "green", _("Green")
    AMBER = "amber", _("Amber")
    RED = "red", _("Red")


# the tooltip wherever a project's health is shown, and the hint under the field where it is chosen
HEALTH_HINT = _("Green: on track. Amber: some risk, needs attention. Red: off track, needs action now.")


class Priority(models.IntegerChoices):
    LOW = 0, _("Low")
    MEDIUM = 1, _("Medium")
    HIGH = 2, _("High")
    CRITICAL = 3, _("Critical")


class ProjectRole(models.TextChoices):
    """Role a person holds on one specific project."""

    PROJECT_MANAGER = "project_manager", _("Project Manager")
    PROJECT_COORDINATOR = "project_coordinator", _("Project Coordinator")
    TECHNICAL_LEAD = "technical_lead", _("Technical Lead")
    BUSINESS_PERSON = "business_person", _("Business Person")
    DEVELOPER = "developer", _("Developer")
    QA = "qa", _("QA")
    MEMBER = "member", _("Member")


class DocumentCategory(models.TextChoices):
    REQUIREMENT = "requirement", _("Requirement")
    TECHNICAL = "technical", _("Technical")
    DEMO = "demo", _("Demo")
    CUSTOMER_CALL_RECORDING = "customer_call_recording", _("Customer call recording")
    MEETING_NOTES = "meeting_notes", _("Meeting notes")
    DEPLOYMENT = "deployment", _("Deployment")
    SCOPE = "scope", _("Scope")
    OTHER = "other", _("Other")


class Visibility(models.IntegerChoices):
    """Who may see a document. Ascending = more open."""

    INTERNAL = 0, _("Internal")
    BUSINESS_VISIBLE = 1, _("Business visible")
    CLIENT_SHAREABLE = 2, _("Client shareable")


class CallType(models.TextChoices):
    CUSTOMER = "customer", _("Customer")
    INTERNAL = "internal", _("Internal")


class Project(models.Model):
    """Project master record and root of the project workspace."""

    code = models.CharField(max_length=30, unique=True, verbose_name=_("Code"))
    name = models.CharField(max_length=200, verbose_name=_("Name"))
    description = models.TextField(blank=True, default="", verbose_name=_("Description"))
    status = models.CharField(
        max_length=20, choices=ProjectStatus.choices, default=ProjectStatus.ACTIVE
    )
    health = models.CharField(
        max_length=10, choices=ProjectHealth.choices, default=ProjectHealth.GREEN
    )
    priority = models.IntegerField(choices=Priority.choices, default=Priority.MEDIUM)
    start_date = models.DateField(verbose_name=_("Start date"))
    expected_end_date = models.DateField(
        null=True, blank=True, verbose_name=_("Expected end date")
    )
    client_name = models.CharField(max_length=200, blank=True, default="")
    business_owner = models.CharField(max_length=200, blank=True, default="")
    tags = models.CharField(max_length=300, blank=True, default="", help_text=_("Comma separated"))
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        "employee.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Project")
        verbose_name_plural = _("Projects")
        ordering = ["-priority", "name"]

    def __str__(self):
        return f"{self.code} - {self.name}"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-project", args=[self.pk])

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-project-edit", args=[self.pk])

    def redirect(self):
        """onclick attribute that opens the project workspace (used by the list rows)."""
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_avatar(self):
        return f"https://ui-avatars.com/api/?name={self.code}&background=random&bold=true"

    def get_initials(self):
        words = [w for w in self.name.replace("-", " ").split() if w[:1].isalnum()]
        letters = "".join(w[0] for w in words[:2]) or self.code[:2]
        return letters.upper()

    def get_member_count(self):
        return sum(1 for m in self.members.all() if m.is_active)

    def get_health_html(self):
        from django.utils.html import format_html

        colour = {"green": "#16a34a", "amber": "#f59e0b", "red": "#dc2626"}.get(self.health, "#6b7280")
        return format_html(
            '<span title="{}" style="display:inline-flex;align-items:center;gap:6px;cursor:help">'
            '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
            HEALTH_HINT,
            colour,
            self.get_health_display(),
        )

    def get_card_view_subtitle(self):
        from django.utils.html import format_html

        return format_html(
            '<div class="my-2">{}: <span class="font-semibold">{}</span></div>'
            '<div class="mb-2">{}: {}</div>'
            "<div>{}: <span class=\"font-semibold\">{}</span> &middot; {}: {}</div>",
            _("Status"), self.get_status_display(),
            _("Health"), self.get_health_html(),
            _("Priority"), self.get_priority_display(),
            _("Team"), self.get_member_count(),
        )

    @property
    def tag_list(self):
        return [t.strip() for t in self.tags.split(",") if t.strip()]


class AllProjects(Project):
    """
    Permission switch only: holding ``view_allprojects`` shows every project (not just the
    ones the user is a member of) and ``change_allprojects`` allows editing any project.
    A proxy so it appears as its own row in the permission grid. It has no table.
    """

    class Meta:
        proxy = True
        verbose_name = _("Project (all projects)")
        verbose_name_plural = _("Projects (all projects)")


class ProjectMember(models.Model):
    """Join of an employee to a project with their role and allocation."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="members")
    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_memberships"
    )
    role_on_project = models.CharField(
        max_length=30, choices=ProjectRole.choices, default=ProjectRole.DEVELOPER
    )
    allocation_pct = models.PositiveSmallIntegerField(default=100)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = _("Project member")
        verbose_name_plural = _("Project members")
        constraints = [
            models.UniqueConstraint(
                fields=["project", "employee"], name="vertex_one_membership_per_project"
            )
        ]

    def __str__(self):
        return f"{self.employee} on {self.project.code}"


def document_path(instance, filename):
    return f"vertex/projectdocument/file/{filename}"


class ProjectDocument(models.Model):
    """A project file or video link. Downloads go through an authorised view."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    category = models.CharField(
        max_length=30, choices=DocumentCategory.choices, default=DocumentCategory.OTHER
    )
    visibility = models.IntegerField(choices=Visibility.choices, default=Visibility.INTERNAL)
    is_video_link = models.BooleanField(default=False)
    video_url = models.URLField(max_length=2048, blank=True, default="")
    # the call HRMS collected it from by itself (vertex/call_sync.py); empty for what a person added
    call = models.ForeignKey(
        "vertex.ProjectCall", null=True, blank=True, on_delete=models.SET_NULL, related_name="documents", editable=False
    )
    file = models.FileField(upload_to=document_path, blank=True, null=True)
    file_name = models.CharField(max_length=255, blank=True, default="")
    size_bytes = models.BigIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Project document")
        verbose_name_plural = _("Project documents")
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def delete(self, *args, **kwargs):
        stored = self.file
        super().delete(*args, **kwargs)
        if stored:
            stored.delete(save=False)

    @property
    def display_name(self):
        return self.file_name or os.path.basename(self.file.name) if self.file else ""


class ProjectComment(models.Model):
    """Collaboration note visible to every member of the project."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    message = models.TextField()
    # optional hours a business person logs against the project together with the comment
    hours = models.DecimalField(
        max_digits=4, decimal_places=1, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(24)], verbose_name=_("Hours logged"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Project comment")
        verbose_name_plural = _("Project comments")
        ordering = ["created_at"]


class ProjectCall(models.Model):
    """Customer or internal call scheduled from the project screen.

    The meeting link is generated by the company's meeting provider (Google Meet or Teams, set in
    Recruitment settings) through vertex/meetings.py; ``meeting_error`` says why it could not be.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="calls")
    title = models.CharField(max_length=200)
    agenda = models.TextField(blank=True, default="")
    call_type = models.CharField(
        max_length=10, choices=CallType.choices, default=CallType.CUSTOMER
    )
    scheduled_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=30)
    attendees = models.CharField(max_length=500, blank=True, default="", help_text=_("Comma separated emails"))
    meeting_url = models.URLField(max_length=2048, blank=True, default="")
    meeting_provider = models.CharField(max_length=20, blank=True, default="")
    meeting_object_id = models.PositiveIntegerField(null=True, blank=True)
    meeting_error = models.CharField(max_length=300, blank=True, default="")
    meeting_notes = models.TextField(blank=True, default="")
    follow_up_action_items = models.TextField(blank=True, default="")
    scheduled_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Project call")
        verbose_name_plural = _("Project calls")
        ordering = ["-scheduled_at"]

    @property
    def ends_at(self):
        return self.scheduled_at + timedelta(minutes=self.duration_minutes)


class CallSyncSetting(models.Model):
    """Settings > Vertex > Call Documents & Minutes (always the row with id 1)."""

    enabled = models.BooleanField(default=False, verbose_name=_("Collect documents and minutes from Teams calls"))
    record = models.BooleanField(default=True, verbose_name=_("Record and transcribe these calls automatically"))

    class Meta:
        verbose_name = _("Call documents and minutes")
        verbose_name_plural = _("Call documents and minutes")
        default_permissions = ("view", "change")

    def __str__(self):
        return str(_("Call documents and minutes"))

    @classmethod
    def current(cls):
        setting, _created = cls.objects.get_or_create(pk=1)
        return setting


class CallSync(models.Model):
    """How far HRMS is with collecting one Teams call (vertex/call_sync.py). Machinery: nobody edits it."""

    WAITING, DONE = "waiting", "done"
    STATES = ((WAITING, _("Waiting")), (DONE, _("Done")))
    NO_MINUTES, TO_WRITE, WRITTEN, NOT_WRITTEN = "none", "to_write", "written", "failed"
    MINUTES = ((NO_MINUTES, _("None")), (TO_WRITE, _("To write")), (WRITTEN, _("Written")), (NOT_WRITTEN, _("Not written")))

    call = models.OneToOneField(ProjectCall, on_delete=models.CASCADE, related_name="sync")
    mailbox_id = models.PositiveIntegerField()  # the Outlook mailbox (outlook_auth.AzureApi) that organised the meeting
    state = models.CharField(max_length=10, choices=STATES, default=WAITING)
    next_check_at = models.DateTimeField(null=True, blank=True)
    online_meeting_id = models.CharField(max_length=500, blank=True, default="")
    chat_id = models.CharField(max_length=300, blank=True, default="")
    record_asked = models.BooleanField(default=False)
    seen = models.JSONField(default=list, blank=True)  # what was already collected, so a removed document stays removed
    skipped = models.JSONField(default=list, blank=True)  # names of shared files that could not be saved
    error = models.CharField(max_length=500, blank=True, default="")
    minutes_state = models.CharField(max_length=10, choices=MINUTES, default=NO_MINUTES)
    minutes_attempts = models.PositiveSmallIntegerField(default=0)
    minutes_next_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("Call collection")
        default_permissions = ()
        indexes = [models.Index(fields=["state", "next_check_at"], name="vertex_call_sync_due")]

    def __str__(self):
        return f"{self.call_id} - {self.state}"


# ---------------------------------------------------------------------------
# Phase 3: reviews and meeting minutes (ArielVertex ReviewRequest, ReviewMeeting,
# ProjectReview, CodeReview, MeetingMinute)
#
# * view_reviewrequest          see the Reviews page (own reviews: subject, reviewer or requester)
# * view_allreviewrequests      see every review request    (proxy "Review request (all)")
# * add_reviewrequest           request / schedule reviews  (also sees all requests, as in Vertex)
# * change_reviewrequest        schedule a request (and be PM/PC of its project)
# * add_projectreview / add_codereview   submit the outcome (assigned reviewer, or see-all)
# * view/add/change/delete_meetingminute minutes; only the person who captured them can touch them
# ---------------------------------------------------------------------------


class ReviewType(models.TextChoices):
    PROJECT_REVIEW = "project_review", _("Project review")
    CODE_REVIEW = "code_review", _("Code review")
    GENERAL_FEEDBACK = "general_feedback", _("General feedback")


def _when(value):
    """Readable local date and time for list columns, '-' when empty."""
    from django.utils import timezone

    if not value:
        return "-"
    return timezone.localtime(value).strftime("%d %b %Y, %H:%M")


class ReviewRequestStatus(models.TextChoices):
    OPEN = "open", _("Open")
    SCHEDULED = "scheduled", _("Scheduled")
    IN_PROGRESS = "in_progress", _("In progress")
    COMPLETED = "completed", _("Completed")
    CANCELLED = "cancelled", _("Cancelled")


class MeetingResponse(models.TextChoices):
    NO_RESPONSE = "no_response", _("No response")
    ACCEPTED = "accepted", _("Accepted")
    DECLINED = "declined", _("Declined")
    TENTATIVE = "tentative", _("Tentative")


class ReviewRequest(models.Model):
    """HR / management request for a project, code or general review of one employee."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="review_requests")
    subject = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_reviews_about"
    )
    requested_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="vertex_reviews_requested"
    )
    assigned_to = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="vertex_reviews_assigned",
    )
    review_type = models.CharField(
        max_length=20, choices=ReviewType.choices, default=ReviewType.PROJECT_REVIEW
    )
    status = models.CharField(
        max_length=15, choices=ReviewRequestStatus.choices, default=ReviewRequestStatus.OPEN
    )
    notes = models.TextField(blank=True, default="")
    due_date = models.DateField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Review request")
        verbose_name_plural = _("Review requests")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_review_type_display()} of {self.subject} ({self.project.code})"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-review", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_project_url(self):
        return self.project.get_absolute_url()

    def get_project_code(self):
        return conditional_escape(self.project.code)

    def get_subject_name(self):
        return _person(self.subject)

    def get_reviewer_name(self):
        return _person(self.assigned_to)

    def get_due_date(self):
        return _day(self.due_date)

    def get_meeting_time(self):
        meeting = getattr(self, "meeting", None)
        return _when(meeting.scheduled_at) if meeting else "-"

    def get_status_html(self):
        from django.utils.html import format_html

        colour = {
            "open": "#3b82f6", "scheduled": "#8b5cf6", "in_progress": "#f59e0b",
            "completed": "#16a34a", "cancelled": "#6b7280",
        }.get(self.status, "#6b7280")
        return format_html(
            '<span style="display:inline-flex;align-items:center;gap:6px">'
            '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
            colour,
            self.get_status_display(),
        )


class AllReviewRequests(ReviewRequest):
    """Permission switch only: ``view_allreviewrequests`` shows every review request."""

    class Meta:
        proxy = True
        verbose_name = _("Review request (all)")
        verbose_name_plural = _("Review requests (all)")


class ReviewMeeting(models.Model):
    """The scheduled review meeting. Its link is generated by the company's meeting provider (vertex/meetings.py)."""

    review_request = models.OneToOneField(
        ReviewRequest, on_delete=models.CASCADE, related_name="meeting"
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    scheduled_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=30)
    attendees = models.CharField(max_length=1000, blank=True, default="")
    meeting_url = models.URLField(max_length=2048, blank=True, default="")
    meeting_provider = models.CharField(max_length=20, blank=True, default="")
    meeting_object_id = models.PositiveIntegerField(null=True, blank=True)
    meeting_error = models.CharField(max_length=300, blank=True, default="")
    response_status = models.CharField(
        max_length=15, choices=MeetingResponse.choices, default=MeetingResponse.NO_RESPONSE
    )
    responded_at = models.DateTimeField(null=True, blank=True)
    scheduled_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = _("Review meeting")
        verbose_name_plural = _("Review meetings")


_RATING = [MinValueValidator(1), MaxValueValidator(5)]


class ProjectReview(models.Model):
    """Project contribution review submitted by the assigned reviewer (PM / PC)."""

    review_request = models.OneToOneField(
        ReviewRequest, on_delete=models.CASCADE, related_name="project_review"
    )
    reviewer = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    delivery_rating = models.PositiveSmallIntegerField(validators=_RATING)
    ownership_rating = models.PositiveSmallIntegerField(validators=_RATING)
    collaboration_rating = models.PositiveSmallIntegerField(validators=_RATING)
    strengths = models.TextField(blank=True, default="")
    observations = models.TextField(blank=True, default="")
    action_items = models.TextField(blank=True, default="")
    submitted_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Project review")
        verbose_name_plural = _("Project reviews")


class CodeReview(models.Model):
    """Technical review outcome captured by a Technical Lead."""

    review_request = models.OneToOneField(
        ReviewRequest, on_delete=models.CASCADE, related_name="code_review"
    )
    reviewer = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    code_quality_rating = models.PositiveSmallIntegerField(validators=_RATING)
    architecture_rating = models.PositiveSmallIntegerField(validators=_RATING)
    testing_rating = models.PositiveSmallIntegerField(validators=_RATING)
    strengths = models.TextField(blank=True, default="")
    observations = models.TextField(blank=True, default="")
    blockers = models.TextField(blank=True, default="")
    action_items = models.TextField(blank=True, default="")
    submitted_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Code review")
        verbose_name_plural = _("Code reviews")


class MinuteStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    PREVIEW = "preview", _("Preview")
    APPROVED = "approved", _("Approved")
    SENT = "sent", _("Sent")


class MeetingMinute(models.Model):
    """
    Notes captured -> minutes generated -> previewed -> approved -> sent to attendees.
    Editing approved or sent minutes sends them back to Preview so they are approved again.
    """

    title = models.CharField(max_length=200)
    meeting_date = models.DateTimeField()
    location = models.CharField(max_length=200, blank=True, default="")
    attendees = models.TextField(blank=True, default="", help_text=_("Emails, comma or line separated"))
    raw_notes = models.TextField(blank=True, default="")
    minutes_text = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, choices=MinuteStatus.choices, default=MinuteStatus.DRAFT)
    # the minutes outlive the person who wrote them
    created_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="vertex_minutes"
    )
    approved_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_count = models.PositiveIntegerField(default=0)
    # the project call these minutes were written from by themselves (vertex/call_sync.py)
    call = models.OneToOneField(
        ProjectCall, null=True, blank=True, on_delete=models.SET_NULL, related_name="minutes", editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Meeting minute")
        verbose_name_plural = _("Meeting minutes")
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-minute", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-minute-edit", args=[self.pk])

    def get_delete_url(self):
        from django.urls import reverse

        return reverse("vertex-minute-delete", args=[self.pk])

    def get_meeting_when(self):
        return _when(self.meeting_date)

    def get_sent_display(self):
        return f"{_when(self.sent_at)} ({self.sent_count}x)" if self.sent_at else "-"

    def get_status_html(self):
        from django.utils.html import format_html

        colour = {
            "draft": "#6b7280", "preview": "#8b5cf6", "approved": "#16a34a", "sent": "#0ea5e9",
        }.get(self.status, "#6b7280")
        return format_html(
            '<span style="display:inline-flex;align-items:center;gap:6px">'
            '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
            colour,
            self.get_status_display(),
        )


# ---------------------------------------------------------------------------
# Status updates (ArielVertex StatusUpdate): a developer daily / weekly update on a project
# the person is assigned to.
#
# * view_statusupdate        see the Status Updates page (own updates) and the project tab
# * add_statusupdate         submit an update (only for projects the person is a member of)
# * view_allstatusupdates    see internal notes and the consolidated summary (proxy "Status update (all)")
# ---------------------------------------------------------------------------


class UpdateStatus(models.TextChoices):
    ON_TRACK = "on_track", _("On track")
    AT_RISK = "at_risk", _("At risk")
    BLOCKED = "blocked", _("Blocked")
    COMPLETED = "completed", _("Completed")


class StatusUpdate(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="status_updates")
    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_status_updates"
    )
    update_date = models.DateField(verbose_name=_("Date"))
    work_completed = models.TextField(verbose_name=_("Work completed"), max_length=4000)
    next_planned_work = models.TextField(blank=True, default="", verbose_name=_("Next planned work"))
    blockers = models.TextField(blank=True, default="")
    dependencies = models.TextField(blank=True, default="")
    # the total of the two below, kept in step on every save (so the list and the reports keep one number to read)
    hours_spent = models.DecimalField(
        max_digits=4, decimal_places=1, default=8,
        validators=[MinValueValidator(0), MaxValueValidator(24)], verbose_name=_("Hours"),
    )
    billable_hours = models.DecimalField(
        max_digits=4, decimal_places=1, default=8,
        validators=[MinValueValidator(0), MaxValueValidator(24)], verbose_name=_("Billable hours"),
    )
    non_billable_hours = models.DecimalField(
        max_digits=4, decimal_places=1, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(24)], verbose_name=_("Non-billable hours"),
    )
    status = models.CharField(
        max_length=10, choices=UpdateStatus.choices, default=UpdateStatus.ON_TRACK
    )
    internal_note = models.TextField(
        blank=True, default="", verbose_name=_("Internal note"),
        help_text=_("Never shown to business people."),
    )
    client_shareable_summary = models.TextField(
        blank=True, default="", max_length=2000, verbose_name=_("Client-shareable summary"),
        help_text=_("The only part rolled into the business summary."),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Status update")
        verbose_name_plural = _("Status updates")
        ordering = ["-update_date", "-created_at"]

    def __str__(self):
        return f"{self.employee} - {self.project.code} - {self.update_date}"

    def save(self, *args, **kwargs):
        self.hours_spent = (self.billable_hours or 0) + (self.non_billable_hours or 0)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"billable_hours", "non_billable_hours"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, "hours_spent"}
        super().save(*args, **kwargs)

    def get_hours_display(self):
        return f"{self.hours_spent}h ({self.billable_hours}b / {self.non_billable_hours}nb)"

    # cells of the Status Updates page, where ``summary_only`` (set by access.listed_status_updates) marks an
    # update the reader may see only as its client summary
    def get_employee_name(self):
        return _person(self.employee)

    def get_listed_hours(self):
        return "-" if getattr(self, "summary_only", False) else self.get_hours_display()

    @property
    def listed_work(self):
        if getattr(self, "summary_only", False):
            return self.client_shareable_summary or _("(No client summary provided.)")
        return self.work_completed

    @property
    def listed_blockers(self):
        return "-" if getattr(self, "summary_only", False) else self.blockers

    def get_status_html(self):
        from django.utils.html import format_html

        colour = {"on_track": "#16a34a", "at_risk": "#f59e0b", "blocked": "#dc2626", "completed": "#0ea5e9"}.get(
            self.status, "#6b7280"
        )
        return format_html(
            '<span style="display:inline-flex;align-items:center;gap:6px">'
            '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
            colour,
            self.get_status_display(),
        )

    def get_project_code(self):
        return conditional_escape(self.project.code)

    def get_project_url(self):
        return self.project.get_absolute_url()

    def display_rows(self, show_internal):
        """
        The answers the project's Status tab shows, in order, as dicts (label, value, key, internal). An update keeps
        the questions it was asked; an update from before status update forms shows its fixed fields. Empty answers
        and the client-shareable summary (the business view shows that one on its own) are left out, and so are
        internal answers unless ``show_internal``.
        """
        answers = list(self.answers.all())
        if answers:
            rows = [
                {"label": a.label, "value": a.get_value_display(), "key": a.key, "internal": a.internal}
                for a in answers
                if a.key != "client_shareable_summary"
            ]
        else:
            rows = [
                {"label": _("Done"), "value": self.work_completed, "key": "work_completed", "internal": False},
                {"label": _("Next"), "value": self.next_planned_work, "key": "next_planned_work", "internal": False},
                {"label": _("Blockers"), "value": self.blockers, "key": "blockers", "internal": False},
                {"label": _("Dependencies"), "value": self.dependencies, "key": "dependencies", "internal": False},
                {"label": _("Internal note"), "value": self.internal_note, "key": "internal_note", "internal": True},
            ]
        return [r for r in rows if str(r["value"]).strip() and (show_internal or not r["internal"])]


class AllStatusUpdates(StatusUpdate):
    """Permission switch only: see internal notes and the consolidated summary."""

    class Meta:
        proxy = True
        verbose_name = _("Status update (all)")
        verbose_name_plural = _("Status updates (all)")


# ---------------------------------------------------------------------------
# Status update forms: HR may give a department a status update form of its own. A department without one uses the
# default form (HR's saved default, or the built-in one: the questions every update had before). Project, date, hours
# and status are on every form, because the reports, the dashboard and the 24-hour check read them.
#
# Every update keeps a copy of the questions it was submitted with and their answers, so changing a form later never
# changes a past update. The answers to the built-in questions also go to the update's own columns.
#
# * view_statusformtemplate     see Settings > Vertex > Status Update Forms
# * add_statusformtemplate      give a department (or the default) a saved form for the first time
# * change_statusformtemplate   edit a saved form
# * delete_statusformtemplate   remove a department's form (it goes back to the default form)
# ---------------------------------------------------------------------------


class StatusQuestionType(models.TextChoices):
    SHORT_TEXT = "short_text", _("Short answer")
    LONG_TEXT = "long_text", _("Paragraph")
    NUMBER = "number", _("Number")
    YES_NO = "yes_no", _("Yes / No")
    CHOICE = "choice", _("Choice from a list")
    DATE = "date", _("Date")


class StatusFormTemplate(models.Model):
    """The status update form of one department; the one without a department is the default form."""

    department = models.ForeignKey(
        "base.Department", null=True, blank=True, on_delete=models.CASCADE, related_name="vertex_status_forms",
        help_text=_("Empty for the default form, used by every department without a form of its own."),
    )
    updated_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Status update form")
        verbose_name_plural = _("Status update forms")
        ordering = ["department__department", "id"]
        constraints = [
            # one form per department, and one default form (no department)
            models.UniqueConstraint(
                Coalesce("department", models.Value(0), output_field=models.IntegerField()),
                name="vertex_one_status_form_per_department",
            )
        ]

    def __str__(self):
        return str(self.department) if self.department_id else str(_("Default status update form"))


class StatusFormQuestion(models.Model):
    """One question of a status update form; ``key`` names the update's own column for a built-in question."""

    template = models.ForeignKey(StatusFormTemplate, on_delete=models.CASCADE, related_name="questions")
    key = models.CharField(max_length=40, blank=True, default="")
    label = models.CharField(max_length=200)
    question_type = models.CharField(
        max_length=15, choices=StatusQuestionType.choices, default=StatusQuestionType.LONG_TEXT
    )
    required = models.BooleanField(default=False)
    help_text = models.CharField(max_length=300, blank=True, default="")
    options = models.TextField(blank=True, default="", help_text=_("Choice from a list: one option per line."))
    internal = models.BooleanField(
        default=False, help_text=_("Only HR and the project's managers see the answer.")
    )
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = _("Status update form question")
        verbose_name_plural = _("Status update form questions")
        ordering = ["position", "id"]

    def __str__(self):
        return str(self.label)  # a built-in question's label may still be a lazy translation


class StatusUpdateAnswer(models.Model):
    """One question of an update as it was asked, and its answer (a copy, so later form edits do not change it)."""

    update = models.ForeignKey(StatusUpdate, on_delete=models.CASCADE, related_name="answers")
    key = models.CharField(max_length=40, blank=True, default="")
    label = models.CharField(max_length=200)
    question_type = models.CharField(max_length=15, choices=StatusQuestionType.choices)
    internal = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    value = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = _("Status update answer")
        verbose_name_plural = _("Status update answers")
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.update_id} {self.label}"

    def get_value_display(self):
        from vertex.status_forms import display_value

        return display_value(self.question_type, self.value)


# ---------------------------------------------------------------------------
# Resources (ArielVertex ResourcesController + ResourceRequestsController)
#
# * view_resourcerequest        see the Hiring Requests page (own requests)
# * view_allresourcerequests    see every request     (proxy "Resource request (all)")
# * add_resourcerequest         raise a request for a project the person can see
# * change_resourcerequest      move a request through its status flow (HR); also sees all
# * view_resourcevisibility     the Resource Visibility page (allocation of every person)
# ---------------------------------------------------------------------------


class ResourceRequestStatus(models.TextChoices):
    OPEN = "open", _("Open")
    UNDER_REVIEW = "under_review", _("Under review")
    NEED_MORE_INFORMATION = "need_more_information", _("Need more information")
    APPROVED = "approved", _("Approved")
    IN_HIRING_PROCESS = "in_hiring_process", _("In hiring process")
    CANDIDATE_SHARED = "candidate_shared", _("Candidate shared")
    FULFILLED = "fulfilled", _("Fulfilled")
    REJECTED = "rejected", _("Rejected")
    CLOSED = "closed", _("Closed")


class ResourceRequest(models.Model):
    """Hiring / resource request raised by a project manager or coordinator."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="resource_requests")
    requested_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="vertex_resource_requests"
    )
    role_title = models.CharField(max_length=200, verbose_name=_("Role title"))
    skills = models.CharField(max_length=500, blank=True, default="", help_text=_("Comma separated"))
    reason = models.TextField(blank=True, default="")
    priority = models.IntegerField(choices=Priority.choices, default=Priority.MEDIUM)
    count = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(100)], verbose_name=_("Count")
    )
    expected_start_date = models.DateField(null=True, blank=True, verbose_name=_("Expected start"))
    status = models.CharField(
        max_length=25, choices=ResourceRequestStatus.choices, default=ResourceRequestStatus.OPEN
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Resource request")
        verbose_name_plural = _("Resource requests")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.role_title} x{self.count} ({self.project.code})"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-resource-request", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_project_url(self):
        return self.project.get_absolute_url()

    def get_project_code(self):
        return conditional_escape(self.project.code)

    def get_requested_by_name(self):
        return _person(self.requested_by)

    def get_raised_on(self):
        return _when(self.created_at)

    def get_expected_start(self):
        return _day(self.expected_start_date)

    def get_status_html(self):
        from django.utils.html import format_html

        colour = {
            "open": "#3b82f6", "under_review": "#8b5cf6", "need_more_information": "#f59e0b",
            "approved": "#16a34a", "in_hiring_process": "#0ea5e9", "candidate_shared": "#14b8a6",
            "fulfilled": "#15803d", "rejected": "#dc2626", "closed": "#6b7280",
        }.get(self.status, "#6b7280")
        return format_html(
            '<span style="display:inline-flex;align-items:center;gap:6px">'
            '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
            colour,
            self.get_status_display(),
        )


class AllResourceRequests(ResourceRequest):
    """Permission switch only: ``view_allresourcerequests`` shows every request."""

    class Meta:
        proxy = True
        verbose_name = _("Resource request (all)")
        verbose_name_plural = _("Resource requests (all)")


class ResourceRequestComment(models.Model):
    resource_request = models.ForeignKey(
        ResourceRequest, on_delete=models.CASCADE, related_name="comments"
    )
    author = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Resource request comment")
        verbose_name_plural = _("Resource request comments")
        ordering = ["created_at"]


class ResourceVisibility(ProjectMember):
    """Permission switch only: ``view_resourcevisibility`` opens the Resource Visibility page."""

    class Meta:
        proxy = True
        verbose_name = _("Resource visibility")
        verbose_name_plural = _("Resource visibility")


# ---------------------------------------------------------------------------
# Performance: structured feedback, calculated performance reports, improvement plans
# (ArielVertex Feedback, PerformanceReport, Pip). Nothing is employee-visible until it
# has been approved / published.
#
# * view_feedback / add_feedback / change_feedback   author their own feedback
# * view_allfeedback                                  see every author's feedback   (proxy "Feedback (all)")
# * change_feedbackapproval                           request revision, approve, publish (proxy "Feedback approval")
# * view_performancereport / add_performancereport    open the page / generate a report
# * view_allperformancereports                        see every report, drafts included
# * change_performancepublication                     publish a report (proxy "Performance publication")
# * view_myperformance                                the employee "My Performance" page (proxy)
# * view_pip / add_pip / change_pip                   improvement plans
# ---------------------------------------------------------------------------


def _colour_html(colour, label):
    from django.utils.html import format_html

    return format_html(
        '<span style="display:inline-flex;align-items:center;gap:6px">'
        '<span style="width:9px;height:9px;border-radius:50%;background:{}"></span>{}</span>',
        colour,
        label,
    )


class FeedbackStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    SUBMITTED = "submitted", _("Submitted")
    REVISION_REQUESTED = "revision_requested", _("Revision requested")
    APPROVED = "approved", _("Approved")
    PUBLISHED = "published", _("Published")


class Feedback(models.Model):
    """Structured quarterly feedback about one employee, with an approval lifecycle."""

    subject = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_feedback_about"
    )
    # the feedback is a record about the subject: it outlives the person who wrote it
    author = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="vertex_feedback_written"
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="feedback"
    )
    period = models.CharField(max_length=20, help_text=_("For example 2026-Q4"))
    status = models.CharField(
        max_length=20, choices=FeedbackStatus.choices, default=FeedbackStatus.DRAFT
    )
    constructive_summary = models.TextField(
        verbose_name=_("Summary for the employee"),
        help_text=_("Constructive and safe to publish: this is what the employee sees."),
    )
    strengths = models.TextField(blank=True, default="")
    improvement_areas = models.TextField(blank=True, default="")
    action_plan = models.TextField(blank=True, default="")
    internal_notes = models.TextField(
        blank=True, default="", help_text=_("Confidential management notes. Never shown to the employee.")
    )
    approved_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    revision_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Feedback")
        verbose_name_plural = _("Feedback")
        ordering = ["-created_at"]

    def __str__(self):
        return f"Feedback on {self.subject} ({self.period})"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-feedback-detail", args=[self.pk])

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-feedback-edit", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_subject_name(self):
        return _person(self.subject)

    def get_author_name(self):
        return _person(self.author, _("Former employee"))

    def get_project_code(self):
        return conditional_escape(self.project.code) if self.project else "-"

    def get_status_html(self):
        colour = {
            "draft": "#6b7280", "submitted": "#3b82f6", "revision_requested": "#f59e0b",
            "approved": "#8b5cf6", "published": "#16a34a",
        }.get(self.status, "#6b7280")
        return _colour_html(colour, self.get_status_display())

    def get_average_score(self):
        scores = [c.score for c in self.category_scores.all() if not c.not_applicable]
        return round(sum(scores) / len(scores)) if scores else None

    def get_average_display(self):
        average = self.get_average_score()
        return f"{average / 20:.1f} / 5" if average is not None else "-"


class AllFeedback(Feedback):
    """Permission switch only: ``view_allfeedback`` shows every author's feedback."""

    class Meta:
        proxy = True
        verbose_name = _("Feedback (all)")
        verbose_name_plural = _("Feedback (all)")


class FeedbackApproval(Feedback):
    """Permission switch only: ``change_feedbackapproval`` may request revision, approve and publish."""

    class Meta:
        proxy = True
        verbose_name = _("Feedback approval")
        verbose_name_plural = _("Feedback approval")


class FeedbackCategoryScore(models.Model):
    feedback = models.ForeignKey(Feedback, on_delete=models.CASCADE, related_name="category_scores")
    category = models.CharField(max_length=30)
    score = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    not_applicable = models.BooleanField(default=False)
    comment = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = _("Feedback category score")
        verbose_name_plural = _("Feedback category scores")
        constraints = [
            models.UniqueConstraint(fields=["feedback", "category"], name="vertex_one_score_per_category")
        ]


# ---------------------------------------------------------------------------
# Quarterly feedback forms and self feedback
#
# HR keeps, for each role, a self form and a manager form (Settings > Vertex > Quarterly Feedback). What was asked
# is copied to every feedback, so editing a form later never changes a past one.
#
# Self feedback is kept apart from Feedback on purpose: reports, improvement plans, approvals and the reviewers'
# reminder all read Feedback, so what people write about themselves can never reach a score.
#
# * add_selffeedback      write, edit and submit your own self feedback (view_selffeedback only opens the page)
# * view_allselffeedback  read everyone's submitted self feedback              (proxy "Self feedback - all")
# * change_feedbacksetting  switch self feedback, and the manager's reading it, on or off (proxy)
# * view_ / add_ / change_ / delete_feedbackformtemplate   see, save, edit and reset the role forms
# * a reporting manager reads their own people's self feedback while that switch is on: no permission of its own
# * change_feedbackapproval (above) also sends self feedback back for revision
# ---------------------------------------------------------------------------


class FeedbackFormVariant(models.TextChoices):
    SELF = "self", _("Self feedback")
    MANAGER = "manager", _("Manager feedback")


class FeedbackQuestionType(models.TextChoices):
    RATING = "rating", _("Star rating (1-5)")
    TEXT = "text", _("Written answer")


class FeedbackFormTemplate(models.Model):
    """HR's quarterly feedback form for one role: the one the employee fills in, or the one about them."""

    role = models.CharField(max_length=150)
    variant = models.CharField(max_length=10, choices=FeedbackFormVariant.choices)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Quarterly feedback form")
        verbose_name_plural = _("Quarterly feedback forms")
        ordering = ["role", "variant"]
        constraints = [
            models.UniqueConstraint(fields=["role", "variant"], name="vertex_one_feedback_form_per_role")
        ]

    def __str__(self):
        return f"{self.role} - {self.get_variant_display()}"


class FeedbackQuestionBase(models.Model):
    """What a question is: shared by the forms and by the copies kept with each feedback."""

    name = models.CharField(max_length=200)
    question_type = models.CharField(
        max_length=10, choices=FeedbackQuestionType.choices, default=FeedbackQuestionType.RATING
    )
    # the performance competency (vertex.performance.CATEGORIES) a star rating counts towards
    competency = models.CharField(max_length=30, blank=True, default="")
    allow_na = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)

    _no_permission_model = True  # goes with its form or feedback: not a row of its own in the permission tables

    class Meta:
        abstract = True

    def __str__(self):
        return self.name


class FeedbackFormQuestion(FeedbackQuestionBase):
    template = models.ForeignKey(FeedbackFormTemplate, on_delete=models.CASCADE, related_name="questions")

    class Meta:
        verbose_name = _("Quarterly feedback question")
        verbose_name_plural = _("Quarterly feedback questions")
        ordering = ["position", "id"]


class FeedbackAnswerBase(FeedbackQuestionBase):
    """The answer to one question, next to a copy of the question."""

    rating = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    not_applicable = models.BooleanField(default=False)
    comment = models.TextField(blank=True, default="")  # the comment on a rating, or the written answer

    class Meta:
        abstract = True

    @property
    def is_rating(self):
        return self.question_type == FeedbackQuestionType.RATING

    @property
    def score(self):
        """The stars on the 0 to 100 scale the performance pages use, or None."""
        return None if self.not_applicable or self.rating is None else self.rating * 20


class FeedbackAnswer(FeedbackAnswerBase):
    """The answers of a feedback written on a role's own form; the built-in form needs only the category scores."""

    feedback = models.ForeignKey(Feedback, on_delete=models.CASCADE, related_name="answers")

    class Meta:
        verbose_name = _("Feedback answer")
        verbose_name_plural = _("Feedback answers")
        ordering = ["position", "id"]


class SelfFeedbackStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    SUBMITTED = "submitted", _("Submitted")
    REVISION_REQUESTED = "revision_requested", _("Revision requested")


class SelfFeedback(models.Model):
    """What an employee writes about their own quarter. Shown beside the manager's feedback; never scored."""

    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_self_feedback"
    )
    period = models.CharField(max_length=10, help_text=_("For example 2026-Q4"))
    status = models.CharField(
        max_length=20, choices=SelfFeedbackStatus.choices, default=SelfFeedbackStatus.DRAFT
    )
    summary = models.TextField(blank=True, default="", verbose_name=_("My quarter in a few words"))
    submitted_at = models.DateTimeField(null=True, blank=True)
    revision_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Self feedback")
        verbose_name_plural = _("Self feedback")
        ordering = ["-period", "employee__employee_first_name"]
        constraints = [
            models.UniqueConstraint(fields=["employee", "period"], name="vertex_one_self_feedback_per_period")
        ]

    def __str__(self):
        return f"Self feedback of {self.employee} ({self.period})"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-self-feedback-detail", args=[self.pk])

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-self-feedback-edit", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_employee_name(self):
        return _person(self.employee)

    def get_status_html(self):
        colour = {"draft": "#6b7280", "submitted": "#3b82f6", "revision_requested": "#f59e0b"}.get(
            self.status, "#6b7280"
        )
        return _colour_html(colour, self.get_status_display())

    def get_submitted_display(self):
        from django.utils import timezone

        return f"{timezone.localtime(self.submitted_at):%d %b %Y}" if self.submitted_at else "-"

    def get_average_score(self):
        scores = [a.score for a in self.answers.all() if a.is_rating and a.score is not None]
        return sum(scores) / len(scores) if scores else None  # rounded only where it is shown

    def get_average_display(self):
        average = self.get_average_score()
        return f"{average / 20:.1f} / 5" if average is not None else "-"


class SelfFeedbackAnswer(FeedbackAnswerBase):
    self_feedback = models.ForeignKey(SelfFeedback, on_delete=models.CASCADE, related_name="answers")

    class Meta:
        verbose_name = _("Self feedback answer")
        verbose_name_plural = _("Self feedback answers")
        ordering = ["position", "id"]


class AllSelfFeedback(SelfFeedback):
    """Permission switch only: ``view_allselffeedback`` reads everyone's submitted self feedback."""

    class Meta:
        proxy = True
        verbose_name = _("Self feedback (all)")
        verbose_name_plural = _("Self feedback (all)")


class FeedbackSetting(Feedback):
    """Permission switch only: ``change_feedbacksetting`` changes the switches of Settings > Vertex > Quarterly Feedback."""

    class Meta:
        proxy = True
        verbose_name = _("Quarterly feedback settings")
        verbose_name_plural = _("Quarterly feedback settings")


class PerformancePeriodType(models.TextChoices):
    MONTHLY = "monthly", _("Monthly")
    QUARTERLY = "quarterly", _("Quarterly")


class PerformanceRating(models.TextChoices):
    OUTSTANDING = "outstanding", _("Outstanding")
    EXCEEDS = "exceeds_expectations", _("Exceeds Expectations")
    MEETS = "meets_expectations", _("Meets Expectations")
    NEEDS_IMPROVEMENT = "needs_improvement", _("Needs Improvement")
    ATTENTION = "attention_required", _("Performance Attention Required")


class PerformanceReport(models.Model):
    """Calculated monthly / quarterly summary. Stays a draft until it is published."""

    subject = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_performance_reports"
    )
    period_type = models.CharField(
        max_length=10, choices=PerformancePeriodType.choices, default=PerformancePeriodType.MONTHLY
    )
    period = models.CharField(max_length=10, help_text=_("2026-07 or 2026-Q3"))
    overall_score = models.DecimalField(max_digits=4, decimal_places=1, default=0)
    rating = models.CharField(
        max_length=25, choices=PerformanceRating.choices, default=PerformanceRating.MEETS
    )
    strengths = models.TextField(blank=True, default="")
    improvement_areas = models.TextField(blank=True, default="")
    recommended_actions = models.TextField(blank=True, default="")
    data_sources = models.TextField(blank=True, default="")
    is_published = models.BooleanField(default=False)
    approved_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Performance report")
        verbose_name_plural = _("Performance reports")
        ordering = ["-period", "subject__employee_first_name"]
        constraints = [
            models.UniqueConstraint(fields=["subject", "period"], name="vertex_one_report_per_period")
        ]

    def __str__(self):
        return f"{self.subject} {self.period}"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-performance-report", args=[self.pk])

    def redirect(self):
        return f"onclick=\"window.location.href='{self.get_absolute_url()}'\""

    def get_subject_name(self):
        return _person(self.subject)

    def get_score_display(self):
        return f"{self.overall_score}%"

    def get_rating_html(self):
        colour = {
            "outstanding": "#15803d", "exceeds_expectations": "#16a34a", "meets_expectations": "#3b82f6",
            "needs_improvement": "#f59e0b", "attention_required": "#dc2626",
        }.get(self.rating, "#6b7280")
        return _colour_html(colour, self.get_rating_display())

    def get_published_html(self):
        if self.is_published:
            return _colour_html("#16a34a", _("Published"))
        return _colour_html("#6b7280", _("Draft"))


class AllPerformanceReports(PerformanceReport):
    """Permission switch only: ``view_allperformancereports`` shows every report, drafts included."""

    class Meta:
        proxy = True
        verbose_name = _("Performance report (all)")
        verbose_name_plural = _("Performance reports (all)")


class PerformancePublication(PerformanceReport):
    """Permission switch only: ``change_performancepublication`` may publish a report."""

    class Meta:
        proxy = True
        verbose_name = _("Performance publication")
        verbose_name_plural = _("Performance publication")


class MyPerformance(PerformanceReport):
    """Permission switch only: ``view_myperformance`` opens the employee's own performance page."""

    class Meta:
        proxy = True
        verbose_name = _("My performance")
        verbose_name_plural = _("My performance")


class PerformanceCategoryScore(models.Model):
    report = models.ForeignKey(PerformanceReport, on_delete=models.CASCADE, related_name="category_scores")
    category = models.CharField(max_length=30)
    score = models.PositiveSmallIntegerField(default=0)
    weight = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    not_applicable = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("Performance category score")
        verbose_name_plural = _("Performance category scores")


class PipStatus(models.TextChoices):
    OPEN = "open", _("Open")
    IN_PROGRESS = "in_progress", _("In progress")
    COMPLETED = "completed", _("Completed")
    CLOSED = "closed", _("Closed")


class PipOutcome(models.TextChoices):
    PENDING = "pending", _("Pending")
    IMPROVED = "improved", _("Improved")
    NOT_IMPROVED = "not_improved", _("Not improved")


class Pip(models.Model):
    """Performance Improvement Plan: created by HR, or automatically when a published score is low."""

    subject = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_pips"
    )
    reason = models.TextField()
    expected_improvement = models.TextField(blank=True, default="")
    support_provided = models.TextField(blank=True, default="")
    status = models.CharField(max_length=15, choices=PipStatus.choices, default=PipStatus.OPEN)
    outcome = models.CharField(max_length=15, choices=PipOutcome.choices, default=PipOutcome.PENDING)
    review_notes = models.TextField(blank=True, default="")
    start_date = models.DateField()
    is_auto = models.BooleanField(default=False)
    trigger_score = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    trigger_period = models.CharField(max_length=10, blank=True, default="")
    created_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Improvement plan")
        verbose_name_plural = _("Improvement plans")
        ordering = ["-created_at"]

    def __str__(self):
        return f"PIP for {self.subject}"

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-pip-edit", args=[self.pk])

    def get_subject_name(self):
        return _person(self.subject)

    def get_source_display(self):
        return _("Automatic") if self.is_auto else _("Manual")

    def get_status_html(self):
        colour = {
            "open": "#3b82f6", "in_progress": "#f59e0b", "completed": "#16a34a", "closed": "#6b7280",
        }.get(self.status, "#6b7280")
        return _colour_html(colour, self.get_status_display())

    def get_outcome_html(self):
        colour = {"pending": "#6b7280", "improved": "#16a34a", "not_improved": "#dc2626"}.get(
            self.outcome, "#6b7280"
        )
        return _colour_html(colour, self.get_outcome_display())


class VertexSetting(models.Model):
    """Small key / value store for Vertex rules (for example the PIP threshold)."""

    key = models.CharField(max_length=100, unique=True)
    value = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        verbose_name = _("Vertex setting")
        verbose_name_plural = _("Vertex settings")

    def __str__(self):
        return f"{self.key} = {self.value}"


# ---------------------------------------------------------------------------
# Appraisals: cycles, appraisals (self -> manager -> release) and goals
#
# * view_appraisalcycle / add_appraisalcycle / change_appraisalcycle   HR runs the cycles
# * view_appraisal      your own appraisals, plus your reports' when you may evaluate
# * change_appraisal    evaluate the appraisals of the people who report to you
# * view_allappraisals  every appraisal                  (proxy "Appraisals - all")
# * change_appraisalrelease  release the final rating    (proxy "Appraisal release")
# * view_goal / add_goal / change_goal / delete_goal     goals and KRAs
# * view_allgoals       every goal                       (proxy "Goals - all")
# * add_selfgoal        set a goal for yourself on My Goals              (proxy "Own goals")
# * change_selfgoal / delete_selfgoal   edit / delete the goals you set for yourself
# ---------------------------------------------------------------------------


class CycleStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    ACTIVE = "active", _("Active")
    CLOSED = "closed", _("Closed")


class AppraisalCycle(models.Model):
    """An appraisal round, for example "H1 2027 appraisal"; HR activates it to open every appraisal."""

    name = models.CharField(max_length=150, unique=True)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=CycleStatus.choices, default=CycleStatus.DRAFT)
    created_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Appraisal cycle")
        verbose_name_plural = _("Appraisal cycles")
        ordering = ["-start_date", "-id"]

    def __str__(self):
        return self.name

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-cycle-edit", args=[self.pk])

    def get_appraisals_url(self):
        from django.urls import reverse

        return f"{reverse('vertex-appraisals')}?cycle={self.pk}"

    def get_activate_url(self):
        from django.urls import reverse

        return reverse("vertex-cycle-activate", args=[self.pk])

    def get_close_url(self):
        from django.urls import reverse

        return reverse("vertex-cycle-close", args=[self.pk])

    def get_period_display(self):
        return f"{self.start_date:%d %b %Y} - {self.end_date:%d %b %Y}"

    def get_progress_display(self):
        total = self.appraisals.count()
        if not total:
            return "-"
        return f"{self.appraisals.filter(stage=AppraisalStage.RELEASED).count()} / {total} released"

    def get_status_html(self):
        colour = {"draft": "#6b7280", "active": "#16a34a", "closed": "#475569"}.get(self.status, "#6b7280")
        return _colour_html(colour, self.get_status_display())


class AppraisalStage(models.TextChoices):
    SELF_PENDING = "self_pending", _("Self assessment pending")
    SELF_SUBMITTED = "self_submitted", _("Awaiting manager")
    MANAGER_COMPLETED = "manager_completed", _("Awaiting release")
    RELEASED = "released", _("Released")


RATING_VALIDATORS = [MinValueValidator(1), MaxValueValidator(5)]


class Appraisal(models.Model):
    """One person's appraisal in one cycle: self assessment, manager evaluation, then HR releases it."""

    cycle = models.ForeignKey(AppraisalCycle, on_delete=models.CASCADE, related_name="appraisals")
    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_appraisals"
    )
    manager = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="vertex_appraisals_to_evaluate",
    )
    stage = models.CharField(max_length=20, choices=AppraisalStage.choices, default=AppraisalStage.SELF_PENDING)

    self_rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True, validators=RATING_VALIDATORS)
    self_comments = models.TextField(blank=True, default="")
    self_submitted_at = models.DateTimeField(null=True, blank=True)

    manager_rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True, validators=RATING_VALIDATORS)
    manager_comments = models.TextField(blank=True, default="")
    manager_reviewed_at = models.DateTimeField(null=True, blank=True)

    final_rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True, validators=RATING_VALIDATORS)
    final_comments = models.TextField(blank=True, default="")
    released_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Appraisal")
        verbose_name_plural = _("Appraisals")
        ordering = ["-cycle__start_date", "employee__employee_first_name"]
        constraints = [
            models.UniqueConstraint(fields=["cycle", "employee"], name="vertex_one_appraisal_per_cycle")
        ]

    def __str__(self):
        return f"{self.employee} - {self.cycle}"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-appraisal", args=[self.pk])

    def get_self_url(self):
        from django.urls import reverse

        return reverse("vertex-appraisal-self", args=[self.pk])

    def get_manager_url(self):
        from django.urls import reverse

        return reverse("vertex-appraisal-manager", args=[self.pk])

    def get_release_url(self):
        from django.urls import reverse

        return reverse("vertex-appraisal-release", args=[self.pk])

    def get_employee_name(self):
        return _person(self.employee)

    def get_manager_name(self):
        return _person(self.manager)

    def get_cycle_name(self):
        return conditional_escape(self.cycle.name)

    def get_self_rating_display(self):
        return f"{self.self_rating} / 5" if self.self_rating is not None else "-"

    def get_final_rating_display(self):
        return f"{self.final_rating} / 5" if self.final_rating is not None else "-"

    def get_stage_html(self):
        colour = {
            "self_pending": "#6b7280", "self_submitted": "#3b82f6",
            "manager_completed": "#f59e0b", "released": "#16a34a",
        }.get(self.stage, "#6b7280")
        return _colour_html(colour, self.get_stage_display())


class AllAppraisals(Appraisal):
    """Permission switch only: ``view_allappraisals`` shows everyone's appraisals."""

    class Meta:
        proxy = True
        verbose_name = _("Appraisals (all)")
        verbose_name_plural = _("Appraisals (all)")


class AppraisalRelease(Appraisal):
    """Permission switch only: ``change_appraisalrelease`` may release the final rating."""

    class Meta:
        proxy = True
        verbose_name = _("Appraisal release")
        verbose_name_plural = _("Appraisal release")


# ---------------------------------------------------------------------------
# Appraisal forms: HR keeps a self and a manager form for each role; every submitted appraisal keeps a snapshot of
# the areas that were rated, so editing a form later never changes a past appraisal.
#
# * view_appraisalformtemplate / add_ / change_ / delete_   HR's "Appraisal Forms" page
# ---------------------------------------------------------------------------


class AppraisalFormVariant(models.TextChoices):
    SELF = "self", _("Self")
    MANAGER = "manager", _("Manager")


class AppraisalAreaType(models.TextChoices):
    RATING = "rating", _("Rating (1-5 stars)")
    TEXT = "text", _("Written answer")


class AppraisalFormTemplate(models.Model):
    """HR's form for one role and one stage (self or manager)."""

    role = models.CharField(max_length=150)
    variant = models.CharField(max_length=10, choices=AppraisalFormVariant.choices)
    weighted = models.BooleanField(default=False, help_text=_("Areas count by their weight instead of equally."))
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Appraisal form")
        verbose_name_plural = _("Appraisal forms")
        ordering = ["role", "variant"]
        constraints = [models.UniqueConstraint(fields=["role", "variant"], name="vertex_one_form_per_role_stage")]

    def __str__(self):
        return f"{self.role} - {self.get_variant_display()}"


class AppraisalFormArea(models.Model):
    """One rated area (or written question) of a form."""

    template = models.ForeignKey(AppraisalFormTemplate, on_delete=models.CASCADE, related_name="areas")
    name = models.CharField(max_length=200)
    area_type = models.CharField(max_length=10, choices=AppraisalAreaType.choices, default=AppraisalAreaType.RATING)
    weight = models.PositiveSmallIntegerField(default=0)
    allow_na = models.BooleanField(default=False, help_text=_("The rater may mark this area Not Applicable."))
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = _("Appraisal form area")
        verbose_name_plural = _("Appraisal form areas")
        ordering = ["position", "id"]

    def __str__(self):
        return self.name


class AppraisalAreaScore(models.Model):
    """What was answered for one area of one appraisal (a copy of the area, so later form edits do not change it)."""

    appraisal = models.ForeignKey(Appraisal, on_delete=models.CASCADE, related_name="area_scores")
    variant = models.CharField(max_length=10, choices=AppraisalFormVariant.choices)
    name = models.CharField(max_length=200)
    area_type = models.CharField(max_length=10, choices=AppraisalAreaType.choices)
    weight = models.PositiveSmallIntegerField(default=0)
    allow_na = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    rating = models.PositiveSmallIntegerField(null=True, blank=True, validators=RATING_VALIDATORS)
    not_applicable = models.BooleanField(default=False)
    text = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = _("Appraisal area score")
        verbose_name_plural = _("Appraisal area scores")
        ordering = ["variant", "position", "id"]

    def __str__(self):
        return f"{self.appraisal_id} {self.variant} {self.name}"


class GoalStatus(models.TextChoices):
    NOT_STARTED = "not_started", _("Not started")
    IN_PROGRESS = "in_progress", _("In progress")
    COMPLETED = "completed", _("Completed")
    CANCELLED = "cancelled", _("Cancelled")


class Goal(models.Model):
    """A goal / KRA for one employee with a weight (share of the whole) and a progress percentage."""

    CATEGORY_SEPARATOR = "; "

    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_goals"
    )
    assigned_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    cycle = models.ForeignKey(
        AppraisalCycle, null=True, blank=True, on_delete=models.SET_NULL, related_name="goals"
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    # one or more KRA categories, separated by CATEGORY_SEPARATOR; read them through ``categories``
    category = models.CharField(max_length=500, blank=True, default="", help_text=_("KRA categories"))
    weightage = models.PositiveSmallIntegerField(
        default=10, validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text=_("Share of the whole, in percent. Active goals of one person in one cycle add up to at most 100."),
    )
    progress = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    target_date = models.DateField()
    status = models.CharField(max_length=15, choices=GoalStatus.choices, default=GoalStatus.NOT_STARTED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Goal")
        verbose_name_plural = _("Goals")
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-goal-edit", args=[self.pk])

    def get_progress_url(self):
        from django.urls import reverse

        return reverse("vertex-goal-progress", args=[self.pk])

    def get_delete_url(self):
        from django.urls import reverse

        return reverse("vertex-goal-delete", args=[self.pk])

    @property
    def categories(self):
        return [name.strip() for name in self.category.split(self.CATEGORY_SEPARATOR.strip()) if name.strip()]

    def get_categories_display(self):
        return conditional_escape(", ".join(self.categories)) or "-"

    def get_employee_name(self):
        return _person(self.employee)

    def get_cycle_name(self):
        return conditional_escape(self.cycle.name) if self.cycle_id else "-"

    def get_weight_display(self):
        return f"{self.weightage}%"

    def get_progress_display(self):
        return f"{self.progress}%"

    def get_status_html(self):
        colour = {
            "not_started": "#6b7280", "in_progress": "#f59e0b", "completed": "#16a34a", "cancelled": "#dc2626",
        }.get(self.status, "#6b7280")
        return _colour_html(colour, self.get_status_display())


class AllGoals(Goal):
    """Permission switch only: ``view_allgoals`` shows everyone's goals."""

    class Meta:
        proxy = True
        verbose_name = _("Goals (all)")
        verbose_name_plural = _("Goals (all)")


class SelfGoal(Goal):
    """Permission switch only: ``add_selfgoal`` sets goals for yourself, ``change_`` / ``delete_`` correct those."""

    class Meta:
        proxy = True
        verbose_name = _("Own goal")
        verbose_name_plural = _("Own goals")


# ---------------------------------------------------------------------------
# Promotions and learning (ArielVertex Promotions / Learning controllers)
#
# * view_promotion / add_promotion   your own outcome and your reports' requests / recommend a promotion
# * view_allpromotions               every promotion                    (proxy "Promotions - all")
# * change_promotionvalidation       HR: validate, complete, reject     (proxy "Promotion validation")
# * change_promotionapproval         leadership: approve, reject        (proxy "Promotion approval")
# * view/add/change/delete_trainingrecommendation   training for your reports (or your own, read)
# * view_alltraining                 everyone's training                (proxy "Training - all")
# ---------------------------------------------------------------------------


class PromotionStage(models.TextChoices):
    RECOMMENDED = "recommended", _("Recommended")
    HR_VALIDATED = "hr_validated", _("HR validated")
    APPROVED = "approved", _("Leadership approved")
    COMPLETED = "completed", _("Completed")
    REJECTED = "rejected", _("Rejected")


OPEN_PROMOTION_STAGES = (
    PromotionStage.RECOMMENDED, PromotionStage.HR_VALIDATED, PromotionStage.APPROVED,
)


class RecommendationType(models.TextChoices):
    PROMOTION = "promotion", _("Promotion")
    HIKE = "hike", _("Hike")
    BOTH = "both", _("Promotion and hike")


class Promotion(models.Model):
    """A promotion moving Manager -> HR -> Leadership -> HR completes it (or anyone with the right rejects it)."""

    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_promotions"
    )
    recommended_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    recommendation_type = models.CharField(
        max_length=10, choices=RecommendationType.choices, default=RecommendationType.PROMOTION, verbose_name=_("Type")
    )
    current_designation = models.CharField(max_length=100, blank=True, default="")
    # empty for a hike on its own (the designation stays as it is)
    proposed_position = models.ForeignKey(
        "base.JobPosition", on_delete=models.PROTECT, related_name="+", verbose_name=_("Proposed designation"),
        null=True, blank=True,
    )
    hike_percent = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, verbose_name=_("Salary hike (%)")
    )
    # amounts of recommendations made before the hike was asked for as a percentage
    current_salary = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    proposed_salary = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    justification = models.TextField()
    stage = models.CharField(max_length=15, choices=PromotionStage.choices, default=PromotionStage.RECOMMENDED)
    decision_note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("Promotion")
        verbose_name_plural = _("Promotions")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["employee"],
                condition=models.Q(stage__in=["recommended", "hr_validated", "approved"]),
                name="vertex_one_open_promotion_per_employee",
            )
        ]

    def __str__(self):
        return f"{self.employee} -> {self.proposed_position or self.get_recommendation_type_display()}"

    @property
    def changes_designation(self):
        return self.recommendation_type in (RecommendationType.PROMOTION, RecommendationType.BOTH) and self.proposed_position_id

    @property
    def is_open(self):
        return self.stage in OPEN_PROMOTION_STAGES

    @property
    def hike(self):
        """The hike in percent; for an older recommendation worked out from its two salaries, None if unknown."""
        from vertex.analytics import increment_percent

        if self.hike_percent is not None:
            return self.hike_percent
        return increment_percent(self.current_salary, self.proposed_salary)

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-promotion", args=[self.pk])

    def get_employee_name(self):
        return _person(self.employee)

    def get_recommender_name(self):
        return _person(self.recommended_by)

    def get_designation_display(self):
        if self.proposed_position_id is None:
            return conditional_escape(f"{self.current_designation or '-'} ({_('salary revision')})")
        return conditional_escape(f"{self.current_designation or '-'} -> {self.proposed_position.job_position}")

    def get_type_html(self):
        colour = {"promotion": "#3b82f6", "hike": "#16a34a", "both": "#8b5cf6"}.get(self.recommendation_type, "#6b7280")
        return _colour_html(colour, self.get_recommendation_type_display())

    def get_stage_html(self):
        colour = {
            "recommended": "#3b82f6", "hr_validated": "#8b5cf6", "approved": "#f59e0b",
            "completed": "#16a34a", "rejected": "#dc2626",
        }.get(self.stage, "#6b7280")
        return _colour_html(colour, self.get_stage_display())

    def get_validate_url(self):
        from django.urls import reverse

        return reverse("vertex-promotion-validate", args=[self.pk])

    def get_approve_url(self):
        from django.urls import reverse

        return reverse("vertex-promotion-approve", args=[self.pk])

    def get_complete_url(self):
        from django.urls import reverse

        return reverse("vertex-promotion-complete", args=[self.pk])

    def get_reject_url(self):
        from django.urls import reverse

        return reverse("vertex-promotion-reject", args=[self.pk])


class PromotionStep(models.Model):
    """One row for every stage change: who moved it, when, and what they wrote."""

    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name="steps")
    from_stage = models.CharField(max_length=15, blank=True, default="")
    to_stage = models.CharField(max_length=15, choices=PromotionStage.choices)
    actor = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    note = models.TextField(blank=True, default="")
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]


class AllPromotions(Promotion):
    """Permission switch only: ``view_allpromotions`` shows every promotion."""

    class Meta:
        proxy = True
        verbose_name = _("Promotions (all)")
        verbose_name_plural = _("Promotions (all)")


class PromotionValidation(Promotion):
    """Permission switch only: ``change_promotionvalidation`` may validate, complete and reject (HR)."""

    class Meta:
        proxy = True
        verbose_name = _("Promotion validation")
        verbose_name_plural = _("Promotion validation")


class PromotionApproval(Promotion):
    """Permission switch only: ``change_promotionapproval`` may approve and reject (leadership)."""

    class Meta:
        proxy = True
        verbose_name = _("Promotion approval")
        verbose_name_plural = _("Promotion approval")


class TrainingStatus(models.TextChoices):
    RECOMMENDED = "recommended", _("Recommended")
    IN_PROGRESS = "in_progress", _("In progress")
    COMPLETED = "completed", _("Completed")


class TrainingSource(models.TextChoices):
    MANUAL = "manual", _("Manual")
    SUGGESTED = "suggested", _("Suggested")


class TrainingRecommendation(models.Model):
    """Training for one employee, assigned by hand or suggested from goal progress and performance scores."""

    employee = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="vertex_training"
    )
    skill_gap = models.CharField(max_length=200)
    recommended_training = models.CharField(max_length=200)
    duration_months = models.PositiveSmallIntegerField(
        default=3, validators=[MinValueValidator(1), MaxValueValidator(24)]
    )
    status = models.CharField(max_length=15, choices=TrainingStatus.choices, default=TrainingStatus.RECOMMENDED)
    source = models.CharField(max_length=10, choices=TrainingSource.choices, default=TrainingSource.MANUAL)
    created_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Training recommendation")
        verbose_name_plural = _("Training recommendations")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee}: {self.recommended_training}"

    def get_status_url(self):
        from django.urls import reverse

        return reverse("vertex-training-status", args=[self.pk])

    def get_update_url(self):
        from django.urls import reverse

        return reverse("vertex-training-edit", args=[self.pk])

    def get_delete_url(self):
        from django.urls import reverse

        return reverse("vertex-training-delete", args=[self.pk])

    def get_employee_name(self):
        return _person(self.employee)

    def get_duration_display(self):
        return _("%(n)s month(s)") % {"n": self.duration_months}

    def get_status_html(self):
        colour = {"recommended": "#3b82f6", "in_progress": "#f59e0b", "completed": "#16a34a"}.get(
            self.status, "#6b7280"
        )
        return _colour_html(colour, self.get_status_display())


class AllTraining(TrainingRecommendation):
    """Permission switch only: ``view_alltraining`` shows everyone's training."""

    class Meta:
        proxy = True
        verbose_name = _("Training (all)")
        verbose_name_plural = _("Training (all)")


# ---------------------------------------------------------------------------
# Expenses (ArielVertex Expenses controller): front desk raises a payment request, an approver
# decides when approval is needed, the person who raised it marks it paid.
#
# * view_expense / add_expense        your own expenses / raise one
# * change_expense                    upload an invoice and mark your own expense paid
# * view_allexpenses                  every expense                      (proxy "Expenses - all")
# * change_expenseapproval            approve or reject                  (proxy "Expense approval")
# * view_expensesetting / change_expensesetting   the expense settings screen
# ---------------------------------------------------------------------------


class ExpenseCategory(models.TextChoices):
    OFFICE_SUPPLIES = "office_supplies", _("Office supplies")
    UTILITIES = "utilities", _("Utilities")
    TRAVEL = "travel", _("Travel")
    REFRESHMENTS = "refreshments", _("Refreshments")
    MAINTENANCE = "maintenance", _("Maintenance")
    SOFTWARE = "software", _("Software")
    COURIER = "courier", _("Courier")
    OTHER = "other", _("Other")


class ExpenseStatus(models.TextChoices):
    PAYMENT_REQUESTED = "payment_requested", _("Payment requested")
    APPROVED = "approved", _("Approved")
    REJECTED = "rejected", _("Rejected")
    PAID = "paid", _("Paid")


class PaymentMethod(models.TextChoices):
    CASH = "cash", _("Cash")
    UPI = "upi", _("UPI")
    CARD = "card", _("Card")
    BANK_TRANSFER = "bank_transfer", _("Bank transfer")
    CHEQUE = "cheque", _("Cheque")
    OTHER = "other", _("Other")


def invoice_path(instance, filename):
    import uuid

    extension = os.path.splitext(filename)[1].lower()
    return f"vertex/expense/invoice/{uuid.uuid4().hex}{extension}"


class Expense(models.Model):
    """One payment request. Amounts are in rupees."""

    title = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    category = models.CharField(max_length=20, choices=ExpenseCategory.choices, default=ExpenseCategory.OTHER)
    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("99999999.99"))],
    )
    vendor = models.CharField(max_length=120, blank=True, default="")
    expense_date = models.DateField()
    payment_method = models.CharField(max_length=15, choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    invoice_number = models.CharField(max_length=60, blank=True, default="")
    invoice = models.FileField(upload_to=invoice_path, blank=True, null=True)
    invoice_name = models.CharField(max_length=255, blank=True, default="")
    invoice_size = models.BigIntegerField(default=0)
    status = models.CharField(max_length=20, choices=ExpenseStatus.choices, default=ExpenseStatus.PAYMENT_REQUESTED)
    approval_required = models.BooleanField(default=True)
    # a payment record must outlive the person who raised it
    raised_by = models.ForeignKey(
        "employee.Employee", null=True, on_delete=models.SET_NULL, related_name="vertex_expenses_raised"
    )
    approver = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, default="")
    paid_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Expense")
        verbose_name_plural = _("Expenses")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} ({self.amount})"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-expense", args=[self.pk])

    def get_raiser_name(self):
        return _person(self.raised_by, _("Former employee"))

    def get_amount_display(self):
        return f"₹{self.amount:,.2f}"

    def get_approval_display(self):
        return _("Needed") if self.approval_required else _("Not needed")

    def get_status_html(self):
        colour = {
            "payment_requested": "#3b82f6", "approved": "#8b5cf6", "rejected": "#dc2626", "paid": "#16a34a",
        }.get(self.status, "#6b7280")
        return _colour_html(colour, self.get_status_display())

    def get_invoice_url(self):
        from django.urls import reverse

        return reverse("vertex-expense-invoice", args=[self.pk])

    def get_download_url(self):
        from django.urls import reverse

        return reverse("vertex-expense-download", args=[self.pk])

    def get_approve_url(self):
        from django.urls import reverse

        return reverse("vertex-expense-approve", args=[self.pk])

    def get_reject_url(self):
        from django.urls import reverse

        return reverse("vertex-expense-reject", args=[self.pk])

    def get_pay_url(self):
        from django.urls import reverse

        return reverse("vertex-expense-pay", args=[self.pk])


class AllExpenses(Expense):
    """Permission switch only: ``view_allexpenses`` shows every expense."""

    class Meta:
        proxy = True
        verbose_name = _("Expenses (all)")
        verbose_name_plural = _("Expenses (all)")


class ExpenseApproval(Expense):
    """Permission switch only: ``change_expenseapproval`` may approve and reject expenses."""

    class Meta:
        proxy = True
        verbose_name = _("Expense approval")
        verbose_name_plural = _("Expense approval")


class ExpenseSetting(models.Model):
    """The one row of expense settings: approval rule and who gets the daily and weekly summaries."""

    approval_required_by_default = models.BooleanField(
        default=True,
        help_text=_("When on, every expense needs approval before it can be marked paid."),
    )
    daily_recipients = models.TextField(blank=True, default="", help_text=_("Comma separated emails"))
    weekly_recipients = models.TextField(blank=True, default="", help_text=_("Comma separated emails"))
    teams_webhook_url = models.URLField(max_length=500, blank=True, default="")

    class Meta:
        verbose_name = _("Expense setting")
        verbose_name_plural = _("Expense settings")

    def __str__(self):
        return "Expense settings"

    @classmethod
    def current(cls):
        setting, _created = cls.objects.get_or_create(pk=1)
        return setting


# ---------------------------------------------------------------------------
# Scheduled notices: HR writes a message, picks a time and who gets it (the reporting managers or all
# employees); at that time it goes out in the bell and by e-mail, once.
#
# * view_schedulednotice / add_ / change_ / delete_   the "Scheduled Notices" page under Settings > Vertex
# ---------------------------------------------------------------------------


class NoticeStatus(models.TextChoices):
    SCHEDULED = "scheduled", _("Scheduled")
    SENT = "sent", _("Sent")
    CANCELLED = "cancelled", _("Cancelled")


class NoticeAudience(models.TextChoices):
    REPORTING_MANAGERS = "reporting_managers", _("Reporting managers")
    ALL_EMPLOYEES = "all_employees", _("All employees")


class ScheduledNotice(models.Model):
    """A custom message sent once, at ``send_at``, to the reporting managers or to all employees (bell and e-mail)."""

    title = models.CharField(max_length=150)
    message = models.TextField(help_text=_("Plain text. A blank line starts a new paragraph."))
    send_at = models.DateTimeField()
    audience = models.CharField(max_length=20, choices=NoticeAudience.choices, default=NoticeAudience.REPORTING_MANAGERS)
    status = models.CharField(max_length=10, choices=NoticeStatus.choices, default=NoticeStatus.SCHEDULED)
    created_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-send_at", "-id"]
        verbose_name = _("Scheduled notice")
        verbose_name_plural = _("Scheduled notices")

    def __str__(self):
        return self.title


# ---------------------------------------------------------------------------
# Bills & Invoices: the bills (or invoices) the company receives and has to pay. A bill is entered by
# hand, or by uploading its PDF / photo, which the configured AI reads to fill the form in for review.
# Unpaid bills with a due date are reminded in the bell and by e-mail to whoever entered them, while the
# alerts are switched on in Settings > Vertex > Bill Alerts; "Mark as paid" keeps the payment date, mode
# and reference. There is no approval step.
#
# * view_bill / add_bill / change_bill / delete_bill   the Bills & Invoices page, raising and editing bills
# * view_allbills    every bill, not only the ones you entered
# ---------------------------------------------------------------------------


class BillStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    UNPAID = "unpaid", _("Unpaid")
    PAID = "paid", _("Paid")
    CANCELLED = "cancelled", _("Cancelled")


class BillReading(models.TextChoices):
    """Where the automatic reading of the uploaded document stands."""

    NONE = "", _("Not read")
    READING = "reading", _("Reading")
    DONE = "done", _("Read")
    FAILED = "failed", _("Could not be read")


def bill_document_path(instance, filename):
    import uuid

    extension = os.path.splitext(filename)[1].lower()
    return f"vertex/bill/document/{uuid.uuid4().hex}{extension}"


class Bill(models.Model):
    """One bill / invoice to pay. Amounts are in rupees; "overdue" is worked out from the due date, never stored."""

    vendor_name = models.CharField(max_length=150, blank=True, default="", verbose_name=_("Vendor"))
    vendor_gstin = models.CharField(max_length=15, blank=True, default="", verbose_name=_("Vendor GSTIN"))
    bill_number = models.CharField(max_length=60, blank=True, default="", verbose_name=_("Bill / invoice number"))
    bill_date = models.DateField(null=True, blank=True, verbose_name=_("Bill date"))
    due_date = models.DateField(null=True, blank=True, verbose_name=_("Due date"))
    category = models.CharField(max_length=20, choices=ExpenseCategory.choices, default=ExpenseCategory.OTHER)
    description = models.TextField(blank=True, default="")
    subtotal = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("9999999999.99"))],
        verbose_name=_("Amount before tax"),
    )
    tax_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("9999999999.99"))],
        verbose_name=_("GST / tax"),
    )
    total_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("9999999999.99"))],
        verbose_name=_("Total amount"),
    )
    document = models.FileField(upload_to=bill_document_path, blank=True, null=True)
    document_name = models.CharField(max_length=255, blank=True, default="")
    document_size = models.BigIntegerField(default=0)
    # the same file uploaded twice is the same bill: the hash finds it
    document_sha256 = models.CharField(max_length=64, blank=True, default="", db_index=True)
    status = models.CharField(max_length=10, choices=BillStatus.choices, default=BillStatus.UNPAID)
    paid_on = models.DateField(null=True, blank=True, verbose_name=_("Paid on"))
    payment_mode = models.CharField(
        max_length=15, choices=PaymentMethod.choices, blank=True, default="", verbose_name=_("Payment mode")
    )
    payment_reference = models.CharField(
        max_length=100, blank=True, default="", verbose_name=_("Payment reference"),
        help_text=_("UTR, cheque or transaction number"),
    )
    payment_note = models.TextField(blank=True, default="", verbose_name=_("Payment note"))
    reading = models.CharField(max_length=10, choices=BillReading.choices, blank=True, default=BillReading.NONE)
    reading_started_at = models.DateTimeField(null=True, blank=True)
    reading_error = models.CharField(max_length=255, blank=True, default="")
    # the fields the reading filled in, highlighted on the form until the bill is saved
    filled_fields = models.JSONField(default=list, blank=True)
    # the last due-date alert sent ("before-7", "due", "overdue-2", ...), so none is sent twice
    last_alert = models.CharField(max_length=20, blank=True, default="")
    created_by = models.ForeignKey(
        "employee.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="vertex_bills"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Bill")
        verbose_name_plural = _("Bills & Invoices")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.vendor_name or _('Bill')} {self.bill_number}".strip()

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("vertex-bill", args=[self.pk])

    def get_edit_url(self):
        from django.urls import reverse

        return reverse("vertex-bill-edit", args=[self.pk])

    def get_pay_url(self):
        from django.urls import reverse

        return reverse("vertex-bill-pay", args=[self.pk])

    def get_document_url(self):
        from django.urls import reverse

        return reverse("vertex-bill-document", args=[self.pk])

    @property
    def is_image(self):
        return os.path.splitext(self.document_name or (self.document.name if self.document else ""))[1].lower() in (
            ".png", ".jpg", ".jpeg",
        )

    @property
    def is_overdue(self):
        from django.utils import timezone

        return self.status == BillStatus.UNPAID and self.due_date is not None and self.due_date < timezone.localdate()

    @property
    def days_to_due(self):
        from django.utils import timezone

        if self.status != BillStatus.UNPAID or self.due_date is None:
            return None
        return (self.due_date - timezone.localdate()).days

    def get_vendor_display(self):
        return conditional_escape(self.vendor_name) if self.vendor_name else "-"

    def get_bill_number_display(self):
        return conditional_escape(self.bill_number) if self.bill_number else "-"

    def get_total_display(self):
        return rupees(self.total_amount)

    def get_subtotal_display(self):
        return rupees(self.subtotal)

    def get_tax_display(self):
        return rupees(self.tax_amount)

    def get_bill_date_display(self):
        from django.utils.formats import date_format

        return date_format(self.bill_date, "j M Y") if self.bill_date else "-"

    def get_due_display(self):
        from django.utils.formats import date_format
        from django.utils.html import format_html

        if self.due_date is None:
            return "-"
        shown = date_format(self.due_date, "j M Y")
        days = self.days_to_due
        if days is None:
            return shown
        if days < 0:
            note, colour = _("%(n)s days overdue") % {"n": -days}, "#dc2626"
        elif days == 0:
            note, colour = _("due today"), "#f59e0b"
        elif days <= 7:
            note, colour = _("in %(n)s days") % {"n": days}, "#f59e0b"
        else:
            return shown
        return format_html('{} <span style="color:{};font-size:.75rem">({})</span>', shown, colour, note)

    def get_status_key(self):
        return "overdue" if self.is_overdue else self.status

    def get_status_html(self):
        if self.is_overdue:
            return _colour_html("#dc2626", _("Overdue"))
        colour = {"draft": "#6b7280", "unpaid": "#3b82f6", "paid": "#16a34a", "cancelled": "#9ca3af"}.get(
            self.status, "#6b7280"
        )
        return _colour_html(colour, self.get_status_display())

    def get_payment_display(self):
        if self.status != BillStatus.PAID:
            return "-"
        return self.get_payment_mode_display() or "-"


def rupees(amount):
    """₹11,800.00, or "-" for no amount."""
    return f"₹{amount:,.2f}" if amount is not None else "-"


class AllBills(Bill):
    """Permission switch only: ``view_allbills`` shows every bill, not only the ones you entered."""

    class Meta:
        proxy = True
        verbose_name = _("Bills (all)")
        verbose_name_plural = _("Bills (all)")


# Every action on a bill has a permission of its own, given to anyone on its own (directly or through a
# group); the roles in vertex/roles.py are only starting sets. Bill itself carries view (own bills), add,
# change (edit the details) and delete (discard a draft); the switches below carry the rest. Each shows in
# Settings > Permissions as a row of its own; only the one checkbox named here is used.


class BillPayment(Bill):
    """Permission switch only: ``change_billpayment`` marks a bill paid, with its date, mode and reference."""

    class Meta:
        proxy = True
        verbose_name = _("Bill payment")
        verbose_name_plural = _("Bill payments")


class BillCancellation(Bill):
    """
    Permission switch only: ``change_billcancellation`` marks an unpaid bill as cancelled. Nothing is deleted:
    the bill stays in the list as Cancelled, stops counting as unpaid and gets no more alerts.
    """

    class Meta:
        proxy = True
        verbose_name = _("Mark bills as cancelled")
        verbose_name_plural = _("Mark bills as cancelled")


class BillAlertSend(Bill):
    """
    Permission switch only: ``change_billalertsend`` gives Settings > Vertex > Bill Alerts its "Send alerts now"
    button, which sends the alerts that are due straight away instead of waiting for the daily time.
    """

    class Meta:
        proxy = True
        verbose_name = _("Send bill alerts now")
        verbose_name_plural = _("Send bill alerts now")


class BillAlertSetting(Bill):
    """
    Permission switch only: ``change_billalertsetting`` opens Settings > Vertex > Bill Alerts, which switches
    the due-date alerts on or off and sets when they go out. Receiving them needs no permission: each goes to
    whoever entered the bill.
    """

    class Meta:
        proxy = True
        verbose_name = _("Bill alert settings")
        verbose_name_plural = _("Bill alert settings")



# ---------------------------------------------------------------------------
# Vertex notices in Microsoft Teams (Settings > Vertex > Teams Notifications)
#
# * view_teamsnoticesetting     the page and the app package for IT
# * change_teamsnoticesetting   who gets the notices (nobody, a few people, everyone) and the Teams app ID
# * add_teamsnotice             send yourself a test notification
# Getting the notices needs no permission.
# ---------------------------------------------------------------------------


class TeamsNoticeMode(models.TextChoices):
    OFF = "off", _("Off")
    TRIAL = "trial", _("Trial: only the people chosen below")
    EVERYONE = "everyone", _("Everyone with a linked Microsoft account")


class TeamsNoticeSetting(models.Model):
    """The one set-up of Vertex notices in Teams (always the row with id 1)."""

    mode = models.CharField(
        max_length=10, choices=TeamsNoticeMode.choices, default=TeamsNoticeMode.OFF, verbose_name=_("Send to")
    )
    people = models.ManyToManyField("employee.Employee", blank=True, related_name="+", verbose_name=_("People in the trial"))
    app_id = models.CharField(max_length=36, blank=True, default="", verbose_name=_("Teams app ID"))
    last_error = models.CharField(max_length=500, blank=True, default="", editable=False)

    class Meta:
        verbose_name = _("Teams notifications")
        verbose_name_plural = _("Teams notifications")
        default_permissions = ("view", "change")

    def __str__(self):
        return str(_("Teams notifications"))

    @classmethod
    def current(cls):
        setting, _created = cls.objects.get_or_create(pk=1)
        return setting


class TeamsNotice(models.Model):
    """One notice on its way to one person's Teams activity feed. Kept for 30 days."""

    PENDING, SENT, FAILED = "pending", "sent", "failed"
    STATES = ((PENDING, _("Waiting")), (SENT, _("Sent")), (FAILED, _("Not sent")))

    employee = models.ForeignKey("employee.Employee", on_delete=models.CASCADE, related_name="+")
    text = models.CharField(max_length=150)
    link = models.CharField(max_length=500, blank=True, default="")
    state = models.CharField(max_length=10, choices=STATES, default=PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_try_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("Teams test notification")
        default_permissions = ("add",)
        indexes = [models.Index(fields=["state", "next_try_at"], name="vertex_teams_notice_due")]

    def __str__(self):
        return f"{self.employee_id} - {self.state}"


# ---------------------------------------------------------------------------
# Dashboard and talent analytics: permission switches only
# ---------------------------------------------------------------------------


class VertexDashboard(Project):
    """Permission switch only: ``view_vertexdashboard`` opens the Vertex overview page."""

    class Meta:
        proxy = True
        verbose_name = _("Vertex dashboard")
        verbose_name_plural = _("Vertex dashboard")


class TalentAnalytics(Appraisal):
    """Permission switch only: ``view_talentanalytics`` opens the analytics page (HR and leadership)."""

    class Meta:
        proxy = True
        verbose_name = _("Talent analytics")
        verbose_name_plural = _("Talent analytics")


class PayrollExport(Promotion):
    """Permission switch only: ``view_payrollexport`` downloads the CSV of completed promotions."""

    class Meta:
        proxy = True
        verbose_name = _("Payroll export")
        verbose_name_plural = _("Payroll export")


class ManagementReport(Project):
    """Permission switch only: ``view_managementreport`` opens the Reports page and its printable version."""

    class Meta:
        proxy = True
        verbose_name = _("Management report")
        verbose_name_plural = _("Management report")
