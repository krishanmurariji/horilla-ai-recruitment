"""
methods.py

This module is used to write methods related to the history
"""

from django.core.exceptions import ObjectDoesNotExist
from django.core.paginator import Paginator
from django.db import models
from django.shortcuts import render
from django.templatetags.static import static
from django.utils.translation import gettext as _
from simple_history.models import ModelChange, ModelDelta

from horilla.decorators import apply_decorators
from horilla.http.response import HorillaRedirect


class Bot:
    def __init__(self) -> None:
        self.__str__()

    def __str__(self) -> str:
        return "Ariel Bot"

    def get_avatar(self):
        return "https://ui-avatars.com/api/?name=Ariel+Bot&background=random"


class HistoryUser:
    """
    Who saved a change, when that user has no employee profile: shown by
    their full name, else their username, wherever an employee's name and
    avatar would show. (Bot is for a change saved with no user at all.)
    """

    def __init__(self, user):
        self.user = user

    def get_full_name(self):
        return (self.user.get_full_name() or "").strip() or self.user.get_username()

    def get_avatar(self):
        return static("images/ui/default_avatar.jpg")

    def __str__(self):
        return self.get_full_name()


def history_updated_by(history_record):
    """
    Who saved a history record: the user's employee profile, a HistoryUser
    for a user without one, or Bot when no user was recorded (a change made
    outside a request, or by a user since deleted).
    """
    try:
        user = history_record.history_user
    except ObjectDoesNotExist:
        user = None
    if user is None:
        return Bot()
    try:
        return user.employee_get
    except ObjectDoesNotExist:
        return HistoryUser(user)


def history_delta(newer, older):
    """
    What changed between two history records of an object: its editable
    fields, which is all simple_history compares, plus the read-only fields
    its model lists in `history_also_compare` (a candidate's hired date, set
    only through the pipeline's Bulk Update, for one).
    """
    delta = newer.diff_against(older)
    also_compare = getattr(newer.instance_type, "history_also_compare", ())
    extra = [
        ModelChange(name, getattr(older, name), getattr(newer, name))
        for name in also_compare
        if getattr(older, name) != getattr(newer, name)
    ]
    if not extra:
        return delta
    changes = sorted([*delta.changes, *extra], key=lambda change: change.field)
    return ModelDelta(changes, [change.field for change in changes], older, newer)


def _check_and_delete(entry1, entry2, dry_run=False):
    delta = history_delta(entry1, entry2)
    if not delta.changed_fields:
        if not dry_run:
            entry1.delete()
        return 1
    return 0


def remove_duplicate_history(instance):
    """
    This method is used to remove duplicate entries
    """
    o_qs = instance.history_set.all()
    entries_deleted = 0
    # ordering is ('-history_date', '-history_id') so this is ok
    f1 = o_qs.first()
    if not f1:
        return
    for f2 in o_qs[1:]:
        entries_deleted += _check_and_delete(
            f1,
            f2,
        )
        f1 = f2


def get_field_label(model_class, field_name):
    # Check if the field exists in the model class
    if hasattr(model_class, field_name):
        field = model_class._meta.get_field(field_name)
        return field.verbose_name.capitalize()
    # Return None if the field does not exist
    return None


def filter_history(histories, track_fields):
    filtered_histories = []
    for history in histories:
        changes = history.get("changes", [])
        filtered_changes = [
            change for change in changes if change.get("field_name", "") in track_fields
        ]
        if filtered_changes:
            history["changes"] = filtered_changes
            filtered_histories.append(history)
    histories = filtered_histories
    return histories


def get_diff(instance):
    """
    This method is used to find the differences in the history
    """
    remove_duplicate_history(instance)
    history = instance.history_set.all()
    history_list = list(history)
    pairs = [
        [history_list[i], history_list[i + 1]] for i in range(len(history_list) - 1)
    ]
    delta_changes = []
    create_history = history.filter(history_type="+").first()
    for pair in pairs:
        delta = history_delta(pair[0], pair[1])
        diffs = []
        class_name = pair[0].instance.__class__
        for change in delta.changes:
            old = change.old
            new = change.new
            field = instance._meta.get_field(change.field)
            is_fk = False
            if (
                isinstance(field, models.fields.CharField)
                and field.choices
                and old
                and new
            ):
                choices = dict(field.choices)
                old = choices[old]
                new = choices[new]
            if isinstance(field, models.ForeignKey):
                is_fk = True
                # old = getattr(pair[0], change.field)
                # new = getattr(pair[1], change.field)
            diffs.append(
                {
                    "field": get_field_label(class_name, change.field),
                    "field_name": change.field,
                    "is_fk": is_fk,
                    "old": old,
                    "new": new,
                }
            )
        updated_by = history_updated_by(pair[0])
        delta_changes.append(
            {
                "type": "Changes",
                "pair": pair,
                "changes": diffs,
                "updated_by": updated_by,
            }
        )
    if create_history:
        updated_by = history_updated_by(create_history)
        delta_changes.append(
            {
                "type": f"{create_history.instance.__class__._meta.verbose_name.capitalize()} created",
                "pair": (create_history, create_history),
                "updated_by": updated_by,
            }
        )
    if instance._meta.model_name == "employeeworkinformation":
        from .models import HistoryTrackingFields

        history_tracking_instance = HistoryTrackingFields.objects.first()
        if history_tracking_instance and history_tracking_instance.tracking_fields:
            track_fields = history_tracking_instance.tracking_fields["tracking_fields"]
            if track_fields:
                delta_changes = filter_history(delta_changes, track_fields)
    return delta_changes


def history_tracking(request, obj_id, **kwargs):
    model = kwargs.get("model")
    decorator_strings = kwargs.get("decorators", [])

    @apply_decorators(decorator_strings)
    def _history_tracking(request, obj_id, model):
        instance = model.objects.filter(pk=obj_id).first()
        if not instance:
            return HorillaRedirect(request, message=_("Object not found"))
        histories = instance.horilla_history.all()
        page_number = request.GET.get("page", 1)
        paginator = Paginator(histories, 4)
        page_obj = paginator.get_page(page_number)
        context = {
            "histories": page_obj,
            "model_name": model,
        }
        return render(
            request,
            "horilla_audit/history_tracking.html",
            context,
        )

    return _history_tracking(request, obj_id, model)
