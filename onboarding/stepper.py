"""
stepper.py

Full-page "Configure Onboarding" stepper for a candidate: Offer, Hiring &
Closure -> Pre-Joining Checklist -> Job Profile -> Post-Joining Checklist
-> Roles & Responsibility -> Do's & Don'ts -> Employee Checklist ->
Finalize. Steps always run in this fixed order (no per-step skipping);
Do's & Don'ts can be left empty, and then the candidate never sees it.
"Offer, Hiring & Closure" (step key "documents", kept from when this was
just Document Verification) bundles three tabs - Offer Letter/LOI,
Document Verification, and Background Verification - so all of a
candidate's closing paperwork lives in one place instead of Document
Verification sitting alone as step 1 and the offer letter separately
near the end.
Employee Checklist tasks are always done by the candidate themself (no
assignee to pick), unlike pre_joining/post_joining tasks which are done by
someone else about the candidate. Steps render as
htmx fragments swapped into the page's right-hand content column; the
left column (step list) persists across navigation, and any step can be
jumped to directly, up to the furthest one actually reached.
"""

import re
import secrets
from datetime import timedelta

from dateutil.relativedelta import relativedelta
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _

from base.models import Department, EmployeeShift, EmployeeType, JobPosition, JobRole, WorkType
from employee.models import Employee
from horilla.decorators import hx_request_required, login_required, permission_required
from onboarding.forms import (
    BackgroundVerificationForm,
    ChecklistTemplateSelectForm,
    DosDontsForm,
    OnboardingDetailsForm,
    OnboardingDocumentRequestForm,
    RolesResponsibilityForm,
    WelcomeMessageForm,
)
from base.mail_helpers import run_in_background
from onboarding.document_mails import notify_candidate_document_approved
from onboarding.job_details import copy_job_details
from onboarding.mailers import (
    notify_candidate_document_reminder,
    notify_onboarding_buddy_assigned,
    notify_reporting_manager_assigned,
    notify_reporting_manager_removed,
    notify_tasks_assigned,
)
from onboarding.models import (
    CandidateChecklistTask,
    CandidateStage,
    OnboardingCandidateDetail,
    OnboardingPortal,
    TaskTemplate,
    TaskTemplateTask,
)
from recruitment.models import Candidate, CandidateDocument, CandidateDocumentRequest
from recruitment.views.views import notify_candidate_of_document_rejection

STEPS = [
    ("documents", _("Offer, Hiring & Closure")),
    ("pre_joining", _("Pre-Joining Checklist")),
    ("details", _("Job Profile")),
    ("post_joining", _("Post-Joining Checklist")),
    ("roles", _("Roles & Responsibility")),
    ("dos_donts", _("Do's & Don'ts")),
    ("employee_checklist", _("Employee Checklist")),
    ("finalize", _("Finalize")),
]
STEP_KEYS = [key for key, _label in STEPS]
STEP_LABELS = dict(STEPS)
PHASE_STEP_LABELS = {
    "pre_joining": _("Pre-Joining Checklist"),
    "post_joining": _("Post-Joining Checklist"),
    "employee_checklist": _("Employee Checklist"),
}
# Phases whose tasks the candidate is the one who does the work, so the
# stepper never asks for an employee assignee - unlike pre_joining/
# post_joining, which are always done by someone else about the candidate.
CANDIDATE_ASSIGNED_PHASES = {"employee_checklist"}

# CandidateDocument.clean()'s size/format checks only run when a
# document_request_id is attached (they read its configured max_size/
# format), which the HR ad hoc "Documents" tab upload never has - so it
# needs its own cap rather than relying on that check.
DEFAULT_MAX_UPLOAD_SIZE_MB = 25


def sync_onboarding_chats_safely(candidate):
    """The candidate's Reporting Manager / Buddy chats (chat/onboarding.py); never stops an onboarding save."""
    from django.apps import apps

    if apps.is_installed("chat"):
        from chat.onboarding import sync_onboarding_chats_safely as sync

        sync(candidate)


def _get_detail(candidate):
    detail, _created = OnboardingCandidateDetail.objects.get_or_create(candidate_id=candidate)
    return detail


def _maybe_mark_onboarding_complete(candidate):
    """
    Marks the candidate's onboarding fully complete the first time every
    one of their checklist tasks (pre- and post-joining alike) reaches
    Done. One-directional - never unset once set, even if a task is later
    reopened (e.g. a proof removal reverting a task to todo).
    """
    detail = _get_detail(candidate)
    if detail.onboarding_completed_at:
        return
    tasks = candidate.checklist_tasks.all()
    if tasks.exists() and not tasks.exclude(status="done").exists():
        detail.onboarding_completed_at = timezone.now()
        detail.save(update_fields=["onboarding_completed_at"])


def _next_key(current_key):
    idx = STEP_KEYS.index(current_key)
    return STEP_KEYS[idx + 1] if idx + 1 < len(STEP_KEYS) else STEP_KEYS[-1]


