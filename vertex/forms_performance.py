"""
vertex/forms_performance.py - feedback, performance report and improvement plan forms.
"""

import re

from django import forms
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from employee.models import Employee
from vertex import feedback_forms, performance
from vertex.widgets import StarRatingWidget
from vertex.forms import ModelForm
from vertex.models import (
    Feedback,
    PerformancePeriodType,
    Pip,
    PipOutcome,
    PipStatus,
    Project,
    SelfFeedback,
)

_DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
_PERIOD = re.compile(r"^\d{4}-(Q[1-4]|0[1-9]|1[0-2])$", re.I)


COMMENT_LIMIT = 2000


def _to_stars(score):
    """1 to 5 stars for a stored 0 to 100 score (an older score such as 72 shows as the nearest star)."""
    if score is None:
        return None
    return max(1, min(5, round(score / performance.STAR_VALUE)))


def _people(exclude=None):
    people = Employee.objects.filter(is_active=True).order_by("employee_first_name", "employee_last_name")
    return people.exclude(pk=exclude.pk) if exclude is not None else people


def _current_employee():
    from horilla.horilla_middlewares import _thread_locals
    from vertex import access

    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    return access.employee_of(user) if user is not None and user.is_authenticated else None


class QuestionFields:
    """
    The questions of a quarterly feedback form (vertex/feedback_forms.py) as form fields: stars, an optional Not
    Applicable tick and a comment for a rating; a box for a written answer. A hidden token says which questions were
    on the screen: when they are no longer the right ones (HR changed the form, or another person with another role
    was picked), nothing is saved and the right questions are shown.
    """

    required_message = _("Rate every applicable competency before submitting.")
    TOKEN = "form_token"

    def add_questions(self, questions, saved):
        """Add the fields; ``saved`` maps a question's key to (stars, not applicable, text)."""
        self.questions = questions
        self.question_fields = []
        current = feedback_forms.token(questions)
        self.questions_changed = bool(self.is_bound and self.data.get(self.TOKEN) and self.data[self.TOKEN] != current)
        if self.questions_changed:
            # the answers belong to other questions: do not put them under these
            self.data = self.data.copy()
            for name in [n for n in self.data if n.partition("_")[0] in ("score", "na", "comment", "text")]:
                del self.data[name]
            self.data[self.TOKEN] = current
        for question in questions:
            stars, not_applicable, text = saved.get(question.key, (None, False, ""))
            section = question.name.replace("|", "/")
            if question.type == feedback_forms.TEXT:
                name = f"text_{question.key}"
                self._add_field(name, 12, forms.CharField(
                    required=False, label=_("Your answer"), initial=text, max_length=COMMENT_LIMIT,
                    widget=forms.Textarea(attrs={"rows": 2}),
                ))
                self.vm_sections[name] = section
                continue
            score = f"score_{question.key}"
            # the person gives 1 to 5 stars; the reports keep working in 0 to 100, so a star is worth 20
            self._add_field(score, 5 if question.allow_na else 6, forms.IntegerField(
                required=False, min_value=1, max_value=5, label=_("Rating"), initial=stars, widget=StarRatingWidget(),
            ))
            self.vm_sections[score] = f"{section}|{question.hint}"
            if question.allow_na:
                self._add_field(f"na_{question.key}", 2, forms.BooleanField(
                    required=False, label=_("Not applicable"), initial=not_applicable,
                ))
            self._add_field(f"comment_{question.key}", 5 if question.allow_na else 6, forms.CharField(
                required=False, label=_("Comment"), initial=text, max_length=COMMENT_LIMIT,
                widget=forms.TextInput(attrs={"placeholder": _("Evidence or example (optional)")}),
            ))
        self.fields[self.TOKEN] = forms.CharField(required=False, initial=current, widget=forms.HiddenInput())

    def _add_field(self, name, width, field):
        self.fields[name] = field
        self.cols[name] = width
        self.question_fields.append(name)

    def clean_questions(self, data, submitting):
        """Read the answers into ``self.answers``; to submit, every rating needs stars or a Not Applicable tick."""
        self.answers = {}
        if self.questions_changed:
            self.add_error(None, _("The questions of this form have changed. Please answer the ones shown now."))
        for question in self.questions:
            if question.type == feedback_forms.TEXT:
                self.answers[question.key] = (None, False, (data.get(f"text_{question.key}") or "").strip())
                continue
            score = f"score_{question.key}"
            stars = data.get(score)
            not_applicable = bool(question.allow_na and data.get(f"na_{question.key}"))
            if submitting and stars is None and not not_applicable and score not in self.errors:
                self.add_error(score, self.required_message)
            self.answers[question.key] = (
                None if not_applicable else stars, not_applicable, (data.get(f"comment_{question.key}") or "").strip()
            )


