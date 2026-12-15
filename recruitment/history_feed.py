"""
recruitment/history_feed.py

Rows of the candidate History tab: one plain-language row per recorded
change, plus one for the record's creation. Each row says when it
happened, who made it, what type of change it was (the icon and the
filter) and what changed, e.g. 'Increased the current salary (per month)
from "25000.00" to "35000.00".' Built straight from the audit history,
without AI, so a change shows as soon as it is saved. Analyze / Re-analyze
has the AI say each sentence in simpler words (recruitment/
ai_history_summary.py); apply_wording() puts that wording on the rows.
"""

import datetime
import re
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import FieldDoesNotExist
from django.utils import dateformat, timezone

from horilla_audit.methods import get_diff
from recruitment.models import Candidate

# Type of change -> (filter label, ionicon, colour tone), in filter order.
KINDS = {
    "created": ("Record created", "document-text-outline", "green"),
    "stage": ("Stage and job", "swap-horizontal-outline", "teal"),
    "status": ("Hiring status", "checkmark-circle-outline", "green"),
    "edit": ("Profile details", "create-outline", "blue"),
    "contact": ("Contact details", "mail-outline", "violet"),
    "salary": ("Salary", "cash-outline", "amber"),
    "date": ("Dates", "calendar-outline", "pink"),
    "preference": ("Availability and experience", "settings-outline", "purple"),
    "file": ("Resume and photo", "cloud-upload-outline", "blue"),
}

FIELD_KINDS = {
    "stage_id": "stage",
    "recruitment_id": "stage",
    "job_position_id": "stage",
    "hired": "status",
    "canceled": "status",
    "start_onboard": "status",
    "converted": "status",
    "is_active": "status",
    "offer_letter_status": "status",
    "email": "contact",
    "mobile": "contact",
    "address": "contact",
    "city": "contact",
    "state": "contact",
    "country": "contact",
    "zip": "contact",
    "portfolio": "contact",
    "current_salary": "salary",
    "expected_salary": "salary",
    "is_salary_negotiable": "salary",
    "dob": "date",
    "joining_date": "date",
    "schedule_date": "date",
    "probation_end": "date",
    "hired_date": "date",
    "available_to_join_days": "preference",
    "experience_years": "preference",
    "experience_months": "preference",
    "reason_to_leave": "preference",
    "platform": "preference",
    "referral": "preference",
    "resume": "file",
    "profile": "file",
}

# Bookkeeping fields that change behind the scenes and mean nothing to a
# reader (pipeline order, denormalized AI values, who/when stamps).
HIDDEN_FIELDS = {
    "id",
    "sequence",
    "last_updated",
    "created_at",
    "created_by",
    "modified_by",
    "profile_thumbnail",
    "latest_ai_score",
    "has_better_job_suggestion",
    "stage_type_at_rejection",
    "converted_employee_id",
}

# Names that read better than the field's own label in a sentence.
FIELD_NAMES = {
    "about": "About section",
    "job_love": '"What I love about my job" answer',
    "hobbies_interests": "interests and hobbies",
    "mobile": "phone number",
    "zip": "zip code",
    "dob": "date of birth",
    "recruitment_id": "job",
    "job_position_id": "job position",
    "platform": "source",
    "available_to_join_days": "available to join (days)",
    "current_salary": "current salary (per month)",
    "experience_years": "experience (years)",
    "experience_months": "experience (months)",
}

# Yes/no fields with their own wording: (when turned on, when turned off).
FLAG_SENTENCES = {
    "hired": ("Marked the candidate as hired.", "Removed the hired mark."),
    "canceled": ("Cancelled the candidate.", "Reopened the cancelled candidate."),
    "start_onboard": ("Started onboarding.", "Stopped onboarding."),
    "converted": (
        "Converted the candidate to an employee.",
        "Undid the conversion to an employee.",
    ),
    "is_active": ("Restored the candidate.", "Archived the candidate."),
    "is_salary_negotiable": (
        "Marked the salary as open to negotiation.",
        "Marked the salary as not open to negotiation.",
    ),
}

# Linked records whose names carry a " - (job or department)" suffix.
SUFFIXED_FIELDS = {"stage_id", "job_position_id"}

# What a linked record is called once it has been deleted.
DELETED_NAMES = {
    "stage_id": "stage",
    "recruitment_id": "job",
    "job_position_id": "job position",
}

MAX_VALUE_LENGTH = 140


