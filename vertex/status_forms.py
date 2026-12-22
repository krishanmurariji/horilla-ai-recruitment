"""
vertex/status_forms.py

Status update forms by department.

A person fills in the form of their department (Ariel HR work information). A department without a form of its own
uses the default form: HR's saved default, or the built-in one, which asks what every status update asked before
these forms existed. When HR opens a department that has no form yet, the editor starts from the default form.

Project, date, hours and status are not questions: they are on every form, because the reports, the dashboard and
the 24-hour check read them.

The six built-in questions answer into the update's own columns (``key``), so the business summary, the internal
note and the lists keep working whatever a department's form looks like. HR may rename them, reorder them, make
them optional or required, or leave them out; "Work completed" stays on every form (lists, search and the project
overview show it). Questions HR adds keep their answers in ``StatusUpdateAnswer`` only.
"""

from collections import namedtuple
from decimal import Decimal, InvalidOperation

from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _

from vertex.models import StatusFormTemplate, StatusQuestionType

Question = namedtuple("Question", "key label type required help_text options internal")

SHORT_TEXT, LONG_TEXT = StatusQuestionType.SHORT_TEXT, StatusQuestionType.LONG_TEXT
NUMBER, YES_NO, CHOICE, DATE = StatusQuestionType.NUMBER, StatusQuestionType.YES_NO, StatusQuestionType.CHOICE, StatusQuestionType.DATE
TYPES = [value for value, _label in StatusQuestionType.choices]

HEADLINE = "work_completed"  # always on the form and always required
CLIENT_SUMMARY = "client_shareable_summary"
INTERNAL_NOTE = "internal_note"

MAX_QUESTIONS = 30
MAX_LABEL = 200
MAX_HELP = 300
MAX_OPTIONS = 50
MAX_OPTION = 100
SHORT_LIMIT = 255
LONG_LIMIT = 4000
# the built-in columns with a smaller limit of their own
COLUMN_LIMITS = {HEADLINE: 4000, CLIENT_SUMMARY: 2000}


def _q(key, label, required=False, help_text="", internal=False):
    return Question(key, label, LONG_TEXT, required, help_text, (), internal)


# the form every status update had before department forms: the default until HR saves another
BUILT_IN = [
    _q(HEADLINE, _("Work completed"), required=True),
    _q("next_planned_work", _("Next planned work")),
    _q("blockers", _("Blockers")),
    _q("dependencies", _("Dependencies")),
    _q(CLIENT_SUMMARY, _("Client-shareable summary"), help_text=_("The only part rolled into the business summary.")),
    _q(INTERNAL_NOTE, _("Internal note"), help_text=_("Never shown to business people."), internal=True),
]
BUILT_IN_KEYS = [q.key for q in BUILT_IN]


def built_in(key):
    for question in BUILT_IN:
        if question.key == key:
            return question
    return None


def fixed_internal(key):
    """A built-in question's visibility is part of what it is: the internal note is internal, the others are not."""
    return key == INTERNAL_NOTE


# ------------------------------------------------------------------ which form


def department_of(employee):
    return employee.get_department() if employee is not None else None


def saved_template(department):
    """HR's saved form for ``department`` (a Department, an id or None for the default form), or None."""
    department_id = getattr(department, "pk", department)
    return (
        StatusFormTemplate.objects.filter(department_id=department_id)
        .select_related("department", "updated_by").prefetch_related("questions").first()
    )


def questions_of(template):
    return [
        Question(q.key, q.label, q.question_type, q.required, q.help_text, tuple(split_options(q.options)), q.internal)
        for q in template.questions.all()
    ]


def default_form():
    """The default form: HR's saved default if there is one, else the built-in form."""
    template = saved_template(None)
    if template is not None:
        return {"questions": questions_of(template), "source": "default", "template": template}
    return {"questions": list(BUILT_IN), "source": "built_in", "template": None}


def resolve(department):
    """
    The form people of ``department`` fill in: the department's own form, else the default form. ``source`` says
    which ("department", "default" or "built_in").
    """
    if department is not None:
        template = saved_template(department)
        if template is not None:
            return {"questions": questions_of(template), "source": "department", "template": template}
    return default_form()


def form_for(employee):
    return resolve(department_of(employee))


# ------------------------------------------------------------------ answers


def split_options(text):
    """The options of a choice question, one per line, without blanks or repeats."""
    seen, out = set(), []
    for line in (text or "").splitlines():
        option = line.strip()
        if option and option.lower() not in seen:
            seen.add(option.lower())
            out.append(option)
    return out


def to_text(question_type, value):
    """A cleaned form value as the text an answer keeps."""
    if value is None:
        return ""
    if question_type == DATE:
        return value.isoformat()
    if question_type == NUMBER:
        return format(value.normalize(), "f") if isinstance(value, Decimal) else str(value)
    return str(value).strip()


def display_value(question_type, value):
    """How a stored answer reads on a page."""
    value = value or ""
    if not value:
        return ""
    if question_type == YES_NO:
        return {"yes": _("Yes"), "no": _("No")}.get(value, value)
    if question_type == DATE:
        day = parse_date(value)
        return day.strftime("%d %b %Y") if day else value
    if question_type == NUMBER:
        try:
            return format(Decimal(value).normalize(), "f")
        except InvalidOperation:
            return value
    return value


def store_answers(update, questions, values):
    """
    Keep the questions the update was submitted with and their answers. ``values`` is aligned with ``questions``
    (already turned into text by ``to_text``). The built-in answers are in the update's columns as well.
    """
    from vertex.models import StatusUpdateAnswer

    update.answers.all().delete()
    for position, (question, value) in enumerate(zip(questions, values)):
        StatusUpdateAnswer.objects.create(  # one by one so the audit trail sees them
            update=update, key=question.key, label=question.label, question_type=question.type,
            internal=question.internal, position=position, value=value or "",
        )