def _prev_key(current_key):
    idx = STEP_KEYS.index(current_key)
    return STEP_KEYS[idx - 1] if idx > 0 else STEP_KEYS[0]


def _is_step_unlocked(detail, step_key):
    """
    A step is reachable once the candidate has gotten at least one step
    away from it - i.e. it's already been reached, or it's the very next
    one after the furthest point reached so far. Anything further is
    locked, so the stepper's own nav can't be used to skip past steps
    (and their validation) that haven't actually been completed yet.
    """
    return STEP_KEYS.index(step_key) <= STEP_KEYS.index(detail.furthest_step_key) + 1


def _advance_furthest_if_needed(detail, step_key):
    if STEP_KEYS.index(step_key) > STEP_KEYS.index(detail.furthest_step_key):
        detail.furthest_step_key = step_key
        detail.save(update_fields=["furthest_step_key"])


def _candidate_own_employee_id(candidate):
    """
    Finds the Employee record that corresponds to this candidate, if any -
    checking converted_employee_id first, but falling back to an email
    match, since the self-service onboarding portal's own employee_creation
    view never sets converted_employee_id (only the recruitment-side force
    "Convert to Employee" action does), even though it creates a real
    Employee with the candidate's email.
    """
    if candidate.converted_employee_id_id:
        return candidate.converted_employee_id_id
    match = Employee.objects.filter(email=candidate.email).first()
    return match.pk if match else None


def _assignable_employees(candidate):
    """
    Employees selectable as reporting manager / buddy / task assignee -
    excludes the candidate's own employee record, since a candidate can't
    be their own manager/buddy/task doer.
    """
    employees = Employee.objects.filter(is_active=True)
    own_id = _candidate_own_employee_id(candidate)
    if own_id:
        employees = employees.exclude(pk=own_id)
    return employees


def _nav_context(candidate, detail, active_key):
    nav_steps = [{"key": key, "label": label} for key, label in STEPS]
    return {
        "candidate": candidate,
        "detail": detail,
        "nav_steps": nav_steps,
        "active_key": active_key,
        "active_index": STEP_KEYS.index(active_key),
        "unlocked_index": STEP_KEYS.index(detail.furthest_step_key) + 1,
        # steps already got past keep their tick when the stepper is reopened on an earlier step;
        # once the configuration is finished, every step is done
        "done_index": len(STEP_KEYS)
        if detail.configuration_finalized_at
        else STEP_KEYS.index(detail.furthest_step_key),
    }


def _document_context(candidate):
    return {
        "requests": CandidateDocumentRequest.objects.filter(candidate_id=candidate),
        "documents": CandidateDocument.objects.filter(candidate_id=candidate).order_by("-id"),
    }


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# "4 January", "4th of Jan", "January 4", "04/01/2027", "2027-01-04"
_WRITTEN_DATE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b|\b{_MONTH}\s+\d{{1,2}}\b|\b\d{{1,4}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}\b",
    re.IGNORECASE,
)


def _mentions(text, name):
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE) is not None


def _swap_name(text, old, new):
    return re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", lambda _match: new, text) if old else text


def _last_saved_welcome_message(candidate):
    """
    Fallback prefill for a candidate who doesn't have their own welcome
    message yet - HR usually writes near-identical welcome notes for
    every new hire, so starting from whatever was last actually saved
    in the same company saves re-typing it each time. Only ever used as
    the form's initial value, never written to the candidate's own row
    unless they actually save it themselves.

    The note was written to somebody else, so their name is replaced by this
    candidate's. When it still names another new hire after that (it was
    copied on without being corrected), or gives a date (their joining date,
    most likely), nothing is suggested at all.
    """
    saved = (
        OnboardingCandidateDetail.objects.exclude(welcome_message="")
        .exclude(welcome_message__isnull=True)
        .exclude(candidate_id=candidate)
        .filter(candidate_id__recruitment_id__company_id=candidate.recruitment_id.company_id_id)
    )
    row = saved.select_related("candidate_id").order_by("-welcome_message_updated_at").first()
    if row is None or _WRITTEN_DATE.search(row.welcome_message):
        return ""
    old_name = " ".join((row.candidate_id.name or "").split())
    new_name = " ".join((candidate.name or "").split())
    message = _swap_name(row.welcome_message, old_name, new_name)
    if old_name and new_name:
        message = _swap_name(message, old_name.split()[0], new_name.split()[0])

    own_words = {word.lower() for word in new_name.split()}
    for name in saved.values_list("candidate_id__name", flat=True):
        words = (name or "").split()
        if words and words[0].lower() not in own_words and _mentions(message, words[0]):
            return ""
    return message


def _default_due_date(candidate, phase, days):
    """
    When a task of a group is due unless HR picks another day: that many days after the
    joining date. A Pre-Joining task has to be done before the person joins, so there the
    days count from today and never run past the joining date.
    """
    if not days:
        return None
    today = timezone.localdate()
    if phase == "pre_joining":
        due_date = today + timedelta(days=days)
        if candidate.joining_date:
            due_date = max(min(due_date, candidate.joining_date), today)
        return due_date
    return (candidate.joining_date or today) + timedelta(days=days)