@dataclass
class HistoryRow:
    when: datetime.datetime
    who: str
    avatar: str
    is_bot: bool
    kind: str
    icon: str
    tone: str
    sentence: str
    # Identifies the row across page loads: its history record and field.
    key: str = ""
    # The values the sentence quotes, which a re-wording must keep.
    kept: tuple = ()
    # The AI's plain-language wording of the sentence, if there is one.
    plain: str = ""

    @property
    def text(self):
        """What the row says: the AI's plain wording, else the sentence."""
        return self.plain or self.sentence

    @property
    def search_text(self):
        # The date in the forms people type ("2026-12-14", "14 December
        # 2026", "Dec 14"); the tab's search also matches it as shown.
        when = self.when
        if timezone.is_aware(when):
            when = timezone.localtime(when)
        dates = dateformat.format(when, "Y-m-d | j F Y | F j, Y | M j | j M")
        return (
            f"{self.sentence} {self.plain} {self.who} {KINDS[self.kind][0]} {dates}"
        ).lower()


def _who(updated_by):
    """Name and avatar of whoever made the change; no user means Ariel Bot."""
    get_full_name = getattr(updated_by, "get_full_name", None)
    name = (get_full_name() if callable(get_full_name) else "") or ""
    name = name.strip()
    if not name or name == "Ariel Bot":
        return "Ariel Bot", "", True
    try:
        avatar = updated_by.get_avatar()
    except Exception:
        avatar = ""
    return name, avatar, False


def _field_name(field_name, label):
    if field_name in FIELD_NAMES:
        return FIELD_NAMES[field_name]
    # Lower-case the label for use mid-sentence, except "I" and acronyms.
    words = str(label).split()
    return " ".join(
        word if word == "I" or (len(word) > 1 and word.isupper()) else word.lower()
        for word in words
    )


class DeletedRecord:
    """
    A linked record (a stage, say) deleted since the change: only its id
    is left, which means nothing to a reader, so it reads "a deleted stage".
    """

    def __init__(self, field_name):
        self.field_name = field_name

    def __str__(self):
        what = DELETED_NAMES.get(self.field_name)
        if what is None:
            try:
                label = Candidate._meta.get_field(self.field_name).verbose_name
            except FieldDoesNotExist:
                label = "record"
            what = _field_name(self.field_name, label)
        return f"a deleted {what}"


def resolve_linked(record, field_name):
    """
    A linked record's current name, as the `fk_history` template filter
    gets it; a DeletedRecord if that record no longer exists.
    """
    try:
        return getattr(record, field_name)
    except Exception:
        if record.__dict__.get(f"{field_name}_id") is None:
            return None
        return DeletedRecord(field_name)


def _choice_label(field_name, value):
    try:
        field = Candidate._meta.get_field(field_name)
    except FieldDoesNotExist:
        return value
    if field.choices and value not in (None, ""):
        return dict(field.choices).get(value, value)
    return value


