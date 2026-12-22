"""
vertex/views_status_forms.py

Settings > Vertex > Status Update Forms: HR gives a department a status update form of its own, or edits the default
form that every other department fills in. How a form is picked and kept is in vertex/status_forms.py.

* see the page                          view_statusformtemplate
* save a form for the first time        add_statusformtemplate    (a department, or the default form)
* save changes to a saved form          change_statusformtemplate
* remove a department's form / go back to the built-in default   delete_statusformtemplate
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from vertex import access
from vertex import status_forms as sf

DEFAULT = "default"


def _clean(text):
    """Text from a form with the NUL character removed: the database refuses it."""
    return (text or "").replace(chr(0), "")


def _departments():
    from base.models import Department

    return list(Department.objects.order_by("department"))  # the selected company's departments


def _chosen(request, departments):
    """The department being edited, or None for the default form. An unknown department is a 404, never the default."""
    raw = (request.POST.get("department") or request.GET.get("department") or DEFAULT).strip()
    if raw == DEFAULT:
        return None
    try:
        wanted = int(raw)
    except ValueError:
        raise Http404
    for department in departments:
        if department.pk == wanted:
            return department
    raise Http404


def _row_indexes(post):
    indexes = set()
    for name in post:
        prefix, _sep, number = name.partition("_")
        if prefix == "label" and number.isdigit():
            indexes.add(int(number))
    return sorted(indexes)[: sf.MAX_QUESTIONS * 4]


def questions_from_post(post):
    """(questions, errors) from the editor rows, in the order they were sent. A new row with no question is ignored."""
    questions, errors, labels, keys = [], [], set(), set()
    for i in _row_indexes(post):
        key = (post.get(f"key_{i}") or "").strip()
        if key not in sf.BUILT_IN_KEYS:
            key = ""
        if key and key in keys:
            continue
        label = _clean(post.get(f"label_{i}")).strip()
        if not label:
            if not key:
                continue
            label = str(sf.built_in(key).label)
        if len(label) > sf.MAX_LABEL:
            errors.append(_("A question can be at most %(n)s characters.") % {"n": sf.MAX_LABEL})
        if label.lower() in labels:
            errors.append(_("'%(label)s' is asked twice.") % {"label": label})
        labels.add(label.lower())
        if key:
            keys.add(key)
            question_type = sf.LONG_TEXT
            internal = sf.fixed_internal(key)
        else:
            question_type = post.get(f"type_{i}")
            if question_type not in sf.TYPES:
                question_type = sf.LONG_TEXT
            internal = bool(post.get(f"internal_{i}"))
        required = key == sf.HEADLINE or bool(post.get(f"required_{i}"))
        help_text = _clean(post.get(f"help_{i}")).strip()
        if len(help_text) > sf.MAX_HELP:
            errors.append(_("The hint of '%(label)s' can be at most %(n)s characters.") % {"label": label, "n": sf.MAX_HELP})
        options = []
        if question_type == sf.CHOICE:
            options = sf.split_options(_clean(post.get(f"options_{i}")))
            if len(options) < 2:
                errors.append(_("'%(label)s' needs at least two options, one per line.") % {"label": label})
            elif len(options) > sf.MAX_OPTIONS:
                errors.append(_("'%(label)s' can have at most %(n)s options.") % {"label": label, "n": sf.MAX_OPTIONS})
            if any(len(option) > sf.MAX_OPTION for option in options):
                errors.append(_("An option of '%(label)s' is longer than %(n)s characters.") % {"label": label, "n": sf.MAX_OPTION})
        questions.append(sf.Question(key, label, question_type, required, help_text, tuple(options), internal))
    if sf.HEADLINE not in keys:
        errors.append(_(
            "'Work completed' must stay on the form (you can rename it): the lists, the search and the project "
            "overview show it."
        ))
    if len(questions) > sf.MAX_QUESTIONS:
        errors.append(_("A form can have at most %(n)s questions.") % {"n": sf.MAX_QUESTIONS})
    return questions, errors


def _save(department, questions, user):
    from vertex.models import StatusFormQuestion, StatusFormTemplate

    with transaction.atomic():
        # ordered by id: the model's own ordering joins the (nullable) department, which a row lock refuses
        template = StatusFormTemplate.objects.select_for_update().filter(department=department).order_by("pk").first()
        if template is None:
            template = StatusFormTemplate(department=department)
        template.updated_by = access.employee_of(user)
        template.save()
        template.questions.all().delete()
        for position, question in enumerate(questions):
            StatusFormQuestion.objects.create(  # one by one so the audit trail sees them
                template=template, key=question.key, label=question.label, question_type=question.type,
                required=question.required, help_text=question.help_text, options="\n".join(question.options),
                internal=question.internal, position=position,
            )


def _back(request, department):
    return redirect(f"{request.path}?{urlencode({'department': department.pk if department else DEFAULT})}")


@login_required
@permission_required("vertex.view_statusformtemplate")
def status_forms_page(request):
    from vertex.models import StatusFormTemplate

    user = request.user
    departments = _departments()
    department = _chosen(request, departments)
    saved = sf.saved_template(department)
    can_save = user.has_perm("vertex.change_statusformtemplate" if saved else "vertex.add_statusformtemplate")
    can_reset = saved is not None and user.has_perm("vertex.delete_statusformtemplate")
    name = department.department if department else ""
    errors, posted = [], None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "reset":
            if not can_reset:
                return handle_no_permission(request)
            saved.delete()
            if department:
                messages.success(request, _("%(dept)s now uses the default form.") % {"dept": name})
            else:
                messages.success(request, _("The default form is the built-in form again."))
            return _back(request, department)
        if action == "save":
            if not can_save:
                return handle_no_permission(request)
            posted, errors = questions_from_post(request.POST)
            if not errors:
                _save(department, posted, user)
                if department:
                    messages.success(request, _("Saved the status update form of %(dept)s.") % {"dept": name})
                else:
                    messages.success(request, _("Saved the default status update form."))
                return _back(request, department)

    if posted is not None:
        questions = posted
    elif saved is not None:
        questions = sf.questions_of(saved)
    elif department is not None:
        questions = sf.default_form()["questions"]  # a department starts from the default form
    else:
        questions = list(sf.BUILT_IN)

    own_forms = set(StatusFormTemplate.objects.filter(department__isnull=False).values_list("department_id", flat=True))
    asked = {q.key for q in questions if q.key}
    labels = dict(sf.StatusQuestionType.choices)
    return render(
        request,
        "vertex/status_forms.html",
        {
            # the picker lists the departments in two groups, so no option needs a marker
            "custom_departments": [d for d in departments if d.pk in own_forms],
            "default_departments": [d for d in departments if d.pk not in own_forms],
            "department": department,
            "selected": department.pk if department else DEFAULT,
            "saved": saved,
            "default_saved": sf.saved_template(None) is not None,
            "can_edit": can_save,
            "can_reset": can_reset,
            "errors": errors,
            "questions": [
                {
                    "q": q,
                    "builtin": bool(q.key),
                    "headline": q.key == sf.HEADLINE,
                    "icon": TYPE_ICONS.get(q.type, "help-outline"),
                    "type_label": labels.get(q.type, ""),
                    "fixed_label": str(sf.built_in(q.key).label) if q.key else "",
                    "note": BUILT_IN_NOTES.get(q.key, ""),
                }
                for q in questions
            ],
            # every built-in question that may be left out can be put back; those on the form start hidden
            "addable_builtins": [
                {"q": q, "on_form": q.key in asked, "note": BUILT_IN_NOTES.get(q.key, "")}
                for q in sf.BUILT_IN if q.key != sf.HEADLINE
            ],
            "types": [(value, label, TYPE_ICONS[value], TYPE_HINTS[value]) for value, label in sf.StatusQuestionType.choices],
            "type_meta": {value: {"label": str(label), "icon": TYPE_ICONS[value]} for value, label in sf.StatusQuestionType.choices},
            "max_questions": sf.MAX_QUESTIONS,
        },
    )


TYPE_ICONS = {
    sf.SHORT_TEXT: "text-outline",
    sf.LONG_TEXT: "document-text-outline",
    sf.NUMBER: "calculator-outline",
    sf.YES_NO: "toggle-outline",
    sf.CHOICE: "list-outline",
    sf.DATE: "calendar-outline",
}
TYPE_HINTS = {
    sf.SHORT_TEXT: _("One line of text"),
    sf.LONG_TEXT: _("Several lines of text"),
    sf.NUMBER: _("A count, amount or score"),
    sf.YES_NO: _("Pick yes or no"),
    sf.CHOICE: _("Pick one option you list"),
    sf.DATE: _("Pick a day"),
}
# what the built-in questions do in the rest of Vertex, shown on their cards
BUILT_IN_NOTES = {
    sf.HEADLINE: _("Always on the form and always required: the lists, the search and the project overview show it."),
    "blockers": _("Shown in red on the project's Status tab."),
    sf.CLIENT_SUMMARY: _("The only answer business people see."),
    sf.INTERNAL_NOTE: _("Only HR and the project managers see it."),
}