def _task_groups(candidate, phase, template_ids):
    """
    Tasks for the selected Task Groups, grouped under their group heading.
    Removing a task from a candidate's checklist happens at the group level
    only - deselecting a Task Group above removes all of its tasks - so
    there's no per-task exclusion state to track here.
    """
    # TaskTemplateTask has no company-scoped manager of its own - route the
    # requested template_ids through TaskTemplate.objects (which is
    # HorillaCompanyManager-scoped) first, so a request naming another
    # company's TaskTemplate silently drops it instead of leaking that
    # company's group/task titles into this candidate's checklist.
    visible_template_ids = TaskTemplate.objects.filter(pk__in=template_ids).exclude(
        phase="offboarding"
    )
    tasks = (
        TaskTemplateTask.objects.filter(template_id__in=visible_template_ids)
        .select_related("template_id")
        .order_by("template_id__id", "sequence", "id")
    )
    existing = {
        row.template_task_id_id: row
        for row in candidate.checklist_tasks.filter(phase=phase, template_task_id__in=tasks)
    }
    groups = []
    groups_by_id = {}
    for task in tasks:
        template = task.template_id
        group = groups_by_id.get(template.id)
        if group is None:
            group = {"template": template, "rows": []}
            groups_by_id[template.id] = group
            groups.append(group)
        existing_row = existing.get(task.id)
        if existing_row and existing_row.due_date:
            due_date = existing_row.due_date
        else:
            due_date = _default_due_date(candidate, phase, template.default_due_offset)
        group["rows"].append(
            {
                "task": task,
                "assignee_id": (
                    existing_row.assignee_id_id
                    if existing_row
                    else template.default_assignee_id_id
                ),
                "due_date": due_date,
            }
        )
    return groups


def _checklist_context(candidate, phase):
    existing_template_ids = list(
        candidate.checklist_tasks.filter(phase=phase)
        .exclude(template_task_id__isnull=True)
        .values_list("template_task_id__template_id", flat=True)
        .distinct()
    )
    form = ChecklistTemplateSelectForm(
        phase=phase, initial={"templates": existing_template_ids}
    )
    return {
        "form": form,
        "phase": phase,
        "phase_label": PHASE_STEP_LABELS[phase],
        "groups": _task_groups(candidate, phase, existing_template_ids),
        "employees": _assignable_employees(candidate),
    }


def _probation_end_initial(candidate, detail):
    """
    The probation end the Job Profile step starts with. Until HR has saved this step, it counts the default
    probation period from the joining date: the date filled in at hiring was counted from the hiring day,
    often weeks before the joining date. After that, what HR saved.
    """
    saved_once = STEP_KEYS.index(detail.furthest_step_key or STEP_KEYS[0]) > STEP_KEYS.index("details")
    if not saved_once and not detail.configuration_finalized_at and candidate.joining_date:
        months = candidate._default_probation_months()
        if months:
            return candidate.joining_date + relativedelta(months=months)
    return candidate.get_default_probation_end()


def _render_step(request, candidate, detail, step_key, extra=None):
    if step_key not in STEP_KEYS:
        return _render_step(request, candidate, detail, STEP_KEYS[0], extra)

    context = _nav_context(candidate, detail, step_key)
    context["back_key"] = _prev_key(step_key) if step_key != STEP_KEYS[0] else None
    context["next_key"] = _next_key(step_key) if step_key != "finalize" else None
    context.update(extra or {})

    if step_key == "details":
        if "form" not in context:
            context["form"] = OnboardingDetailsForm(
                exclude_employee_id=_candidate_own_employee_id(candidate),
                candidate=candidate,
                initial={
                    "job_position_id": candidate.job_position_id_id,
                    # nothing saved yet: the department the job position belongs to
                    "department_id": detail.department_id_id
                    or getattr(candidate.job_position_id, "department_id_id", None),
                    "job_role_id": detail.job_role_id_id,
                    "reporting_manager_id": detail.reporting_manager_id_id,
                    "buddy_id": detail.buddy_id_id,
                    "shift_id": detail.shift_id_id,
                    "work_type_id": detail.work_type_id_id,
                    "employee_type_id": detail.employee_type_id_id,
                    "date_of_joining": candidate.joining_date,
                    # Falls back to what the current Default Probation
                    # Period setting would compute, when nothing has been
                    # saved yet - Candidate.save() only auto-fills this
                    # once, at the moment of hiring, so a default period
                    # set (or changed) afterward would otherwise never
                    # show up here at all.
                    "probation_end": _probation_end_initial(candidate, detail),
                },
            )
        template = "onboarding/stepper/step_details.html"

    elif step_key in ("pre_joining", "post_joining", "employee_checklist"):
        context.update(_checklist_context(candidate, step_key))
        template = "onboarding/stepper/step_checklist.html"

    elif step_key == "documents":
        context.update(_document_context(candidate))
        context.setdefault(
            "welcome_form",
            WelcomeMessageForm(
                instance=detail,
                initial={
                    "welcome_message": detail.welcome_message
                    or _last_saved_welcome_message(candidate)
                },
            ),
        )
        context.setdefault(
            "background_form", BackgroundVerificationForm(instance=detail)
        )
        context["latest_loi"] = candidate.get_latest_loi_response()
        template = "onboarding/stepper/step_offer_hiring_closure.html"

    elif step_key == "roles":
        context.setdefault("form", RolesResponsibilityForm(instance=detail))
        template = "onboarding/stepper/step_roles.html"

    elif step_key == "dos_donts":
        context.setdefault("form", DosDontsForm(instance=detail))
        template = "onboarding/stepper/step_dos_donts.html"

    else:
        context.update(_finalize_context(candidate, detail))
        template = "onboarding/stepper/step_finalize.html"

    return render(request, template, context)


