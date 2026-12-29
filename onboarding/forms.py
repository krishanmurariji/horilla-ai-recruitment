"""
forms.py

This module contains the form classes used in the application.

Each form represents a specific functionality or data input in the
application. They are responsible for validating
and processing user input data.

Classes:
- YourForm: Represents a form for handling specific data input.

Usage:
from django import forms

class YourForm(forms.Form):
    field_name = forms.CharField()

    def clean_field_name(self):
        # Custom validation logic goes here
        pass
"""

import html
import re
import uuid
from datetime import date
from typing import Any

import bleach
from bleach.css_sanitizer import CSSSanitizer

from django import forms
from django.contrib.auth.forms import UserCreationForm as UserForm
from django.forms import DateInput, ValidationError
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm
from base.methods import reload_queryset
from employee.filters import EmployeeFilter
from employee.models import (
    Employee,
    EmployeeEducation,
    EmployeeEmergencyContact,
    EmployeeExperience,
    phone_validator,
)
from horilla_auth.models import HorillaUser
from horilla_widgets.widgets.horilla_multi_select_field import HorillaMultiSelectField
from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget
from base.forms import Form as HorillaForm
from base.forms import ModelForm as HorillaModelForm
from base.models import (
    Department,
    EmployeeShift,
    EmployeeType,
    JobPosition,
    JobRole,
    WorkType,
)
from onboarding.models import (
    PHASE_CHOICES,
    CandidateChecklistTask,
    CandidateStage,
    CandidateTask,
    OnboardingCandidateDetail,
    OnboardingStage,
    OnboardingTask,
    TaskTemplate,
    TaskTemplateTask,
)
from recruitment.models import FORMATS, Candidate


