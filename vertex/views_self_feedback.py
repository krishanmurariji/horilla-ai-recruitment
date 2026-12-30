"""
vertex/views_self_feedback.py

Self feedback: the detail page, submitting it, sending it back, and Settings > Vertex > Quarterly Feedback, where HR
switches it on or off and keeps the role forms (vertex/feedback_forms.py). Lists and the form are in
vertex/cbv_self_feedback.py.

A draft is private. Once submitted it is read by HR and, while that switch is on, by the reporting manager. It needs no
approval, because it is shown to nobody new and counts towards nothing; HR can send it back for changes.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from horilla.decorators import any_permission_required, login_required, permission_required
from horilla.methods import handle_no_permission
from horilla.post_only import post_only
from vertex import access, feedback_forms, performance
from vertex.forms_performance import RevisionForm
from vertex.models import (
    FeedbackFormQuestion,
    FeedbackFormTemplate,
    SelfFeedbackStatus,
)
from vertex.notify import employees_with_perm, notify_employees


def _self_feedback_or_404(request, pk):
    found = access.visible_self_feedback(request.user).filter(pk=pk).first()
    if found is None:
        raise Http404
    return found


def submit_self_feedback(request, self_feedback):
    """Hand it in: HR sees it in the bell, and the reporting manager is told when managers may read it."""
    self_feedback.status = SelfFeedbackStatus.SUBMITTED
    self_feedback.submitted_at = timezone.now()
    self_feedback.revision_reason = ""
    self_feedback.save(update_fields=["status", "submitted_at", "revision_reason", "updated_at"])
    employee = self_feedback.employee
    message = str(_("%(who)s submitted their self feedback for %(period)s.")) % {
        "who": employee.get_full_name(), "period": self_feedback.period,
    }
    link, icon = self_feedback.get_absolute_url(), "person-circle-outline"
    manager = employee.get_reporting_manager() if feedback_forms.manager_reads_self() else None
    if manager is not None:
        notify_employees(employee, [manager], message, link, icon=icon)
    # one for every employee, every quarter: the bell is enough for HR
    approvers = employees_with_perm("vertex.change_feedbackapproval")
    notify_employees(employee, [p for p in approvers if p != manager], message, link, icon=icon, email=False)
    messages.success(request, _("Self feedback submitted."))


@login_required
def self_feedback_detail(request, pk):
    self_feedback = _self_feedback_or_404(request, pk)
    user = request.user
    mine = access.employee_of(user) == self_feedback.employee
    can_edit = access.can_edit_self_feedback(user, self_feedback)
    return render(
        request,
        "vertex/self_feedback_detail.html",
        {
            "item": self_feedback,
            "mine": mine,
            "answers": self_feedback.answers.all(),
            "average": self_feedback.get_average_score(),
            "can_edit": can_edit,
            "can_send_back": access.can_send_back_self_feedback(user, self_feedback),
            "revision_form": RevisionForm(),
            "manager_reads": feedback_forms.manager_reads_self(),
            # the next step for whoever reviews this person
            "feedback_url": f"{reverse('vertex-feedback-new')}?"
            + urlencode({"subject": self_feedback.employee_id, "period": self_feedback.period})
            if not mine and user.has_perm("vertex.add_feedback") and user.has_perm("vertex.view_feedback")
            else "",
        },
    )


@login_required
@post_only
def self_feedback_submit(request, pk):
    self_feedback = _self_feedback_or_404(request, pk)
    if not access.can_edit_self_feedback(request.user, self_feedback):
        return handle_no_permission(request)
    missing = feedback_forms.unanswered(self_feedback.answers.all())
    if not self_feedback.summary:
        missing.append(str(_("Overall")))
    if missing:
        messages.error(
            request, _("Finish it before submitting. Missing: %(names)s.") % {"names": ", ".join(missing)}
        )
        return redirect(self_feedback.get_absolute_url())
    submit_self_feedback(request, self_feedback)
    return redirect(self_feedback.get_absolute_url())


@login_required
@permission_required("vertex.change_feedbackapproval")
@post_only
def self_feedback_send_back(request, pk):
    self_feedback = _self_feedback_or_404(request, pk)
    if not access.can_send_back_self_feedback(request.user, self_feedback):
        messages.error(request, _("Only submitted self feedback of someone else can be sent back, while self feedback is on."))
        return redirect(self_feedback.get_absolute_url())
    form = RevisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
        return redirect(self_feedback.get_absolute_url())
    self_feedback.status = SelfFeedbackStatus.REVISION_REQUESTED
    self_feedback.revision_reason = form.cleaned_data["reason"]
    self_feedback.save(update_fields=["status", "revision_reason", "updated_at"])
    notify_employees(
        access.employee_of(request.user),
        [self_feedback.employee],
        str(_("Please revise your self feedback for %(period)s: %(reason)s"))
        % {"period": self_feedback.period, "reason": self_feedback.revision_reason},
        self_feedback.get_absolute_url(),
        icon="person-circle-outline",
        teams=_("Your self feedback for %(period)s was sent back for revision.") % {"period": self_feedback.period},
    )
    messages.success(request, _("Sent back to the employee."))
    return redirect(self_feedback.get_absolute_url())


# ---------------------------------------------------------------------------
# Settings > Vertex > Quarterly Feedback
#
# * change the switches                     change_feedbacksetting
# * see the role forms                      view_feedbackformtemplate
# * save a role's form for the first time   add_feedbackformtemplate
# * save changes to a saved form            change_feedbackformtemplate
# * go back to the built-in form            delete_feedbackformtemplate
# ---------------------------------------------------------------------------

SETTINGS_PERMS = ["vertex.change_feedbacksetting", "vertex.view_feedbackformtemplate"]
MAX_QUESTIONS = 30
MAX_NAME = 200


def _clean(text):
    """Text from a form with the NUL character removed: the database refuses it."""
    return (text or "").replace(chr(0), "")


def _designations():
    from base.models import JobPosition

    return list(JobPosition.objects.values_list("job_position", flat=True))


def _questions_from_post(post, variant):
    """(questions, errors) from the editor rows, in the order they were sent; a row with no question is ignored."""
    questions, errors, seen = [], [], set()
    indexes = sorted(int(n[5:]) for n in post if n.startswith("name_") and n[5:].isdecimal() and len(n) < 12)
    for i in indexes[: MAX_QUESTIONS * 4]:
        name = _clean(post.get(f"name_{i}")).strip()
        if not name:
            continue
        if len(name) > MAX_NAME:
            errors.append(_("A question can be at most %(n)s characters.") % {"n": MAX_NAME})
        if name.lower() in seen:
            errors.append(_("'%(name)s' appears twice.") % {"name": name})
        seen.add(name.lower())
        rating = post.get(f"type_{i}") != feedback_forms.TEXT
        competency = post.get(f"competency_{i}") or ""
        if not rating or competency not in performance.CATEGORY_BY_KEY:
            competency = ""
        if rating and not competency and variant == feedback_forms.MANAGER:
            errors.append(_("Choose the competency '%(name)s' counts towards.") % {"name": name})
        questions.append(feedback_forms.Question(
            f"q{len(questions)}", name, feedback_forms.RATING if rating else feedback_forms.TEXT, competency,
            rating and bool(post.get(f"na_{i}")), "",
        ))
    if len(questions) > MAX_QUESTIONS:
        errors.append(_("A form can have at most %(n)s questions.") % {"n": MAX_QUESTIONS})
    if not errors:
        errors += feedback_forms.form_errors(questions, variant)
    return questions, errors


def _save_form(role, variant, questions):
    with transaction.atomic():
        template = FeedbackFormTemplate.objects.filter(role__iexact=role, variant=variant).first()
        if template is None:
            template, _created = FeedbackFormTemplate.objects.get_or_create(role=role, variant=variant)
        template.save()  # the date it was last changed
        template.questions.all().delete()
        for position, question in enumerate(questions):
            FeedbackFormQuestion.objects.create(
                template=template, name=question.name, question_type=question.type, competency=question.competency,
                allow_na=question.allow_na, position=position,
            )


@login_required
@any_permission_required(SETTINGS_PERMS)
def feedback_settings(request):
    user = request.user
    can_switch = user.has_perm("vertex.change_feedbacksetting")
    can_see_forms = user.has_perm("vertex.view_feedbackformtemplate")
    source = request.POST if request.method == "POST" else request.GET
    role = _clean(source.get("role")).strip()
    # the role asked for is always in the list, so the list never shows another one than the form below it
    roles = feedback_forms.roles_with_forms([*_designations(), role]) if can_see_forms else []
    role = role or (roles[0] if roles else "")
    variant = source.get("variant")
    if variant not in feedback_forms.FeedbackFormVariant.values:
        variant = feedback_forms.SELF.value
    here = f"{request.path}?{urlencode({'role': role, 'variant': variant})}"
    saved = feedback_forms.saved_template(role, variant) if can_see_forms else None
    can_save = can_see_forms and user.has_perm(
        "vertex.change_feedbackformtemplate" if saved else "vertex.add_feedbackformtemplate"
    )
    can_reset = can_see_forms and saved is not None and user.has_perm("vertex.delete_feedbackformtemplate")
    errors, posted = [], None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "switches":
            if not can_switch:
                return handle_no_permission(request)
            feedback_forms.save_switches(bool(request.POST.get("self_on")), bool(request.POST.get("manager_reads")))
            messages.success(request, _("Quarterly feedback settings saved."))
            return redirect(here if can_see_forms else request.path)
        if action == "reset":
            if not can_reset:
                return handle_no_permission(request)
            saved.delete()
            messages.success(request, _("%(role)s uses the built-in form again.") % {"role": role})
            return redirect(here)
        if action == "save":
            if not can_save:
                return handle_no_permission(request)
            if not role or len(role) > 150:
                errors.append(_("Choose a role."))
            posted, question_errors = _questions_from_post(request.POST, variant)
            errors += question_errors
            if not errors:
                _save_form(role, variant, posted)
                messages.success(request, _("Saved the form for %(role)s.") % {"role": role})
                return redirect(here)
    return render(
        request,
        "vertex/feedback_settings.html",
        {
            "self_on": feedback_forms.self_feedback_on(), "manager_reads": feedback_forms.manager_reads_self(),
            "can_switch": can_switch, "can_see_forms": can_see_forms, "can_save": can_save, "can_reset": can_reset,
            "roles": roles, "role": role, "variant": variant, "saved": saved is not None, "errors": errors,
            "questions": posted if posted is not None else feedback_forms.resolve_form(role, variant)["questions"],
            "competencies": performance.CATEGORIES, "max_questions": MAX_QUESTIONS,
            "saved_roles": {
                name.lower() for name in FeedbackFormTemplate.objects.filter(variant=variant).values_list("role", flat=True)
            },
        },
    )