def _finalize_context(candidate, detail):
    doc_requests = CandidateDocumentRequest.objects.filter(candidate_id=candidate)
    mandatory_requests = doc_requests.filter(is_mandatory=True)
    return {
        "mandatory_requests": mandatory_requests,
        # every requested document, the optional ones marked as such
        "document_requests": doc_requests.order_by("-is_mandatory", "title"),
        "total_requests": doc_requests.count(),
        "pre_joining_count": candidate.checklist_tasks.filter(phase="pre_joining").count(),
        "post_joining_count": candidate.checklist_tasks.filter(phase="post_joining").count(),
        "employee_checklist_count": candidate.checklist_tasks.filter(
            phase="employee_checklist"
        ).count(),
        "portal_sent": candidate.start_onboard,
    }


@login_required
@permission_required("recruitment.change_candidate")
def finalize_onboarding(request, pk):
    """
    Finalize's "Finish Configuration" action - deliberately does not touch
    the shared email_send view (recruitment/onboarding/urls.py "email-send"),
    which is also used by the recruitment pipeline and the candidate list's
    own bulk "Send Portal" action. This just flips the status flag, with no
    email and no portal token, matching the explicit "no mail" requirement.
    """
    candidate = get_object_or_404(Candidate, pk=pk)
    detail = _get_detail(candidate)
    if request.method == "POST":
        if detail.furthest_step_key != "finalize":
            messages.error(
                request, _("Please complete every step before finishing configuration.")
            )
            return redirect(reverse("onboarding-stepper-page", kwargs={"pk": candidate.pk}))
        # Reporting Manager/Buddy assignment mails only go out the first
        # time this candidate's configuration is finalized - re-finalizing
        # must never re-send them. This used to ask "is start_onboard still off?",
        # but sending the candidate the portal link switches that on too, so a
        # candidate who got the link before Finish Configuration never had the
        # mails sent. The finalized timestamp is what says "already finalized".
        is_first_finalize = detail.configuration_finalized_at is None
        Candidate.objects.filter(pk=candidate.pk).update(start_onboard=True)
        if not detail.configuration_finalized_at:
            detail.configuration_finalized_at = timezone.now()
            detail.save(update_fields=["configuration_finalized_at"])
        if is_first_finalize:
            notify_reporting_manager_assigned(candidate, detail.reporting_manager_id)
            notify_onboarding_buddy_assigned(candidate, detail.buddy_id)
            notify_tasks_assigned(
                candidate,
                candidate.checklist_tasks.exclude(phase__in=CANDIDATE_ASSIGNED_PHASES)
                .exclude(status="done")
                .select_related("assignee_id")
                .order_by("due_date", "id"),
            )
        # the candidate's chats with their Reporting Manager and Buddy (idempotent; see chat/onboarding.py)
        sync_onboarding_chats_safely(Candidate.objects.get(pk=candidate.pk))
        try:
            stage = candidate.recruitment_id.onboarding_stage.first()
            CandidateStage.objects.get_or_create(
                candidate_id=candidate, defaults={"onboarding_stage_id": stage}
            )
        except Exception:
            pass
        messages.success(request, _("Onboarding configuration completed"))
    next_url = request.POST.get("next") or reverse("candidates-view")
    return redirect(next_url)


@login_required
@permission_required("recruitment.change_candidate")
def onboarding_stepper_page(request, pk):
    candidate = get_object_or_404(Candidate, pk=pk)
    detail = _get_detail(candidate)
    return render(
        request,
        "onboarding/stepper/page.html",
        {
            **_nav_context(candidate, detail, STEP_KEYS[0]),
            "landing_key": STEP_KEYS[0],
        },
    )


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def stepper_step(request, pk, step_key):
    candidate = get_object_or_404(Candidate, pk=pk)
    detail = _get_detail(candidate)
    if step_key not in STEP_KEYS:
        step_key = STEP_KEYS[0]

    if not _is_step_unlocked(detail, step_key):
        messages.error(
            request, _("Please complete the previous steps first.")
        )
        step_key = detail.furthest_step_key
        return _render_step(request, candidate, detail, step_key)

    if request.method == "POST":
        error = _save_step(request, candidate, detail, step_key)
        if error:
            messages.error(request, error)
            return _render_step(request, candidate, detail, step_key)
        next_key = _next_key(step_key)
        _advance_furthest_if_needed(detail, next_key)
        return _render_step(request, candidate, detail, next_key)

    _advance_furthest_if_needed(detail, step_key)
    return _render_step(request, candidate, detail, step_key)


