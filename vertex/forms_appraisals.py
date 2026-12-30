"""
vertex/forms_appraisals.py - appraisal cycle, appraisal stage and goal forms.
"""

from decimal import Decimal

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from employee.models import Employee
from vertex import access, appraisal_forms, learning
from vertex.forms import ModelForm
from vertex.widgets import StarRatingWidget
from vertex.models import (
    Appraisal,
    AppraisalCycle,
    CycleStatus,
    Goal,
    GoalStatus,
)

_DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
_RATING = forms.NumberInput(attrs={"min": "1", "max": "5", "step": "0.5"})
HALF = Decimal("0.5")


def _request_user():
    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    return user if user is not None and user.is_authenticated else None


def _clean_rating(value):
    if value is not None and value % HALF != 0:
        raise forms.ValidationError(_("Rate in steps of 0.5, from 1 to 5."))
    return value


class CycleForm(ModelForm):
    vm_icon = "calendar-number-outline"
    vm_hint = "An appraisal round. Activate it later to open an appraisal for every active employee."
    vm_add_another = False
    cols = {"name": 12, "start_date": 6, "end_date": 6}

    class Meta:
        model = AppraisalCycle
        fields = ["name", "start_date", "end_date"]
        widgets = {"start_date": _DATE, "end_date": _DATE}
        labels = {"name": _("Cycle name")}

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = AppraisalCycle.objects.filter(name__iexact=name).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(_("A cycle with this name already exists."))
        return name

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", _("The end date cannot be before the start date."))
        return data


class _StageForm(ModelForm):
    """
    A self or manager appraisal form built from the role's form (HR's saved one, or the built-in one): a star rating
    per rated area, a Not Applicable tick where the area allows it, a box for each written question, and one overall
    comment. The areas answered are stored with the appraisal; the stage's score becomes its 1-5 rating.
    """

    variant = None
    rating_field = comment_field = ""
    comment_label = ""
    comment_required_message = ""
    vm_add_another = False

    class Meta:
        model = Appraisal
        fields = []

    def __init__(self, *args, **kwargs):
        self.cols = {}
        super().__init__(*args, **kwargs)
        role = appraisal_forms.role_of(self.instance.employee) if self.instance.pk else ""
        resolved = appraisal_forms.resolve_form(role, self.variant)
        self.areas = resolved["areas"]
        self.weighted = resolved["weighted"]
        saved = {a.position: a for a in self.instance.area_scores.all() if a.variant == self.variant} if self.instance.pk else {}
        for index, area in enumerate(self.areas):
            old = saved.get(index)
            if area.type == appraisal_forms.RATING:
                weight = f" ({area.weight}%)" if self.weighted and area.weight else ""
                self.fields[f"rating_{index}"] = forms.IntegerField(
                    label=f"{area.name}{weight}", required=False, min_value=1, max_value=5,
                    widget=StarRatingWidget(), initial=old.rating if old else None,
                )
                self.cols[f"rating_{index}"] = 12 if not area.allow_na else 9
                if area.allow_na:
                    self.fields[f"na_{index}"] = forms.BooleanField(
                        label=_("Not applicable"), required=False, initial=bool(old and old.not_applicable)
                    )
                    self.cols[f"na_{index}"] = 3
            else:
                self.fields[f"text_{index}"] = forms.CharField(
                    label=area.name, required=False, max_length=2000, initial=old.text if old else "",
                    widget=forms.Textarea(attrs={"rows": 2}),
                )
                self.cols[f"text_{index}"] = 12
        self.fields["overall_comments"] = forms.CharField(
            label=self.comment_label, required=True, max_length=4000,
            initial=getattr(self.instance, self.comment_field, "") or "", widget=forms.Textarea(attrs={"rows": 4}),
        )
        self.cols["overall_comments"] = 12

    def clean_overall_comments(self):
        value = self.cleaned_data["overall_comments"].strip()
        if not value:
            raise forms.ValidationError(self.comment_required_message)
        return value

    def clean(self):
        data = super().clean()
        self.answers = []
        for index, area in enumerate(self.areas):
            if area.type != appraisal_forms.RATING:
                self.answers.append((None, False, (data.get(f"text_{index}") or "").strip()))
                continue
            na = bool(area.allow_na and data.get(f"na_{index}"))
            rating = data.get(f"rating_{index}")
            if not na and rating is None and f"rating_{index}" not in self.errors:
                self.add_error(f"rating_{index}", _("Choose a rating from 1 to 5.") if not area.allow_na else _("Choose a rating, or tick Not applicable."))
            self.answers.append((None if na else rating, na, ""))
        return data

    def save(self, commit=True):
        """The instance gets this stage's rating and comments; the areas are stored by ``store`` once it is saved."""
        instance = super().save(commit=False)
        rows = [(a, ans) for a, ans in zip(self.areas, self.answers)]
        got = appraisal_forms.score(
            [(ans[0], area.weight, ans[1]) for area, ans in rows if area.type == appraisal_forms.RATING], self.weighted
        )
        setattr(instance, self.rating_field, appraisal_forms.to_five_point(got) if got is not None else None)
        setattr(instance, self.comment_field, self.cleaned_data["overall_comments"])
        if commit:
            instance.save()
            self.store(instance)
        return instance

    def store(self, appraisal):
        appraisal_forms.store_answers(appraisal, self.variant, self.areas, self.answers)