class FeedbackForm(QuestionFields, ModelForm):
    """
    Structured quarterly feedback, on the manager form of the person's role: the built-in one rates the six
    competencies, and Client & Stakeholder Communication can be marked Not Applicable. Ratings can be left empty
    while the feedback is a draft, but every applicable one is required to submit it.
    """

    vm_icon = "chatbubble-ellipses-outline"
    vm_hint = "Nothing here reaches the employee until HR has approved and published it."
    vm_add_another = False
    cols = {
        "subject": 4, "project": 4, "period": 4, "constructive_summary": 12, "strengths": 6,
        "improvement_areas": 6, "action_plan": 12, "internal_notes": 12, "submit_now": 12,
    }

    submit_now = forms.BooleanField(
        required=False, label=_("Submit for HR approval now"),
        help_text=_("Leave off to keep it as a draft you can still edit."),
    )

    class Meta:
        model = Feedback
        fields = [
            "subject", "project", "period", "constructive_summary", "strengths",
            "improvement_areas", "action_plan", "internal_notes",
        ]
        labels = {"constructive_summary": _("Summary for the employee")}
        widgets = {
            "constructive_summary": forms.Textarea(attrs={"rows": 3}),
            "strengths": forms.Textarea(attrs={"rows": 2}),
            "improvement_areas": forms.Textarea(attrs={"rows": 2}),
            "action_plan": forms.Textarea(attrs={"rows": 2}),
            "internal_notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        from vertex import access

        super().__init__(*args, **kwargs)
        me = _current_employee()
        self.fields["subject"].queryset = _people(exclude=me)
        self.fields["subject"].widget.attrs["data-vm-questions-for"] = "1"  # see modal_form.html
        from horilla.horilla_middlewares import _thread_locals

        request = getattr(_thread_locals, "request", None)
        user = getattr(request, "user", None)
        self.fields["project"].queryset = (
            access.visible_projects(user).order_by("name") if user is not None else Project.objects.none()
        )
        self.fields["project"].required = False
        if not self.instance.pk:
            self.fields["period"].initial = performance.suggested_quarter()
        self.cols = dict(self.cols)  # per form: the class level dict is shared
        self.vm_sections = {
            "constructive_summary": _("Feedback"),
            "internal_notes": _("Confidential"),
        }
        self.add_questions(*self._questions())
        self.order_fields([*self.Meta.fields, *self.question_fields, "submit_now"])

    def _chosen_subject(self):
        """Who the feedback is about as the form stands now: what was picked, else who it is about already."""
        raw = self.data.get("subject") if self.is_bound else self.initial.get("subject")
        try:
            return self.fields["subject"].queryset.filter(pk=int(raw)).first()
        except (TypeError, ValueError):
            return self.instance.subject if self.instance.subject_id else None

    def _questions(self):
        """
        (questions, answers so far). A feedback keeps the questions it was started with; a new one, or one moved to
        another person, asks what the form of that person's role asks.
        """
        from vertex import appraisal_forms

        subject = self._chosen_subject()
        if self.instance.pk and (subject is None or subject.pk == self.instance.subject_id):
            stored = list(self.instance.answers.all())
            if stored:
                return feedback_forms.numbered(stored), {
                    f"q{i}": (a.rating, a.not_applicable, a.comment) for i, a in enumerate(stored)
                }
            return feedback_forms.built_in(feedback_forms.MANAGER), {
                c.category: (None if c.not_applicable else _to_stars(c.score), c.not_applicable, c.comment)
                for c in self.instance.category_scores.all()
            }
        role = appraisal_forms.role_of(subject)
        return feedback_forms.resolve_form(role, feedback_forms.MANAGER)["questions"], {}

    @property
    def on_built_in_form(self):
        return self.questions == feedback_forms.built_in(feedback_forms.MANAGER)

    def clean_period(self):
        value = (self.cleaned_data["period"] or "").strip().upper()
        if not _PERIOD.match(value):
            raise forms.ValidationError(_("Use a quarter like 2026-Q4 or a month like 2026-10."))
        return value

    def clean_constructive_summary(self):
        value = self.cleaned_data["constructive_summary"].strip()
        if not value:
            raise forms.ValidationError(_("Write the summary the employee will see."))
        return value

    def clean_subject(self):
        subject = self.cleaned_data["subject"]
        me = _current_employee()
        if me is not None and subject.pk == me.pk:
            raise forms.ValidationError(_("You cannot submit feedback about yourself."))
        return subject

    def clean(self):
        data = super().clean()
        self.clean_questions(data, bool(data.get("submit_now")))
        return data

    def category_data(self):
        """(category key, score or None, not applicable, comment) for each competency that was filled in."""
        return feedback_forms.competency_scores(self.questions, self.answers)

    def store_answers(self, feedback):
        """Keep what was asked and answered on a role's own form; the built-in form needs only the category scores."""
        feedback_forms.store_answers(
            feedback.answers, [] if self.on_built_in_form else self.questions, self.answers
        )


def self_feedback_periods(employee, today=None):
    """
    The quarters someone can start self feedback for, the likelier one first: this quarter and the last, unless they
    already have it. In the first month of a quarter, people are still writing about the last one.
    """
    if employee is None:
        return []
    today = today or timezone.localdate()
    periods = [performance.current_quarter(today), performance.previous_quarter(today)]
    if periods[0] != performance.suggested_quarter(today):
        periods.reverse()
    done = set(employee.vertex_self_feedback.values_list("period", flat=True))
    return [p for p in periods if p not in done]


def _quarter_label(period):
    """2026-Q4 (Oct - Dec)"""
    start, end = performance.parse_period(PerformancePeriodType.QUARTERLY, period)
    return f"{period} ({date_format(start, 'M')} - {date_format(end, 'M')})"


class SelfFeedbackForm(QuestionFields, ModelForm):
    """What an employee writes about their own quarter, on the self form of their role."""

    vm_icon = "person-circle-outline"
    vm_hint = "Your own view of the quarter. It never changes your score."
    vm_add_another = False
    cols = {"period": 12, "summary": 12, "submit_now": 12}

    submit_now = forms.BooleanField(
        required=False, label=_("Submit now"),
        help_text=_("Leave off to keep it as a draft only you can see. Once submitted, it cannot be changed unless HR sends it back."),
    )

    class Meta:
        model = SelfFeedback
        fields = ["period", "summary"]
        widgets = {"summary": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, employee=None, **kwargs):
        from vertex import appraisal_forms

        super().__init__(*args, **kwargs)
        self.employee = employee or _current_employee()
        periods = self_feedback_periods(self.employee)
        if self.instance.pk:  # a wrong quarter can be put right until it is submitted
            periods.insert(0, self.instance.period)
        choices = [(p, _quarter_label(p)) for p in periods]
        if self.is_bound and self.data.get("period") not in periods:
            # saved in another tab meanwhile: choose nothing, or the next save would slip into the other quarter
            self.data = self.data.copy()
            self.data["period"] = ""
            choices.insert(0, ("", "---------"))
        self.fields["period"] = forms.ChoiceField(
            choices=choices, label=_("Quarter"), initial=periods[0] if periods else None,
            widget=forms.Select(attrs={"class": "oh-select oh-select-2 w-100"}),
            error_messages={"required": _("You already have self feedback for this quarter, or it is too long ago.")},
        )
        self.cols = dict(self.cols)
        self.vm_sections = {}
        stored = list(self.instance.answers.all()) if self.instance.pk else []
        if stored:  # it keeps the questions it was started with
            questions = feedback_forms.numbered(stored)
            saved = {f"q{i}": (a.rating, a.not_applicable, a.comment) for i, a in enumerate(stored)}
        else:
            role = appraisal_forms.role_of(self.employee)
            questions, saved = feedback_forms.resolve_form(role, feedback_forms.SELF)["questions"], {}
        self.add_questions(questions, saved)
        self.order_fields(["period", *self.question_fields, "summary", "submit_now"])
        self.vm_sections["summary"] = _("Overall")

    def clean_summary(self):
        return (self.cleaned_data.get("summary") or "").strip()

    def clean(self):
        data = super().clean()
        submit = bool(data.get("submit_now"))
        self.clean_questions(data, submit)
        if submit and not data.get("summary") and "summary" not in self.errors:
            self.add_error("summary", _("Write a few words about your quarter before submitting."))
        return data

    def store_answers(self, self_feedback):
        feedback_forms.store_answers(self_feedback.answers, self.questions, self.answers)


class RevisionForm(forms.Form):
    reason = forms.CharField(
        label=_("What needs to change?"), widget=forms.Textarea(attrs={"rows": 2}), max_length=2000
    )

    def clean_reason(self):
        value = self.cleaned_data["reason"].strip()
        if not value:
            raise forms.ValidationError(_("Say what the author should change."))
        return value


class GenerateReportForm(forms.Form):
    """Generate (or regenerate) the draft performance report of one person for one period."""

    vm_icon = "analytics-outline"
    vm_hint = "Built from approved feedback, code and project reviews and status updates."
    vm_add_another = False
    cols = {"subject": 12, "period_type": 6, "period": 6}

    subject = forms.ModelChoiceField(queryset=Employee.objects.none(), label=_("Employee"))
    period_type = forms.ChoiceField(choices=PerformancePeriodType.choices, label=_("Period type"))
    period = forms.CharField(max_length=10, label=_("Period"), help_text=_("2026-07 for a month, 2026-Q3 for a quarter"))

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance  # the framework passes one; a report form has none
        self.fields["subject"].queryset = _people()
        self.fields["period_type"].initial = PerformancePeriodType.QUARTERLY
        self.fields["period"].initial = performance.suggested_quarter()
        for field in self.fields.values():
            css = "oh-select oh-select-2" if isinstance(field.widget, forms.Select) else "oh-input w-100"
            field.widget.attrs.setdefault("class", css)

    def clean(self):
        data = super().clean()
        if data.get("period_type") and data.get("period"):
            try:
                data["period"] = performance.normalise_period(data["period_type"], data["period"])
            except ValueError as error:
                self.add_error("period", str(error))
        return data


class PipForm(ModelForm):
    vm_icon = "trending-up-outline"
    vm_hint = "A documented plan to help someone get back on track."
    vm_add_another = False
    cols = {
        "subject": 6, "start_date": 6, "reason": 12, "expected_improvement": 12, "support_provided": 12,
        "status": 6, "outcome": 6, "review_notes": 12,
    }

    class Meta:
        model = Pip
        fields = [
            "subject", "start_date", "reason", "expected_improvement", "support_provided",
            "status", "outcome", "review_notes",
        ]
        widgets = {
            "start_date": _DATE,
            "reason": forms.Textarea(attrs={"rows": 2}),
            "expected_improvement": forms.Textarea(attrs={"rows": 2}),
            "support_provided": forms.Textarea(attrs={"rows": 2}),
            "review_notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].queryset = _people()
        if self.instance.pk:
            # the person and start of a plan do not change; status, outcome and notes do
            self.fields["subject"].disabled = True
            self.fields["start_date"].disabled = True
            self.vm_sections = {"status": _("Review")}
        else:
            for name in ("status", "outcome", "review_notes"):
                del self.fields[name]
            self.fields["start_date"].initial = timezone.localdate()

    def clean_reason(self):
        value = self.cleaned_data["reason"].strip()
        if not value:
            raise forms.ValidationError(_("Say why the plan is needed."))
        return value

    def clean(self):
        data = super().clean()
        if getattr(self.instance, "pk", None) and data.get("outcome") and data.get("outcome") != PipOutcome.PENDING:
            if data.get("status") not in (PipStatus.COMPLETED, PipStatus.CLOSED):
                self.add_error("status", _("Mark the plan Completed or Closed when an outcome is recorded."))
        return data