def _save_step(request, candidate, detail, step_key):
    """
    Returns an error message string if the step failed to save/validate,
    otherwise None.
    """
    if step_key == "documents":
        # Both forms are bound to the same `detail` instance, so validating
        # both before saving either leaves `detail` fully populated from
        # one save() call - no need for two separate writes.
        welcome_form = WelcomeMessageForm(request.POST, request.FILES, instance=detail)
        if not welcome_form.is_valid():
            return _("Please check the welcome message.")
        background_form = BackgroundVerificationForm(request.POST, instance=detail)
        if not background_form.is_valid():
            return _("Please check the background verification notes.")
        if detail.welcome_message:
            detail.welcome_message_updated_at = timezone.now()
        detail.save()
        return None

    if step_key == "details":
        form = OnboardingDetailsForm(
            request.POST,
            exclude_employee_id=_candidate_own_employee_id(candidate),
            candidate=candidate,
        )
        if not form.is_valid():
            problems = " ".join(
                str(message) for messages_ in form.errors.values() for message in messages_
            )
            return (_("Please check the job profile details.") + " " + problems).strip()
        data = form.cleaned_data
        candidate.job_position_id = (
            JobPosition.objects.filter(pk=data["job_position_id"]).first()
            if data["job_position_id"]
            else None
        )
        candidate.joining_date = data["date_of_joining"]
        candidate.probation_end = data["probation_end"]
        try:
            candidate.save()
        except ValidationError as error:
            # Candidate.save() has its own rules (open positions, ...); show them
            # instead of letting the page fail with a server error.
            return " ".join(error.messages)

        detail.department_id = (
            Department.objects.filter(pk=data["department_id"]).first()
            if data["department_id"]
            else None
        )
        detail.job_role_id = (
            JobRole.objects.filter(pk=data["job_role_id"]).first()
            if data["job_role_id"]
            else None
        )
        previous_reporting_manager = detail.reporting_manager_id
        previous_buddy = detail.buddy_id
        detail.reporting_manager_id = (
            Employee.objects.filter(pk=data["reporting_manager_id"]).first()
            if data["reporting_manager_id"]
            else None
        )
        detail.buddy_id = (
            Employee.objects.filter(pk=data["buddy_id"]).first()
            if data["buddy_id"]
            else None
        )
        detail.shift_id = (
            EmployeeShift.objects.filter(pk=data["shift_id"]).first()
            if data["shift_id"]
            else None
        )
        detail.work_type_id = (
            WorkType.objects.filter(pk=data["work_type_id"]).first()
            if data["work_type_id"]
            else None
        )
        detail.employee_type_id = (
            EmployeeType.objects.filter(pk=data["employee_type_id"]).first()
            if data["employee_type_id"]
            else None
        )
        detail.save()
        # The employee record may exist already (the portal can be used before this step is saved)
        employee = Employee.objects.entire().filter(pk=_candidate_own_employee_id(candidate)).first()
        if employee is not None:
            try:
                copy_job_details(candidate, employee)
            except ValidationError as error:
                return " ".join(error.messages)

        # Only notify on a change made *after* the initial finalize (which
        # already sent its own assignment mail) - re-saving this step
        # during the first-time setup, before finalize, must stay silent
        # even if the reporting manager is picked, cleared, and re-picked
        # a few times along the way.
        # "Finalized" is the configuration being finished - not start_onboard, which the
        # "Send Portal" mail also switches on, possibly long before Finish Configuration.
        if detail.configuration_finalized_at:
            if previous_reporting_manager != detail.reporting_manager_id:
                if previous_reporting_manager:
                    notify_reporting_manager_removed(candidate, previous_reporting_manager)
                if detail.reporting_manager_id:
                    notify_reporting_manager_assigned(candidate, detail.reporting_manager_id)
            if previous_buddy != detail.buddy_id and detail.buddy_id:
                notify_onboarding_buddy_assigned(candidate, detail.buddy_id)
            if previous_reporting_manager != detail.reporting_manager_id or previous_buddy != detail.buddy_id:
                # the old person's chat becomes read-only, the new person gets one
                sync_onboarding_chats_safely(Candidate.objects.get(pk=candidate.pk))
        return None

    if step_key in ("pre_joining", "post_joining", "employee_checklist"):
        return _save_checklist_tasks(request, candidate, step_key)

    if step_key == "roles":
        form = RolesResponsibilityForm(request.POST, instance=detail)
        if not form.is_valid():
            return _("Please check the roles & responsibilities.")
        form.save()
        return None

    if step_key == "dos_donts":
        form = DosDontsForm(request.POST, instance=detail)
        if not form.is_valid():
            return _("Please check the do's & don'ts.")
        form.save()
        return None

    return None