class SelfAppraisalForm(_StageForm):
    verbose_name = _("Self assessment")
    vm_icon = "person-circle-outline"
    vm_hint = "Rate your own work this cycle and answer the questions. Your manager sees this before they evaluate you."
    variant = appraisal_forms.AppraisalFormVariant.SELF
    rating_field, comment_field = "self_rating", "self_comments"
    comment_label = _("Overall - what went well, and what did not")
    comment_required_message = _("Add a few words about your work this cycle.")


class ManagerAppraisalForm(_StageForm):
    verbose_name = _("Manager evaluation")
    vm_icon = "ribbon-outline"
    vm_hint = "Your evaluation. The employee sees it only after HR releases the final rating."
    variant = appraisal_forms.AppraisalFormVariant.MANAGER
    rating_field, comment_field = "manager_rating", "manager_comments"
    comment_label = _("Overall evaluation")
    comment_required_message = _("Write your evaluation.")


class ReleaseAppraisalForm(ModelForm):
    verbose_name = _("Release final rating")
    vm_icon = "checkmark-done-outline"
    vm_hint = "The final rating the employee will see. It starts from the employee's and manager's scores blended with the HR-set split; change it if you need to."
    vm_add_another = False
    cols = {"final_rating": 12, "final_comments": 12}

    class Meta:
        model = Appraisal
        fields = ["final_rating", "final_comments"]
        widgets = {"final_rating": _RATING, "final_comments": forms.Textarea(attrs={"rows": 3})}
        labels = {"final_rating": _("Final rating (1 to 5)"), "final_comments": _("Note to the employee (optional)")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["final_rating"].required = True
        if self.instance.pk and self.instance.final_rating is None:
            suggestion = appraisal_forms.suggested_final(self.instance) or self.instance.manager_rating
            self.initial["final_rating"] = suggestion  # form.initial wins over field.initial
            share = appraisal_forms.self_weight()
            self.fields["final_rating"].help_text = _(
                "Suggested from the employee's score (%(self)s%%) and the manager's score (%(mgr)s%%)."
            ) % {"self": share, "mgr": 100 - share}

    def clean_final_rating(self):
        return _clean_rating(self.cleaned_data["final_rating"])


class GoalForm(ModelForm):
    vm_icon = "flag-outline"
    vm_hint = "A goal or KRA with a weight. The weights of one person's active goals in a cycle add up to at most 100."
    vm_add_another = False
    cols = {
        "employee": 6, "cycle": 6, "title": 12, "category": 12, "weightage": 6, "target_date": 6, "description": 12,
    }

    class Meta:
        model = Goal
        fields = ["employee", "cycle", "title", "category", "weightage", "target_date", "description"]
        widgets = {"target_date": _DATE, "description": forms.Textarea(attrs={"rows": 3})}
        labels = {"weightage": _("Weight (%)"), "cycle": _("Appraisal cycle")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = _request_user()
        people = access.assignable_employees(user) if user is not None else Employee.objects.none()
        self.fields["employee"].queryset = people.order_by("employee_first_name", "employee_last_name")
        cycles = AppraisalCycle.objects.filter(status__in=[CycleStatus.DRAFT, CycleStatus.ACTIVE])
        if self.instance.cycle_id:
            cycles = AppraisalCycle.objects.filter(pk=self.instance.cycle_id) | cycles
        self.fields["cycle"].queryset = cycles.distinct()
        self.fields["cycle"].empty_label = _("No cycle")
        # categories are picked, not typed: the names are the ones Suggest training knows, so a match is guaranteed
        names = sorted(learning.mapping()["goal"])
        current = self.instance.categories
        names += [name for name in current if name not in names]  # an older goal keeps its own wording
        self.fields["category"] = forms.MultipleChoiceField(
            required=False, label=_("Categories (KRA)"), choices=[(name, name) for name in names],
            widget=forms.SelectMultiple(
                attrs={"class": "w-100", "data-vm-people": "", "data-placeholder": _("Choose one or more")}
            ),
            help_text=_("Used to suggest training when the progress of a category stays low."),
        )
        self.initial["category"] = current  # form.initial wins over field.initial
        if self.instance.pk:
            self.fields["employee"].queryset = Employee.objects.filter(pk=self.instance.employee_id)
            self.fields["employee"].disabled = True

    def clean_category(self):
        value = Goal.CATEGORY_SEPARATOR.join(self.cleaned_data["category"])
        if len(value) > Goal._meta.get_field("category").max_length:
            raise forms.ValidationError(_("Choose fewer categories."))
        return value

    def clean_title(self):
        value = self.cleaned_data["title"].strip()
        if not value:
            raise forms.ValidationError(_("Give the goal a title."))
        return value

    def clean_target_date(self):
        value = self.cleaned_data["target_date"]
        # an older goal may keep a date that has since passed; a new date has to be today or later
        if value and value < timezone.localdate() and (not self.instance.pk or value != self.instance.target_date):
            raise forms.ValidationError(_("The target date cannot be in the past."))
        return value

    def clean(self):
        data = super().clean()
        employee = self.instance.employee if self.instance.employee_id else data.get("employee")
        weight = data.get("weightage")
        if employee is not None and weight:
            used = access.weight_used(employee, data.get("cycle"), exclude_pk=self.instance.pk)
            if used + weight > 100:
                self.add_error(
                    "weightage",
                    _("%(name)s already has %(used)s%% of goal weight in this cycle; at most %(left)s%% is left.")
                    % {"name": employee.get_full_name(), "used": used, "left": max(0, 100 - used)},
                )
        return data


class MyGoalForm(GoalForm):
    """A goal someone sets for themselves: there is nobody to choose, the view gives the person."""

    vm_hint = "A goal for yourself. Your reporting manager sees it too. The weights of your active goals in a cycle add up to at most 100."
    cols = {**GoalForm.cols, "cycle": 12}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields["employee"]
        self.instance.employee = access.employee_of(_request_user())


class GoalProgressForm(ModelForm):
    verbose_name = _("Update progress")
    vm_icon = "trending-up-outline"
    vm_hint = "Where this goal stands. At 100% it is marked Completed."
    vm_add_another = False
    cols = {"progress": 6, "status": 6}

    class Meta:
        model = Goal
        fields = ["progress", "status"]
        widgets = {"progress": forms.NumberInput(attrs={"min": "0", "max": "100", "step": "5"})}
        labels = {"progress": _("Progress (%)")}

    def clean(self):
        data = super().clean()
        progress, status = data.get("progress"), data.get("status")
        if progress is None or not status:
            return data     
        if status == GoalStatus.COMPLETED:
            data["progress"] = 100
        elif progress >= 100 and status != GoalStatus.CANCELLED:
            data["status"] = GoalStatus.COMPLETED
        elif progress > 0 and status == GoalStatus.NOT_STARTED:
            data["status"] = GoalStatus.IN_PROGRESS
        return data