def _display(value, field_name=""):
    """The value as a reader should see it: no None, True/False or job suffix."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, datetime.date):
        return value.isoformat()
    text = str(value).strip()
    if text in ("None", ""):
        return ""
    if text in ("True", "False"):
        return "Yes" if text == "True" else "No"
    if field_name in SUFFIXED_FIELDS:
        text = re.sub(r"\s*-\s*\(.*\)\s*$", "", text).strip()
    text = " ".join(text.split())
    if len(text) > MAX_VALUE_LENGTH:
        text = text[: MAX_VALUE_LENGTH - 1].rstrip() + "…"
    return text


def _as_number(value):
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _is_flag(old, new):
    values = {str(old), str(new)}
    return values <= {"True", "False", "None", ""} and bool(values & {"True", "False"})


def _quote(value, text):
    """The value in quotes, except a deleted record, which reads as words."""
    return text if isinstance(value, DeletedRecord) else f'"{text}"'


def change_sentence(field_name, label, old, new):
    """One plain sentence, verb first, for one changed field."""
    old_text, new_text = _display(old, field_name), _display(new, field_name)
    old_quoted, new_quoted = _quote(old, old_text), _quote(new, new_text)
    name = _field_name(field_name, label)

    if field_name == "stage_id":
        if old_text and new_text:
            return f"Moved the candidate from {old_quoted} to {new_quoted}."
        return f"Moved the candidate to {new_quoted}."
    if field_name in ("resume", "profile"):
        what = "resume" if field_name == "resume" else "profile photo"
        if not new_text:
            return f"Removed the {what}."
        return (
            "Uploaded a new resume."
            if field_name == "resume"
            else ("Updated the profile photo.")
        )
    if _is_flag(old, new):
        turned_on = str(new) == "True"
        on, off = FLAG_SENTENCES.get(
            field_name, (f'Turned on "{name}".', f'Turned off "{name}".')
        )
        return on if turned_on else off

    kind = FIELD_KINDS.get(field_name, "edit")
    is_text = kind in ("edit", "contact") or field_name == "reason_to_leave"
    verb = "Updated" if is_text else "Changed"
    if not old_text:
        return f"Set the {name} to {new_quoted}."
    if not new_text:
        return f"{verb} the {name} from {old_quoted} to an empty value."
    if kind == "salary":
        old_number, new_number = _as_number(old), _as_number(new)
        if old_number is not None and new_number is not None:
            if new_number > old_number:
                verb = "Increased"
            elif new_number < old_number:
                verb = "Decreased"
    return f"{verb} the {name} from {old_quoted} to {new_quoted}."


def _kept_values(field_name, old, new):
    """
    The values change_sentence() quotes for this change, as it shows them:
    the AI's wording must name them too. Flags and files quote no value,
    and a deleted record reads as words the AI may put its own way.
    """
    if field_name in ("resume", "profile") or _is_flag(old, new):
        return ()
    return tuple(
        text
        for value in (old, new)
        if not isinstance(value, DeletedRecord)
        and (text := _display(value, field_name))
    )


def _row(when, who, kind, sentence, key, icon=None, tone=None, kept=()):
    name, avatar, is_bot = who
    label, default_icon, default_tone = KINDS[kind]
    return HistoryRow(
        when=when,
        who=name,
        avatar=avatar,
        is_bot=is_bot,
        kind=kind,
        icon=icon or default_icon,
        tone=tone or default_tone,
        sentence=sentence,
        key=key,
        kept=kept,
    )


def history_rows(candidate):
    """Every recorded event for the candidate, oldest first, one row per change."""
    rows = []
    # get_diff lists saves newest first, with the creation last.
    for entry in reversed(get_diff(candidate)):
        newer, older = entry["pair"]
        who = _who(entry.get("updated_by"))
        if entry["type"] != "Changes":
            rows.append(
                _row(
                    newer.history_date,
                    who,
                    "created",
                    f"Created the candidate record for {candidate.name}.",
                    f"{newer.history_id}-created",
                )
            )
            continue
        for change in entry.get("changes", []):
            field_name = change.get("field_name", "")
            if field_name in HIDDEN_FIELDS:
                continue
            if change.get("is_fk"):
                old = resolve_linked(older, field_name)
                new = resolve_linked(newer, field_name)
            else:
                old = _choice_label(field_name, change.get("old"))
                new = _choice_label(field_name, change.get("new"))
            kind = FIELD_KINDS.get(field_name, "edit")
            icon = tone = None
            if field_name == "canceled" and str(new) == "True":
                icon, tone = "close-circle-outline", "red"
            elif field_name == "is_active":
                icon = "archive-outline" if str(new) == "False" else "refresh-outline"
            elif kind == "status" and str(new) == "False":
                icon, tone = "arrow-undo-outline", "amber"
            rows.append(
                _row(
                    newer.history_date,
                    who,
                    kind,
                    change_sentence(
                        field_name, change.get("field", field_name), old, new
                    ),
                    f"{newer.history_id}-{field_name}",
                    icon,
                    tone,
                    _kept_values(field_name, old, new),
                )
            )
    return rows


def apply_wording(rows, wording):
    """
    Puts the AI's plain-language wording (sentence -> plain sentence, from
    the latest rewording that worked) on the rows; a row it does not cover,
    such as a change made since, or whose sentence maps to itself (the AI's
    wording was not used), keeps its own sentence.
    """
    wording = wording or {}
    for row in rows:
        plain = wording.get(row.sentence, "")
        row.plain = plain if plain != row.sentence else ""
    return rows


def filter_options(rows):
    """The types of change and the people in these rows, for the Filter menu."""
    kinds = [
        {"key": key, "label": label, "count": sum(r.kind == key for r in rows)}
        for key, (label, _icon, _tone) in KINDS.items()
        if any(r.kind == key for r in rows)
    ]
    people = []
    for row in rows:
        if row.who not in people:
            people.append(row.who)
    return {
        "kinds": kinds,
        "people": [
            {"name": name, "count": sum(r.who == name for r in rows)} for name in people
        ],
    }