def _save_checklist_tasks(request, candidate, phase):
    candidate_assigned = phase in CANDIDATE_ASSIGNED_PHASES
    task_ids = request.POST.getlist("task_id")
    # See the matching comment in _task_groups - TaskTemplateTask isn't
    # company-scoped on its own, so route through TaskTemplate.objects
    # (which is) to keep a POSTed task_id from another company's template
    # from being honored here.
    template_tasks = {
        str(task.pk): task
        for task in TaskTemplateTask.objects.filter(
            pk__in=task_ids, template_id__in=TaskTemplate.objects.exclude(phase="offboarding")
        ).select_related("template_id")
    }
    assignee_ids = {
        request.POST.get(f"assignee_{task_id}")
        for task_id in task_ids
        if request.POST.get(f"assignee_{task_id}")
    }
    employees = {
        str(employee.pk): employee
        for employee in Employee.objects.filter(pk__in=assignee_ids)
    }

    candidate_own_employee = (
        Employee.objects.filter(pk=_candidate_own_employee_id(candidate)).first()
        if candidate_assigned
        else None
    )

    unassigned = []
    newly_assigned = []
    for task_id in task_ids:
        template_task = template_tasks.get(task_id)
        if not template_task:
            continue
        if candidate_assigned:
            # Employee Checklist tasks are self-service - the stepper form
            # never shows an assignee picker for this phase (_task_rows.html)
            # - so the assignee is the candidate's own Employee record
            # (once they have one), not left blank. That also makes these
            # tasks actually show up in the candidate's own My Tasks once
            # they're an employee, since visibility there is assignee-based
            # (checklist_access.visible_tasks_queryset).
            assignee = candidate_own_employee
        else:
            assignee_raw = request.POST.get(f"assignee_{task_id}") or None
            assignee = employees.get(assignee_raw) if assignee_raw else None
            if not assignee:
                unassigned.append(template_task.title)
        # The date input is pre-filled (see _task_groups' matching due_date
        # computation) with the group's default offset from the candidate's
        # joining date, but it's a real date picker - whatever the user
        # actually submits wins, whether that's the untouched prefill or a
        # manually-picked date. Only falls back to auto-computing here if
        # the field came through empty/unparseable (e.g. JS disabled).
        due_date = parse_date(request.POST.get(f"due_date_{task_id}") or "")
        if due_date is None:
            due_date = _default_due_date(candidate, phase, template_task.template_id.default_due_offset)
        # Not update_or_create(): it wraps get_or_create() in
        # select_for_update(), and CandidateChecklistTask's manager
        # (HorillaCompanyManager) adds a DISTINCT to every queryset once a
        # company is selected - Postgres rejects "FOR UPDATE" combined with
        # DISTINCT outright, so update_or_create() 500s here in production
        # (sqlite doesn't enforce that combination, so this never showed up
        # locally). A plain get-then-save/create sidesteps the locking
        # entirely, which this per-request save doesn't need anyway.
        existing_task = CandidateChecklistTask.objects.filter(
            candidate_id=candidate, template_task_id=template_task, phase=phase
        ).first()
        previous_assignee = existing_task.assignee_id_id if existing_task else None
        if existing_task:
            existing_task.title = template_task.title
            existing_task.assignee_id = assignee
            existing_task.due_date = due_date
            existing_task.save(update_fields=["title", "assignee_id", "due_date"])
            _task_obj, created = existing_task, False
        else:
            _task_obj = CandidateChecklistTask.objects.create(
                candidate_id=candidate,
                template_task_id=template_task,
                phase=phase,
                title=template_task.title,
                assignee_id=assignee,
                due_date=due_date,
            )
            created = True
        if created:
            _task_obj.status_updated_at = timezone.now()
            _task_obj.save(update_fields=["status_updated_at"])
        if assignee and assignee.pk != previous_assignee and _task_obj.status != "done":
            newly_assigned.append(_task_obj)
    submitted_ids = [int(task_id) for task_id in task_ids if task_id.isdigit()]
    candidate.checklist_tasks.filter(phase=phase).exclude(
        template_task_id__in=submitted_ids
    ).delete()

    # Finishing the configuration tells everyone about their tasks; after that,
    # only whoever is given a task by a later change is told.
    if newly_assigned and not candidate_assigned and _get_detail(candidate).configuration_finalized_at:
        notify_tasks_assigned(candidate, newly_assigned)

    if unassigned:
        return _("Choosing an assignee is required for every task: %(tasks)s") % {
            "tasks": ", ".join(unassigned)
        }
    return None


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def checklist_task_rows(request, pk, phase):
    candidate = get_object_or_404(Candidate, pk=pk)
    template_ids = request.GET.getlist("templates")
    context = {
        "candidate": candidate,
        "phase": phase,
        "groups": _task_groups(candidate, phase, template_ids),
        "employees": _assignable_employees(candidate),
        # the same choices the step offers: with none, the step itself says so, not "select one above"
        "no_groups_exist": not TaskTemplate.objects.filter(phase=phase).exists(),
    }
    return render(request, "onboarding/stepper/_task_rows.html", context)


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def document_request_modal(request, pk):
    candidate = get_object_or_404(Candidate, pk=pk)
    if request.method == "POST":
        form = OnboardingDocumentRequestForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            # Nothing else guards against requesting the same document
            # twice for one candidate (e.g. a double click on "Request
            # Document") - each click created its own separate
            # CandidateDocumentRequest row with the same title, so one
            # could end up approved while its identically-named sibling
            # still sat there unfilled, reading like a stale/duplicate
            # entry that "won't go away" even after the other was dealt
            # with. Block an exact-title repeat instead - locking the
            # candidate row for the duration of the check-then-create
            # closes the race between two near-simultaneous submissions
            # (candidate_id is a ManyToManyField, so there's no direct FK
            # to lock on CandidateDocumentRequest itself).
            with transaction.atomic():
                Candidate.objects.entire().select_for_update().get(pk=candidate.pk)
                duplicate = CandidateDocumentRequest.objects.filter(
                    candidate_id=candidate, title__iexact=data["title"]
                ).exists()
                if not duplicate:
                    doc_request = CandidateDocumentRequest.objects.create(
                        title=data["title"],
                        format=data["format"],
                        max_size=data["max_size"],
                        is_mandatory=data["is_mandatory"],
                        description=data["description"],
                    )
                    doc_request.candidate_id.add(candidate)
            if duplicate:
                # The modal's own hx-target is #documentListContainer (see
                # document_request_modal.html), not the modal body itself,
                # and its form unconditionally closes the modal ~150ms
                # after any submit - so a field error rendered back into
                # the modal would never actually be seen. Surface this via
                # the same messages framework "Document request created"
                # already relies on below, and re-render the unchanged
                # list so the response still matches what htmx expects to
                # swap into that target.
                messages.error(
                    request,
                    _("This candidate already has a document request titled \"%(title)s\".")
                    % {"title": data["title"]},
                )
                return render(
                    request,
                    "onboarding/stepper/_document_list.html",
                    {"candidate": candidate, **_document_context(candidate)},
                )
            # (the candidate is mailed by recruitment.signals.mail_candidates_when_document_requested)
            messages.success(request, _("Document request created"))
            return render(
                request,
                "onboarding/stepper/_document_list.html",
                {"candidate": candidate, **_document_context(candidate)},
            )
    else:
        form = OnboardingDocumentRequestForm()
    return render(
        request,
        "onboarding/stepper/document_request_modal.html",
        {"candidate": candidate, "form": form},
    )