class UserCreationFormCustom(UserForm):
    """
    Overriding user creation form to apply some styles
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        for _, field in self.fields.items():
            widget = field.widget
            if isinstance(
                widget,
                (
                    forms.NumberInput,
                    forms.EmailInput,
                    forms.TextInput,
                    forms.PasswordInput,
                ),
            ):
                field.widget.attrs.update(
                    {
                        "class": "oh-input oh-input--password w-100",
                        "placeholder": field.label,
                    }
                )
            elif isinstance(widget, (forms.DateField)):
                field.widget.attrs.update({"class": "oh-input oh-calendar-input w-100"})
            elif isinstance(
                widget, (forms.NumberInput, forms.EmailInput, forms.TextInput)
            ):
                field.widget.attrs.update(
                    {"class": "oh-input w-100", "placeholder": field.label}
                )
            elif isinstance(widget, (forms.Select,)):
                field.empty_label = f"---Choose {field.label}---"
                field.widget.attrs.update(
                    {"class": "oh-select oh-select-2 select2-hidden-accessible"}
                )
            elif isinstance(widget, (forms.Textarea)):
                field.widget.attrs.update(
                    {
                        "class": "oh-input w-100",
                        "placeholder": field.label,
                        "rows": 2,
                        "cols": 40,
                    }
                )
            elif isinstance(
                widget,
                (
                    forms.CheckboxInput,
                    forms.CheckboxSelectMultiple,
                ),
            ):
                field.widget.attrs.update({"class": "oh-switch__checkbox"})


class OnboardingCandidateForm(ModelForm):
    """
    Form for Candidate model
    """

    class Meta:
        """
        Meta class for some additional options
        """

        model = Candidate
        fields = "__all__"
        exclude = (
            "stage_id",
            "assigned_manager",
            "confirmation",
            "hired",
            "referral",
            "portfolio",
            "canceled",
            "is_active",
            "resume",
            "schedule_date",
            "job_position_id",
        )
        widgets = {
            "joining_date": DateInput(attrs={"type": "date"}),
        }
        labels = {
            "name": _("Full Name"),
            "email": _("Email"),
            "mobile": _("Mobile"),
        }


class UserCreationForm(UserCreationFormCustom):
    """
    Form for HorillaUser model
    """

    class Meta:
        """
        Meta class to add some additional options
        """

        model = HorillaUser
        fields = ["password1", "password2"]


class OnboardingViewTaskForm(ModelForm):
    """
    Form for OnboardingTask model
    """

    candidates = forms.ModelMultipleChoiceField(
        queryset=Candidate.objects.all(),
        # widget=forms.SelectMultiple(attrs={"class": "select2-hidden-accessible "}),
        required=False,
    )
    stage_id = forms.HiddenInput()
    task_title = forms.CharField(label=(_("Task title")))
    managers = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.all(),
        # widget=forms.SelectMultiple(attrs={"class": "select2-hidden-accessible "})
    )
    is_required = forms.BooleanField(required=False, label=_("Is Required"))

    class Meta:
        """
        Meta class for some additional options
        """

        model = CandidateTask
        fields = "__all__"
        exclude = ["status", "candidate_id", "onboarding_task_id", "is_active"]

    def clean(self):
        cleaned_data = super().clean()
        for field_name, field_instance in self.fields.items():
            if isinstance(field_instance, HorillaMultiSelectField):
                self.errors.pop(field_name, None)
                if len(self.data.getlist(field_name)) < 1:
                    raise forms.ValidationError({field_name: "Thif field is required"})
                employee_data = self.fields[field_name].queryset.filter(
                    id__in=self.data.getlist(field_name)
                )
                cleaned_data[field_name] = employee_data
        return cleaned_data

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["managers"] = HorillaMultiSelectField(
            queryset=Employee.objects.all(),
            widget=HorillaMultiSelectWidget(
                filter_route_name="employee-widget-filter",
                filter_class=EmployeeFilter,
                filter_instance_context_name="f",
                filter_template_path="employee_filters.html",
                required=True,
                instance=self.instance,
            ),
            label=_("Task Managers"),
        )
        reload_queryset(self.fields)


class OnboardingTaskForm(ModelForm):
    """
    Form for OnboardingTaskModel
    """

    class Meta:
        """
        Meta class for add some additional options
        """

        model = OnboardingTask
        fields = "__all__"
        exclude = ["is_active"]
        widgets = {
            "candidates": forms.SelectMultiple(
                attrs={"class": "oh-select oh-select-2 w-100 select2-hidden-accessible"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee_id"] = HorillaMultiSelectField(
            queryset=Employee.objects.all(),
            widget=HorillaMultiSelectWidget(
                filter_route_name="employee-widget-filter",
                filter_class=EmployeeFilter,
                filter_instance_context_name="f",
                filter_template_path="employee_filters.html",
                required=True,
                instance=self.instance,
            ),
            label=self.fields["employee_id"].label,
        )
        stage_id = self.initial.get("stage_id")
        if stage_id:
            stage = OnboardingStage.objects.get(id=stage_id)
            recruitment = stage.recruitment_id

            # Adjust the queryset based on the 'stage'
            stage_queryset = recruitment.onboarding_stage.all()
            self.fields["stage_id"].queryset = stage_queryset
            candidate_ids = stage.candidate.all().values_list("candidate_id", flat=True)
            cand_queryset = Candidate.objects.filter(id__in=candidate_ids)
            self.fields["candidates"].queryset = cand_queryset

    def clean(self):
        if isinstance(self.fields["employee_id"], HorillaMultiSelectField):
            ids = self.data.getlist("employee_id")
            if ids:
                self.errors.pop("employee_id", None)
        super().clean()


class OnboardingViewStageForm(ModelForm):
    """
    Form for OnboardingStageModel
    """

    class Meta:
        """
        Meta class for add some additional options
        """

        model = OnboardingStage
        fields = ["stage_title", "employee_id", "is_final_stage", "recruitment_id"]
        labels = {
            "stage_title": _("Stage Title"),
            "is_final_stage": _("Is Final Stage"),
        }

    def __init__(self, *args, **kwargs):
        """
        Initializes the form with custom field settings and widgets.
        """
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        self.fields["employee_id"] = HorillaMultiSelectField(
            queryset=Employee.objects.filter(is_active=True),
            widget=HorillaMultiSelectWidget(
                filter_route_name="employee-widget-filter",
                filter_class=EmployeeFilter,
                filter_instance_context_name="f",
                filter_template_path="employee_filters.html",
                required=True,
                instance=self.instance,
            ),
            label=self.fields["employee_id"].label,
        )

        # Loop through form fields and generate unique IDs for their attributes
        for field_name, field in self.fields.items():
            unique_id = str(uuid.uuid4())  # You can customize the unique ID format

            # Set the widget's attributes with the unique ID
            field.widget.attrs.update({"id": unique_id})

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("horilla_form.html", context)
        return table_html

    def clean(self):
        if isinstance(self.fields["employee_id"], HorillaMultiSelectField):
            ids = self.data.getlist("employee_id")
            if ids:
                self.errors.pop("employee_id", None)
        super().clean()


class ProfileSetupForm(ModelForm):
    """
    Form for the onboarding portal's "Profile Setup" step - profile photo
    plus a short personal write-up (about / what they love about the job /
    hobbies) shown later on their employee profile.
    """

    about = forms.CharField(
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        label=_("About"),
    )
    job_love = forms.CharField(
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        label=_("What I Love About My Job"),
    )
    hobbies_interests = forms.CharField(
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        label=_("My Interests And Hobbies"),
    )

    class Meta:
        """
        Meta class for additional options
        """

        model = Candidate
        fields = ["profile", "about", "job_love", "hobbies_interests"]
        widgets = {
            # Plain FileInput instead of the ModelForm default
            # ClearableFileInput - the latter renders "Currently: <url>" /
            # "Change:" text nodes around the file input that the portal's
            # JS-driven avatar preview can't hide (it only hides the actual
            # <input>), leaking the raw avatar URL onto the page.
            "profile": forms.FileInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        placeholders = {
            "about": _("A short introduction about yourself..."),
            "job_love": _("What excites you about this role..."),
            "hobbies_interests": _("Things you enjoy outside of work..."),
        }
        for field_name, placeholder in placeholders.items():
            self.fields[field_name].widget.attrs.update(
                {"rows": 4, "maxlength": 1000, "placeholder": placeholder}
            )
        self.fields["profile"].required = False


class EmployeeCreationForm(ModelForm):
    """
    Form for Employee Model
    """

    employee_first_name = forms.CharField(required=True, label=_("First Name"))
    employee_last_name = forms.CharField(required=True, label=_("Last Name"))
    # Overriding the field like this bypasses the model field's own
    # validators=[phone_validator] (ModelForm only auto-applies those to
    # fields it generates itself from the model) - re-declared explicitly
    # here so phone format is still actually checked.
    phone = forms.CharField(
        required=True, label=_("Phone"), validators=[phone_validator]
    )
    address = forms.CharField(required=True, label=_("Address"))
    country = forms.CharField(required=True, label=_("Country"))
    state = forms.CharField(required=True, label=_("State"))
    zip = forms.CharField(required=True, label=_("Zip"))
    # asked only of someone who has been married; a single person can leave it empty (saved as 0)
    children = forms.IntegerField(required=False, min_value=0, label=_("Children"))

    class Meta:
        """
        Meta class to add some additional options
        """

        model = Employee
        fields = "__all__"
        exclude = (
            "employee_user_id",
            "employee_profile",
            "email",
            "is_active",
            "additional_info",
            "is_from_onboarding",
            "is_directly_converted",
            # Replaced by build_employee_emergency_contact_formset below - a single
            # employee can have more than one emergency contact now, these
            # three flat fields only ever held one. Kept on the model
            # itself (existing reports/exports/API still read them).
            "emergency_contact",
            "emergency_contact_name",
            "emergency_contact_relation",
            # Replaced by EmployeeEducationFormSet/EmployeeExperienceFormSet
            # below - the candidate already gave this as multiple
            # structured entries on the application form, so this onboarding
            # step reviews/edits those instead of asking for one flat
            # summary. Kept on the model itself (existing reports/exports/
            # API still read them) but no longer collected here.
            "qualification",
            "experience",
        )
        widgets = {
            "dob": DateInput(attrs={"type": "date"}),
        }

    def clean_dob(self):
        # Mirrors recruitment.forms.ApplicationForm.clean_dob - same rule
        # applied on the candidate side, kept consistent here.
        dob = self.cleaned_data.get("dob")
        if dob:
            today = date.today()
            if dob > today:
                raise ValidationError(_("Date of birth cannot be in the future."))
            age = (
                today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
            )
            if age < 15:
                raise ValidationError(_("Employee must be at least 15 years old."))
            if age > 100:
                raise ValidationError(_("Enter a valid date of birth."))
        return dob

    def _clean_name_field(self, field_name):
        # Mirrors recruitment.forms.ApplicationForm.clean_name - same rule
        # applied on the candidate side, kept consistent here.
        value = (self.cleaned_data.get(field_name) or "").strip()
        value = re.sub(r"\s+", " ", value)
        if value and not re.match(r"^[A-Za-z ]+$", value):
            raise ValidationError(_("Name can only contain letters and spaces."))
        return value

    def clean_employee_first_name(self):
        return self._clean_name_field("employee_first_name")

    def clean_employee_last_name(self):
        return self._clean_name_field("employee_last_name")

    def clean_address(self):
        address = (self.cleaned_data.get("address") or "").strip()
        if len(address) < 5:
            raise ValidationError(_("Enter a complete address."))
        return address

    def clean_zip(self):
        zip_code = (self.cleaned_data.get("zip") or "").strip()
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9 -]{2,9}$", zip_code):
            raise ValidationError(_("Enter a valid zip/postal code."))
        return zip_code

    def clean(self):
        cleaned_data = self.cleaned_data
        if cleaned_data.get("children") is not None and cleaned_data["children"] < 0:
            raise ValidationError(
                {"children": _("No of children should be a postive integier")}
            )
        if cleaned_data.get("children") is None:
            if cleaned_data.get("marital_status") in (None, "", "single"):
                cleaned_data["children"] = 0
            else:
                raise ValidationError({"children": _("Enter the number of children (0 if none).")})

        return super().clean()


_TEXT_INPUT_CLASS = "oh-input w-100 mb-2"
_DATE_INPUT_CLASS = "oh-input w-100 mb-2"


class EmployeeEducationForm(forms.ModelForm):
    """Adds date-ordering validation on top of the plain ModelForm the
    factory would otherwise auto-generate - inlineformset_factory doesn't
    let you attach a clean() without passing a real form class."""

    class Meta:
        model = EmployeeEducation
        fields = [
            "degree",
            "specialization",
            "percentage_cgpa",
            "start_date",
            "end_date",
            "university",
            "location",
        ]

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("DELETE"):
            return cleaned_data
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and start_date > date.today():
            self.add_error(
                "start_date", _("Start of course cannot be in the future.")
            )
        if start_date and end_date and end_date < start_date:
            self.add_error(
                "end_date", _("End of course cannot be before the start of course.")
            )
        return cleaned_data


class EmployeeExperienceForm(forms.ModelForm):
    """See EmployeeEducationForm docstring."""

    class Meta:
        model = EmployeeExperience
        fields = ["company_name", "designation", "start_date", "end_date", "location"]

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("DELETE"):
            return cleaned_data
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        today = date.today()
        if start_date and start_date > today:
            self.add_error(
                "start_date", _("Date of joining cannot be in the future.")
            )
        if end_date and end_date > today:
            self.add_error(
                "end_date", _("Date of relieving cannot be in the future.")
            )
        if start_date and end_date and end_date < start_date:
            self.add_error(
                "end_date",
                _("Date of relieving cannot be before the date of joining."),
            )
        return cleaned_data


def build_employee_education_formset(extra=0):
    """
    extra is set by the caller based on how many rows need to be shown
    blank/prefilled (see onboarding.views.employee_creation) - inline
    formsets only render `extra` rows beyond whatever the bound instance
    already has saved, so a fixed extra=0 factory can't also be used to
    seed rows from the candidate's application data.
    """
    return forms.inlineformset_factory(
        Employee,
        EmployeeEducation,
        form=EmployeeEducationForm,
        fields=[
            "degree",
            "specialization",
            "percentage_cgpa",
            "start_date",
            "end_date",
            "university",
            "location",
        ],
        widgets={
            "degree": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "specialization": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "percentage_cgpa": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "university": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "location": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "start_date": DateInput(
                attrs={"type": "date", "class": _DATE_INPUT_CLASS}
            ),
            "end_date": DateInput(attrs={"type": "date", "class": _DATE_INPUT_CLASS}),
        },
        extra=extra,
        can_delete=True,
    )


def build_employee_experience_formset(extra=0):
    """
    See build_employee_education_formset docstring re: extra.

    is_current_job is deliberately NOT in fields - by the time someone
    reaches this onboarding step they've already been hired here, so
    "currently working" at a *different* company no longer makes sense to
    offer as an option. onboarding.views.employee_creation forces every
    row back to is_current_job=False on save regardless of what was set
    when the candidate originally applied, so the template only ever
    needs to show a relieving date, never the checkbox.
    """
    return forms.inlineformset_factory(
        Employee,
        EmployeeExperience,
        form=EmployeeExperienceForm,
        fields=[
            "company_name",
            "designation",
            "start_date",
            "end_date",
            "location",
        ],
        widgets={
            "company_name": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "designation": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "location": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "start_date": DateInput(
                attrs={"type": "date", "class": _DATE_INPUT_CLASS}
            ),
            "end_date": DateInput(attrs={"type": "date", "class": _DATE_INPUT_CLASS}),
        },
        extra=extra,
        can_delete=True,
    )


class EmployeeEmergencyContactBaseFormSet(forms.BaseInlineFormSet):
    """
    Requires at least one emergency contact - previously a new hire could
    clear/skip this section entirely and continue onboarding with zero
    emergency contacts on file.
    """

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        has_contact = False
        for form in self.forms:
            if not hasattr(form, "cleaned_data") or not form.cleaned_data:
                continue
            if form.cleaned_data.get("DELETE"):
                continue
            if form.cleaned_data.get("name") and form.cleaned_data.get("phone"):
                has_contact = True
        if not has_contact:
            raise ValidationError(
                _("Please add at least one emergency contact.")
            )


def build_employee_emergency_contact_formset(extra=0):
    """
    See build_employee_education_formset docstring re: extra - a fixed
    extra=0 factory can't also seed rows from the candidate's own
    emergency contacts.
    """
    return forms.inlineformset_factory(
        Employee,
        EmployeeEmergencyContact,
        fields=["name", "phone", "relation"],
        formset=EmployeeEmergencyContactBaseFormSet,
        widgets={
            "name": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "phone": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
            "relation": forms.TextInput(attrs={"class": _TEXT_INPUT_CLASS}),
        },
        extra=extra,
        can_delete=True,
    )


class StageChangeForm(forms.ModelForm):
    """
    StageChangeForm
    """

    class Meta:
        """
        Meta class for additional options
        """

        model = CandidateStage
        fields = [
            "onboarding_stage_id",
        ]

    def clean(self):
        cleaned_data = super().clean()
        new_stage = cleaned_data.get("onboarding_stage_id")
        old_stage = self.instance.onboarding_stage_id
        if (
            new_stage
            and old_stage
            and new_stage.sequence is not None
            and old_stage.sequence is not None
        ):
            pending_tasks = self.instance.pending_required_tasks(old_stage)
            if pending_tasks.exists():
                task_titles = ", ".join(
                    pending_tasks.values_list("task_title", flat=True)
                )
                raise forms.ValidationError(
                    _(
                        "Complete the following required task(s) before "
                        "moving to the next stage: %(tasks)s"
                    )
                    % {"tasks": task_titles}
                )
        return cleaned_data


# ── Configure Onboarding stepper ─────────────────────────────────────────

# Shared allowlist for the Summernote rich-text fields below
# (roles_responsibilities, background_verification_notes) - stored as raw
# HTML and re-rendered by Summernote's own JS as live markup when the
# form reloads (not just displayed as escaped text), so unsanitized input
# is a stored-XSS vector. Mirrors the bleach.clean() pattern already used
# for HorillaMailTemplate.clean_body (base/forms.py), scoped down to what
# Summernote's default toolbar can actually produce for a plain notes
# field - no tables/divs, since this isn't an email layout.
_RICH_TEXT_ALLOWED_TAGS = [
    "p", "br", "b", "strong", "i", "em", "u", "s", "strike",
    "ul", "ol", "li", "a", "span", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6",
]
_RICH_TEXT_ALLOWED_ATTRIBUTES = {
    "a": ["href", "title", "target"],
    "span": ["style"],
    "p": ["style"],
}
_RICH_TEXT_ALLOWED_CSS_PROPERTIES = [
    "color", "background-color", "font-size", "font-weight",
    "text-align", "text-decoration",
]


def _sanitize_rich_text(value):
    if not value:
        return value
    return bleach.clean(
        value,
        tags=_RICH_TEXT_ALLOWED_TAGS,
        attributes=_RICH_TEXT_ALLOWED_ATTRIBUTES,
        css_sanitizer=CSSSanitizer(allowed_css_properties=_RICH_TEXT_ALLOWED_CSS_PROPERTIES),
        strip=True,
    )


class WelcomeMessageForm(HorillaModelForm):
    """
    Offer Letter tab (part of the "Offer, Hiring & Closure" step) - just
    the welcome note. Offer status/document is entirely LOI-driven now
    (recruitment/loi.py) - no separate offer letter dropdown or upload
    here.
    """

    class Meta:
        model = OnboardingCandidateDetail
        fields = ["welcome_message"]
        widgets = {
            "welcome_message": forms.Textarea(
                attrs={"rows": 6, "placeholder": _("Write a welcome note...")}
            ),
        }


class RolesResponsibilityForm(HorillaModelForm):
    """
    Roles & Responsibility step - a single rich-text field so HR can format
    (bold, alignment, lists, ...) the same way already used across the app.
    """

    class Meta:
        model = OnboardingCandidateDetail
        fields = ["roles_responsibilities"]
        widgets = {
            "roles_responsibilities": forms.Textarea(
                attrs={"data-summernote": "", "rows": 8}
            ),
        }
        labels = {
            "roles_responsibilities": _("Roles & Responsibilities"),
        }

    def clean_roles_responsibilities(self):
        return _sanitize_rich_text(self.cleaned_data.get("roles_responsibilities", ""))


def _rich_text_or_blank(value):
    """Sanitized rich text; an emptied editor still posts markup ("<p><br></p>"), which counts as blank."""
    value = _sanitize_rich_text(value) or ""
    text = html.unescape(strip_tags(value)).replace("\u200b", "").replace("\ufeff", "")
    return value if text.strip() else ""


class DosDontsForm(HorillaModelForm):
    """
    Do's & Don'ts step - optional. The candidate's onboarding portal shows (and asks them to
    acknowledge) whichever of the two is filled in; with both empty it has no such step.
    """

    class Meta:
        model = OnboardingCandidateDetail
        fields = ["dos", "donts"]
        widgets = {
            "dos": forms.Textarea(attrs={"data-summernote": "", "rows": 8}),
            "donts": forms.Textarea(attrs={"data-summernote": "", "rows": 8}),
        }

    def clean_dos(self):
        return _rich_text_or_blank(self.cleaned_data.get("dos"))

    def clean_donts(self):
        return _rich_text_or_blank(self.cleaned_data.get("donts"))


class BackgroundVerificationForm(HorillaModelForm):
    """
    Background Verification tab (part of the "Offer, Hiring & Closure"
    step) - free-text rich notes, same pattern as RolesResponsibilityForm.
    Its tab panel sits outside the step's <form> in the template (the
    Document Verification tab in between has its own nested forms, and
    forms can't nest), so the widget carries a `form` attribute pointing
    back at that form's id - the standard HTML5 way for a field to submit
    with a form it isn't a DOM descendant of.
    """

    class Meta:
        model = OnboardingCandidateDetail
        fields = ["background_verification_notes"]
        widgets = {
            "background_verification_notes": forms.Textarea(
                attrs={
                    "data-summernote": "",
                    "rows": 8,
                    "form": "offerHiringClosureForm",
                }
            ),
        }
        labels = {
            "background_verification_notes": _("Background Verification Notes"),
        }

    def clean_background_verification_notes(self):
        return _sanitize_rich_text(self.cleaned_data.get("background_verification_notes", ""))


class _DependentSelect(forms.Select):
    """
    A select whose options carry ``data-parent="<id>"`` (the department of a job
    position, the job position of a job role), so the page can show only the options
    that belong to what was chosen above them.
    """

    def __init__(self, parent_of=None, attrs=None, choices=()):
        super().__init__(attrs, choices)
        self.parent_of = parent_of or {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        parent = self.parent_of.get(str(value))
        if parent is not None:
            option["attrs"]["data-parent"] = str(parent)
        return option


def _dependent_choice_field(rows, label, parent_index=2):
    """``rows`` are (id, name, parent_id) tuples; returns a field using _DependentSelect."""
    rows = list(rows)
    choices = [("", _("---Choose %(label)s---") % {"label": label})] + [
        (row[0], row[1]) for row in rows
    ]
    return forms.ChoiceField(
        choices=choices,
        required=False,
        label=label,
        widget=_DependentSelect(
            parent_of={str(row[0]): row[parent_index] for row in rows},
            attrs={"class": "oh-select oh-select-2"},
        ),
    )


def _choice_field(queryset, label_field, label, required=False):
    """
    Builds a plain ChoiceField off a "settings" queryset, matching the
    "---Choose X---" empty-option convention used across the app (see
    employee.forms.EmployeeWorkInformationForm).
    """
    choices = [("", _("---Choose %(label)s---") % {"label": label})] + list(
        queryset.values_list("id", label_field)
    )
    return forms.ChoiceField(
        choices=choices,
        required=required,
        label=label,
        widget=forms.Select(attrs={"class": "oh-select oh-select-2"}),
    )


class OnboardingDetailsForm(HorillaForm):
    """
    Step 2 - Onboarding Details. Spans two models (existing fields on
    Candidate + the new OnboardingCandidateDetail), so this is a plain Form;
    the view is responsible for writing each field to the right place.
    """

    job_position_id = forms.ChoiceField(
        label=_("Job Position"),
        required=False,
        widget=forms.Select(attrs={"class": "oh-select oh-select-2"}),
    )
    department_id = forms.ChoiceField(label=_("Department"), required=False)
    job_role_id = forms.ChoiceField(label=_("Job Role"), required=False)
    reporting_manager_id = forms.ChoiceField(
        label=_("Reporting Manager"), required=False
    )
    shift_id = forms.ChoiceField(label=_("Shift"), required=False)
    work_type_id = forms.ChoiceField(label=_("Work Type"), required=False)
    employee_type_id = forms.ChoiceField(label=_("Employee Type"), required=False)
    date_of_joining = forms.DateField(
        required=False,
        label=_("Date of joining"),
        widget=forms.DateInput(attrs={"type": "date", "class": "oh-input w-100"}),
    )
    probation_end = forms.DateField(
        required=False,
        label=_("Probation end"),
        widget=forms.DateInput(attrs={"type": "date", "class": "oh-input w-100"}),
    )
    buddy_id = forms.ChoiceField(label=_("Buddy"), required=False)

    def __init__(self, *args, exclude_employee_id=None, candidate=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Only the positions this candidate's recruitment is open for can be saved
        # (Candidate.save() rejects any other), so only those are offered. A
        # recruitment with none listed offers every active position.
        positions = JobPosition.objects.filter(is_active=True)
        recruitment = getattr(candidate, "recruitment_id", None)
        if recruitment is not None:
            open_ids = list(recruitment.open_positions.values_list("id", flat=True))
            if open_ids:
                positions = positions.filter(id__in=open_ids)
        self.allowed_position_ids = set(positions.values_list("id", flat=True))
        self.fields["job_position_id"] = _dependent_choice_field(
            positions.values_list("id", "job_position", "department_id"), _("Job Position")
        )
        self.fields["department_id"] = _choice_field(
            Department.objects.filter(
                is_active=True, id__in=positions.values_list("department_id", flat=True)
            ),
            "department",
            _("Department"),
        )
        self.fields["job_role_id"] = _dependent_choice_field(
            JobRole.objects.filter(
                is_active=True, job_position_id__in=positions.values_list("id", flat=True)
            ).values_list("id", "job_role", "job_position_id"),
            _("Job Role"),
        )
        employees = Employee.objects.filter(is_active=True)
        if exclude_employee_id:
            employees = employees.exclude(pk=exclude_employee_id)
        employee_choices = [("", _("---Choose Employee---"))] + [
            (emp.pk, emp.get_full_name()) for emp in employees
        ]
        self.fields["reporting_manager_id"] = forms.ChoiceField(
            choices=[("", _("---Choose Reporting Manager---"))] + employee_choices[1:],
            required=False,
            label=_("Reporting Manager"),
            widget=forms.Select(attrs={"class": "oh-select oh-select-2"}),
        )
        self.fields["buddy_id"] = forms.ChoiceField(
            choices=[("", _("---Choose Buddy---"))] + employee_choices[1:],
            required=False,
            label=_("Buddy"),
            widget=forms.Select(attrs={"class": "oh-select oh-select-2"}),
        )
        self.fields["shift_id"] = _choice_field(
            EmployeeShift.objects.filter(is_active=True), "employee_shift", _("Shift")
        )
        self.fields["work_type_id"] = _choice_field(
            WorkType.objects.filter(is_active=True), "work_type", _("Work Type")
        )
        self.fields["employee_type_id"] = _choice_field(
            EmployeeType.objects.filter(is_active=True),
            "employee_type",
            _("Employee Type"),
        )

    def clean(self):
        """The three job-profile choices must agree with each other."""
        cleaned = super().clean()
        department_id = cleaned.get("department_id")
        position_id = cleaned.get("job_position_id")
        role_id = cleaned.get("job_role_id")
        if position_id:
            position = JobPosition.objects.filter(pk=position_id).first()
            if position is None or int(position_id) not in self.allowed_position_ids:
                self.add_error(
                    "job_position_id",
                    _("Choose a job position that is open for this recruitment."),
                )
            elif department_id and str(position.department_id_id) != str(department_id):
                self.add_error(
                    "job_position_id",
                    _("This job position does not belong to the chosen department."),
                )
        if role_id:
            role = JobRole.objects.filter(pk=role_id).first()
            if role is None or (position_id and str(role.job_position_id_id) != str(position_id)):
                self.add_error(
                    "job_role_id",
                    _("This job role does not belong to the chosen job position."),
                )
        return cleaned


class TaskTemplateForm(HorillaModelForm):
    """
    Task Group header - the tasks within it are managed via
    TaskTemplateTaskFormSet on the same page. `phase` decides which
    checklist step (Pre-Joining/Post-Joining/Employee Checklist) offers
    this group for selection in the Configure Onboarding stepper.
    `default_assignee_id`/`default_due_offset` pre-fill (but don't lock)
    each task's assignee/due date once the group is picked there.
    """

    class Meta:
        model = TaskTemplate
        fields = ["title", "phase", "default_assignee_id", "default_due_offset"]
        widgets = {
            "phase": forms.Select(attrs={"class": "oh-select oh-select-2 w-100"}),
            "default_assignee_id": forms.Select(attrs={"class": "oh-select oh-select-2 w-100"}),
            "default_due_offset": forms.NumberInput(
                attrs={
                    "class": "oh-input w-100",
                    "min": 0,
                    "placeholder": _("e.g. 2"),
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Exit (offboarding) groups are built under Settings > Offboarding.
        self.fields["phase"].choices = PHASE_CHOICES
        self.fields["default_assignee_id"].queryset = Employee.objects.filter(is_active=True)
        self.fields["default_assignee_id"].required = False
        self.fields["default_due_offset"].required = False


class TaskTemplateTaskForm(forms.ModelForm):
    """
    The formset's trailing "extra" row is always present in the DOM, and
    the drag-reorder script (which stamps a fresh `sequence` number into
    every row, including that empty one) makes an untouched row look
    "changed" to the formset - which would otherwise force its Title to
    be required just to save an edit that didn't add a new task. Only
    `title`/`description` are actual user-entered content, so those are
    what decide whether the row counts as having data at all.
    """

    class Meta:
        model = TaskTemplateTask
        fields = ["title", "description", "sequence"]

    def has_changed(self):
        title = (self["title"].value() or "").strip()
        description = (self["description"].value() or "").strip()
        return bool(title or description)


TASK_TEMPLATE_TASK_WIDGETS = {
    "title": forms.TextInput(
        attrs={"class": "oh-input w-100", "placeholder": _("Task title")}
    ),
    "description": forms.Textarea(
        attrs={
            "class": "oh-input w-100 oh-autogrow",
            "placeholder": _("Description (optional)"),
            "rows": 1,
        }
    ),
    "sequence": forms.HiddenInput(attrs={"class": "task-sequence-input"}),
}

TaskTemplateTaskFormSet = forms.inlineformset_factory(
    TaskTemplate,
    TaskTemplateTask,
    form=TaskTemplateTaskForm,
    fields=["title", "description", "sequence"],
    widgets=TASK_TEMPLATE_TASK_WIDGETS,
    extra=1,
    can_delete=False,
)


def build_duplicate_task_formset(extra):
    """
    Duplicating a Task Group needs one pre-filled extra row per source
    task (plus one trailing blank row to add more) - inlineformset_factory
    bakes `extra` in as a class attribute, so a fresh class is built per
    duplicate request instead of mutating the shared TaskTemplateTaskFormSet.
    """
    return forms.inlineformset_factory(
        TaskTemplate,
        TaskTemplateTask,
        form=TaskTemplateTaskForm,
        fields=["title", "description", "sequence"],
        widgets=TASK_TEMPLATE_TASK_WIDGETS,
        extra=extra,
        can_delete=False,
    )


class ChecklistTemplateSelectForm(HorillaForm):
    """
    Shared by the Pre-Joining, Post-Joining, and Employee Checklist steps -
    picking template(s) here drives which TaskTemplateTask rows get shown
    for assignment. Only offers Task Groups whose own `phase` matches the
    step it's rendered under.
    """

    templates = forms.ModelMultipleChoiceField(
        queryset=TaskTemplate.objects.exclude(phase="offboarding"),
        label=_("Task Groups"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, phase=None, **kwargs):
        super().__init__(*args, **kwargs)
        if phase:
            self.fields["templates"].queryset = TaskTemplate.objects.filter(phase=phase)


class OnboardingDocumentRequestForm(HorillaForm):
    """
    Document Verification step - creates a CandidateDocumentRequest scoped
    to one candidate (candidate_id is set by the view, not shown here).
    """

    title = forms.CharField(
        label=_("Document Title"),
        widget=forms.TextInput(attrs={"class": "oh-input w-100", "required": "required"}),
    )
    format = forms.ChoiceField(
        choices=FORMATS,
        initial="any",
        label=_("Accepted Format"),
        widget=forms.Select(attrs={"class": "oh-select oh-select-2", "required": "required"}),
    )
    max_size = forms.IntegerField(
        required=False,
        min_value=1,
        label=_("Max Size (MB)"),
        widget=forms.NumberInput(attrs={"class": "oh-input w-100"}),
    )
    is_mandatory = forms.BooleanField(
        required=False,
        label=_("Mandatory"),
        widget=forms.CheckboxInput(attrs={"class": "oh-switch__checkbox"}),
    )
    description = forms.CharField(
        required=False,
        label=_("Description"),
        widget=forms.Textarea(attrs={"rows": 2, "class": "oh-input w-100"}),
    )
