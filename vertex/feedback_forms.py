"""
vertex/feedback_forms.py

The questions of the quarterly feedback, and the self feedback switches (Settings > Vertex > Quarterly Feedback).

HR keeps two forms for each role, the way the appraisal forms work:

* Self    - what employees answer about their own quarter;
* Manager - what whoever gives feedback about them rates and writes.

A role without a saved form uses the built-in one, which asks for the six performance competencies.

A star rating of the manager form counts towards one of those competencies: the competency's score is the average of
its questions, and the reports, improvement plans and training suggestions go on working with the six scores. That is
why every competency needs a rating that is always given. Only client communication may be left out: it is Not
Applicable for many people. On the self form the competency is optional and only puts the two ratings side by side,
because self feedback never counts towards a score.
"""

import hashlib
from collections import namedtuple

from django.utils.translation import gettext as _t

from vertex import performance
from vertex.models import FeedbackFormTemplate, FeedbackFormVariant, FeedbackQuestionType, VertexSetting

# key: the name of the question's fields in a form; hint: the line under its title
Question = namedtuple("Question", "key name type competency allow_na hint")

SELF, MANAGER = FeedbackFormVariant.SELF, FeedbackFormVariant.MANAGER
RATING, TEXT = FeedbackQuestionType.RATING, FeedbackQuestionType.TEXT

SELF_ON_KEY = "feedback.selfEnabled"
MANAGER_READS_KEY = "feedback.managerReadsSelf"

SELF_TEXTS = ["Key achievements this quarter", "Challenges or blockers I faced", "Support or training I need"]


# ------------------------------------------------------------------ the switches


def self_feedback_on():
    return performance.get_bool(SELF_ON_KEY, False)


def manager_reads_self():
    """May a reporting manager read the self feedback of the people who report to them?"""
    return performance.get_bool(MANAGER_READS_KEY, True)


def save_switches(self_on, manager_reads):
    for key, value in ((SELF_ON_KEY, self_on), (MANAGER_READS_KEY, manager_reads)):
        VertexSetting.objects.update_or_create(key=key, defaults={"value": "true" if value else "false"})


# ------------------------------------------------------------------ the forms


def _competency_questions():
    return [
        Question(c.key, c.name, RATING, c.key, c.can_be_na, c.factors) for c in performance.CATEGORIES
    ]


def _hint(name, competency):
    """A question that is a competency by its own name keeps the competency's description."""
    category = performance.CATEGORY_BY_KEY.get(competency)
    return category.factors if category is not None and category.name == name else ""


def numbered(rows):
    """Questions from saved rows (or ``Question`` tuples), with their fields named by position."""
    return [
        Question(f"q{index}", r.name, getattr(r, "question_type", None) or r.type, r.competency, r.allow_na,
                 _hint(r.name, r.competency))
        for index, r in enumerate(rows)
    ]


def built_in(variant):
    questions = _competency_questions()
    if variant == SELF:
        questions = numbered(questions + [Question("", _t(text), TEXT, "", False, "") for text in SELF_TEXTS])
    return questions


def saved_template(role, variant):
    role = (role or "").strip()
    if not role:
        return None
    return (
        FeedbackFormTemplate.objects.filter(role__iexact=role, variant=variant).prefetch_related("questions").first()
    )


def resolve_form(role, variant):
    """What is asked: HR's saved form for the role if there is one, else the built-in form."""
    template = saved_template(role, variant)
    if template is not None:
        return {"questions": numbered(template.questions.all()), "saved": True}
    return {"questions": built_in(variant), "saved": False}


def token(questions):
    """A short fingerprint of a form, to notice that it changed (or that another role's was needed) while it was open."""
    text = "\n".join(f"{q.key}|{q.name}|{q.type}|{q.competency}|{q.allow_na}" for q in questions)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def roles_with_forms(extra=()):
    """Roles HR can edit: those of the appraisal forms, the ones with a saved form, and any designation passed in."""
    from vertex import appraisal_forms

    saved = FeedbackFormTemplate.objects.values_list("role", flat=True)
    seen, out = set(), []
    for name in [*appraisal_forms.catalog_roles(), *saved, *extra]:
        name = (name or "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return sorted(out, key=str.lower)


def form_errors(questions, variant):
    """Why a form cannot be saved, as a list of messages (see the top of this file for the competency rule)."""
    if variant == SELF:
        return [] if questions else [_t("Add at least one question.")]
    always = {q.competency for q in questions if q.type == RATING and not q.allow_na}
    missing = [c.name for c in performance.CATEGORIES if not c.can_be_na and c.key not in always]
    if not missing:
        return []
    return [
        _t("Performance reports need a score for each competency. Add a star rating without \"N/A allowed\" for: %(names)s.")
        % {"names": ", ".join(missing)}
    ]


# ------------------------------------------------------------------ the answers


def store_answers(rows, questions, answers):
    """
    Replace the answers in ``rows`` (the ``answers`` of a feedback or a self feedback). ``answers`` maps a question's
    key to (stars or None, not applicable, text); every question is kept, answered or not, with a copy of itself.
    """
    rows.all().delete()
    for position, question in enumerate(questions):
        stars, not_applicable, text = answers.get(question.key, (None, False, ""))
        rows.create(  # one by one so the audit trail sees them
            name=question.name, question_type=question.type, competency=question.competency,
            allow_na=question.allow_na, position=position, rating=None if not_applicable else stars,
            not_applicable=not_applicable, comment=text,
        )


def unanswered(answers):
    """The names of the star ratings that have neither stars nor a Not Applicable mark."""
    return [a.name for a in answers if a.is_rating and a.rating is None and not a.not_applicable]


def competency_scores(questions, answers):
    """
    [(competency, score 0-100, not applicable, comment)] for the competencies whose ratings are all given. A
    competency's score is the average of its questions; it is Not Applicable when all of them are.
    """
    rows = []
    for category in performance.CATEGORIES:
        mine = [
            answers.get(q.key, (None, False, "")) for q in questions if q.type == RATING and q.competency == category.key
        ]
        if not mine or any(stars is None and not na for stars, na, _text in mine):
            continue
        stars = [s for s, na, _text in mine if not na]
        comment = "\n".join(text for _stars, _na, text in mine if text)
        score = round(sum(stars) / len(stars) * performance.STAR_VALUE) if stars else 0
        rows.append((category.key, score, not stars, comment))
    return rows


def competency_averages(answers):
    """{competency: 0-100} over the ratings given, to show self and manager ratings side by side."""
    found = {}
    for answer in answers:
        if answer.is_rating and answer.competency and answer.score is not None:
            found.setdefault(answer.competency, []).append(answer.score)
    return {key: round(sum(values) / len(values)) for key, values in found.items()}