def candidate_upload_link(request, candidate):
    """
    The link the candidate uploads documents through (their onboarding portal). A used or
    missing portal gets a fresh token, exactly like the main "Send Portal Link" action does.
    """
    portal, created = OnboardingPortal.objects.get_or_create(candidate_id=candidate)
    if created or portal.used:
        # No portal link yet, or the candidate already finished the whole
        # self-onboarding flow with it (used=True blocks re-entry) - either
        # way the old token (if any) won't get them in.
        portal.token = secrets.token_hex(15)
        portal.used = False
        portal.save(update_fields=["token", "used"])
    if request is not None:
        protocol = "https" if request.is_secure() else "http"
        origin = f"{protocol}://{request.get_host()}"
    else:  # no request (e.g. the API): the site's configured address, if there is one
        from django.conf import settings

        origin = next(
            (o.rstrip("/") for o in (getattr(settings, "CSRF_TRUSTED_ORIGINS", None) or []) if o.startswith("http")),
            "",
        )
    return f"{origin}/onboarding/document-upload/{portal.token}/"


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def document_request_cancel(request, pk, req_id):
    candidate = get_object_or_404(Candidate, pk=pk)
    doc_request = get_object_or_404(
        CandidateDocumentRequest, pk=req_id, candidate_id=candidate
    )
    if request.method == "POST":
        # The CandidateDocument placeholder row (no file) is auto-created the
        # moment a request is made and protected against deletion, so it has
        # to go first regardless of whether a file was ever submitted.
        CandidateDocument.objects.filter(document_request_id=doc_request).delete()
        doc_request.delete()
        messages.success(request, _("Document request removed"))
    return render(
        request,
        "onboarding/stepper/_document_list.html",
        {"candidate": candidate, **_document_context(candidate)},
    )


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def document_upload(request, pk):
    candidate = get_object_or_404(Candidate, pk=pk)
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        uploaded = request.FILES.get("document")
        if title and uploaded:
            if uploaded.size > DEFAULT_MAX_UPLOAD_SIZE_MB * 1024 * 1024:
                messages.error(
                    request,
                    _("File size exceeds the %(limit)s MB limit.")
                    % {"limit": DEFAULT_MAX_UPLOAD_SIZE_MB},
                )
                return render(
                    request,
                    "onboarding/stepper/_document_list.html",
                    {"candidate": candidate, **_document_context(candidate)},
                )
            document = CandidateDocument(
                title=title,
                candidate_id=candidate,
                document=uploaded,
                status="submitted",
            )
            try:
                document.full_clean()
                document.save()
                messages.success(request, _("Document uploaded"))
            except ValidationError as e:
                messages.error(request, " ".join(e.messages))
    return render(
        request,
        "onboarding/stepper/_document_list.html",
        {"candidate": candidate, **_document_context(candidate)},
    )


@login_required
@permission_required("recruitment.change_candidate")
def send_document_reminder(request, pk, doc_id):
    """
    Emails the candidate a reminder for one specific still-pending document
    request. Called via plain jQuery $.post() from the "Send Onboarding
    Portal" modal (see send_portal_status's docstring for why that modal's
    fragments avoid htmx/@hx_request_required), so this returns JSON
    instead of an HTML fragment.
    """
    if request.method != "POST":
        return JsonResponse({"error": str(_("Invalid request"))}, status=405)
    candidate = get_object_or_404(Candidate, pk=pk)
    document = get_object_or_404(CandidateDocument, pk=doc_id, candidate_id=candidate)
    if document.document or document.status in ("approved", "rejected"):
        return JsonResponse(
            {"error": str(_("This document is no longer pending."))}, status=400
        )
    if not candidate.email:
        return JsonResponse(
            {"error": str(_("This candidate has no email address on file."))},
            status=400,
        )
    notify_candidate_document_reminder(candidate, document)
    return JsonResponse({"success": True})


def _candidate_tasks_context(candidate):
    tasks = list(
        candidate.checklist_tasks.select_related("assignee_id", "template_task_id").order_by(
            "phase", "id"
        )
    )
    phase_groups = [
        {"key": key, "label": label, "tasks": [task for task in tasks if task.phase == key]}
        for key, label in CandidateChecklistTask.PHASE_CHOICES
    ]
    return {"candidate": candidate, "tasks": tasks, "phase_groups": phase_groups}


@login_required
@permission_required("recruitment.view_candidate")
def candidate_tasks_tab(request, pk, **kwargs):
    """
    Candidate profile tab listing every CandidateChecklistTask for this
    candidate - task, assignee, and completion state.
    """
    candidate = get_object_or_404(Candidate, pk=pk)
    return render(
        request, "onboarding/candidate_tasks_tab.html", _candidate_tasks_context(candidate)
    )


@login_required
@permission_required("recruitment.change_candidate")
def send_portal_status(request, pk):
    """
    Status fragment shown inside the "Send Onboarding Portal" confirmation
    modal, right before the actual send - either a warning that Configure
    Onboarding hasn't been done yet for this candidate (no reporting
    manager/buddy/checklist tasks exist at all), or, once it has, a
    Pre-Joining Checklist progress bar - so whoever's about to notify the
    candidate can see what state things are actually in first.

    Called via plain jQuery $.get() (see actions.html / send_mail.html),
    not htmx, so this deliberately has no @hx_request_required - that
    decorator would 405 every one of these calls since none of them ever
    carry an HX-Request header.
    """
    candidate = get_object_or_404(Candidate, pk=pk)
    configured = OnboardingCandidateDetail.objects.filter(candidate_id=candidate).exists()
    context = {"candidate": candidate, "configured": configured}
    if configured:
        pre_joining_tasks = candidate.checklist_tasks.filter(phase="pre_joining")
        pre_total = pre_joining_tasks.count()
        pre_done = pre_joining_tasks.filter(status="done").count()

        post_joining_tasks = candidate.checklist_tasks.filter(phase="post_joining")
        post_total = post_joining_tasks.count()
        post_done = post_joining_tasks.filter(status="done").count()

        documents = list(
            CandidateDocument.objects.filter(candidate_id=candidate)
            .select_related("document_request_id")
            .order_by("-id")
        )
        pending_documents = [
            doc
            for doc in documents
            if not doc.document and doc.status not in ("approved", "rejected")
        ]
        context.update(
            pre_total=pre_total,
            pre_done=pre_done,
            pre_percent=round(pre_done / pre_total * 100) if pre_total else 0,
            post_total=post_total,
            post_done=post_done,
            post_percent=round(post_done / post_total * 100) if post_total else 0,
            documents=documents,
            pending_documents=pending_documents,
            documents_total=len(documents),
            documents_pending=len(pending_documents),
        )
    return render(request, "onboarding/stepper/_send_portal_status.html", context)


@login_required
@hx_request_required
@permission_required("recruitment.change_candidate")
def document_status_update(request, pk, doc_id, action):
    candidate = get_object_or_404(Candidate, pk=pk)
    document = get_object_or_404(CandidateDocument, pk=doc_id, candidate_id=candidate)
    if request.method == "POST":
        if action == "under_verification":
            document.status = "under_verification"
            document.save()
        elif action == "verified":
            document.status = "approved"
            document.save()
            run_in_background(notify_candidate_document_approved, document)
        elif action == "rejected":
            document.reject_reason = request.POST.get("reject_reason", "")
            document.status = "rejected"
            document.save()
            notify_candidate_of_document_rejection(document)
    return render(
        request,
        "onboarding/stepper/_document_list.html",
        {"candidate": candidate, **_document_context(candidate)},
    )
