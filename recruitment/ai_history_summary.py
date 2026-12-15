"""
recruitment/ai_history_summary.py

Plain-language wording of the candidate History tab's rows. Each row's
sentence is built without AI from the audit history
(recruitment/history_feed.py), e.g. 'Moved the candidate from "Applied" to
"Screening".'. Analyze / Re-analyze asks the configured AI provider
(recruitment/ai_client.py) to say each one in simple, everyday words, e.g.
"Moved Jane from the Applied stage to the Screening stage.", and the rows
show that wording instead.

The wording is stored per sentence, so rows that read the same share it.
Once a history has been reworded, rows added since are reworded on their
own when the tab is opened (reword_new_steps: only those lines go to the
AI), and show their own sentence until then. A wording that drops or
changes a stage, job or other value the sentence names is not used: that
row keeps its own sentence, and is stored as its own wording so it is not
sent again.
"""

import json
import logging
import math
import re

from recruitment import ai_client
from recruitment.history_feed import history_rows
from recruitment.models import Candidate, CandidateHistorySummary

logger = logging.getLogger(__name__)

# The newest distinct sentences reworded in one run, and how many go to
# the AI in one request: a long history takes a few requests, not one huge
# one that a small model answers badly.
MAX_STEPS = 200
BATCH_SIZE = 40

MAX_LENGTH = 300

# Numbers, amounts and dates the AI may write its own way (35,000 for
# "35000.00", 20 December 2026 for "2026-12-20"); long text it may shorten.
_REFORMATTABLE = re.compile(r"^[\d\s.,:/+-]+$")
MAX_KEPT_LENGTH = 60


class SummaryError(Exception):
    """Raised when the history could not be reworded."""


def _display_name(candidate: Candidate) -> str:
    # Names typed in capitals ("BARUNDEV SHARMA") get misspelled by the
    # model; normal capitalization does not.
    name = " ".join(str(candidate.name or "").split())
    return name.title() if name.isupper() else name


def _all_steps(rows) -> dict:
    """
    The distinct sentences of these History rows, oldest first, each with
    the values its wording must keep.
    """
    steps = {}
    for row in rows:
        steps.setdefault(row.sentence, row.kept)
    return steps


def _newest(steps: dict) -> dict:
    return dict(list(steps.items())[-MAX_STEPS:])


def _steps(candidate: Candidate) -> dict:
    """The steps a Re-analyze rewords: the newest MAX_STEPS."""
    return _newest(_all_steps(history_rows(candidate)))


def new_steps(rows, wording: dict) -> dict:
    """
    The steps of these rows that the wording does not cover yet, such as
    changes made since the history was last reworded: none if it never was.
    """
    if not wording:
        return {}
    return {
        sentence: kept
        for sentence, kept in _newest(_all_steps(rows)).items()
        if sentence not in wording
    }


def ai_calls_for(count: int) -> int:
    """How many AI requests rewording this many steps takes."""
    return max(1, math.ceil(count / BATCH_SIZE))


def ai_calls_needed(candidate: Candidate) -> int:
    """How many AI requests rewording this candidate's history takes."""
    return ai_calls_for(len(_steps(candidate)))


def _keeps_values(plain: str, kept) -> bool:
    """True if the wording still names every value the sentence quotes."""
    lowered = plain.lower()
    for value in kept:
        if (
            len(value) > MAX_KEPT_LENGTH
            or value.endswith("…")
            or _REFORMATTABLE.match(value)
        ):
            continue
        if value.lower() not in lowered:
            return False
    return True


def _prompt(sentences: list[str], candidate: Candidate) -> str:
    name = _display_name(candidate)
    first = name.split()[0] if name else ""
    them = first or "the candidate"
    their = f"{first}'s" if first else "the candidate's"
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences, 1))
    return (
        "You help people who are not recruitment experts read a candidate's "
        "activity history. Each numbered line below is one step from "
        f"{name or 'a candidate'}'s history, as the system words it. Rewrite "
        "each line as one short sentence in simple, everyday English that "
        "anyone can understand at a glance.\n\n"
        "Rules:\n"
        "- Keep the exact meaning. Keep every name, stage, job, email, phone "
        "number and link exactly as written, and every amount, number and "
        "date with the same value. Add nothing: no reasons, guesses or "
        "advice.\n"
        "- Start with what was done, in the past tense, as the line does. Do "
        "not say who did it or when: that is shown next to each line.\n"
        f"- Call the candidate {them}, never he or she.\n"
        "- Say system terms in plain words, write dates like 20 December "
        "2026 and amounts like 35,000, and never use the words True, False, "
        "None or field.\n"
        "- At most 25 words per line.\n\n"
        "Examples:\n"
        f"Created the candidate record for {name or 'Jane Doe'}. -> "
        f"Added {name or 'Jane Doe'} as a new candidate.\n"
        'Moved the candidate from "Applied" to "Screening". -> '
        f"Moved {them} from the Applied stage to the Screening stage.\n"
        'Increased the current salary (per month) from "25000.00" to '
        f'"35000.00". -> Raised {their} current monthly salary from 25,000 '
        "to 35,000.\n"
        'Set the joining date to "2026-12-20". -> '
        f"Set {their} joining date to 20 December 2026.\n\n"
        "Respond with ONLY a JSON object that maps each line's number, as a "
        "string, to its rewritten sentence.\n\n"
        f"Lines:\n{numbered}"
    )


def _schema(count: int) -> dict:
    keys = [str(i) for i in range(1, count + 1)]
    return {
        "type": "object",
        "properties": {key: {"type": "string"} for key in keys},
        "required": keys,
    }


def _clean(text) -> str:
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split()).strip().strip('"').strip()
    if len(text) > MAX_LENGTH:
        text = text[: MAX_LENGTH - 1].rstrip() + "…"
    return text


def _reword(steps: dict, candidate: Candidate) -> dict:
    """
    Sentence -> plain wording for every sentence. One the AI left out, or
    reworded with a value dropped or changed, maps to itself: the row keeps
    its own sentence, and the sentence is not sent again.
    """
    sentences = list(steps)
    wording = {}
    answered = 0
    for start in range(0, len(sentences), BATCH_SIZE):
        batch = sentences[start : start + BATCH_SIZE]
        try:
            content = ai_client.chat(
                _prompt(batch, candidate),
                json_schema=_schema(len(batch)),
                temperature=0,
            )
            data = json.loads(content)
        except (ai_client.AIProviderError, ValueError) as exc:
            raise SummaryError(str(exc)) from exc
        if not isinstance(data, dict):
            raise SummaryError(f"LLM response is not a JSON object: {data}")
        for number, sentence in enumerate(batch, 1):
            plain = _clean(data.get(str(number)))
            answered += bool(plain)
            if plain and not _keeps_values(plain, steps[sentence]):
                logger.info(
                    "AI wording of a History row for candidate %s dropped a "
                    "value; keeping the system's wording: %r -> %r",
                    candidate.pk,
                    sentence,
                    plain,
                )
                plain = ""
            wording[sentence] = plain or sentence
    if not answered:
        raise SummaryError("LLM response has none of the reworded steps.")
    return wording


def _save(candidate: Candidate, **fields) -> CandidateHistorySummary:
    return CandidateHistorySummary.objects.create(
        candidate=candidate,
        company_id=getattr(candidate.recruitment_id, "company_id", None),
        **fields,
    )


def _failed(candidate: Candidate, exc: SummaryError) -> CandidateHistorySummary:
    logger.warning("AI history wording failed for candidate %s: %s", candidate.pk, exc)
    return _save(candidate, status="error", error_message=ai_client.plain_error(exc))


def reword_candidate_history(candidate: Candidate) -> CandidateHistorySummary:
    """
    Has the AI say each of the candidate's History rows in plain words.
    Always creates a CandidateHistorySummary row (one per attempt, history
    kept), mirroring CandidateAIScore's audit-trail shape.
    """
    steps = _steps(candidate)
    if not steps:
        return _save(candidate, status="no_history")

    try:
        wording = _reword(steps, candidate)
    except SummaryError as exc:
        return _failed(candidate, exc)

    return _save(
        candidate,
        status="summarized",
        plain_steps=wording,
        model_used=ai_client.current_model_name(),
    )


def reword_new_steps(candidate: Candidate) -> CandidateHistorySummary | None:
    """
    Rewords only the rows the latest wording does not cover, such as
    changes made since, and saves them with that wording as a new
    CandidateHistorySummary row. None if there are none, or the history has
    never been reworded (Analyze does that).
    """
    wording = current_wording(candidate.pk)
    rows = history_rows(candidate)
    missing = new_steps(rows, wording)
    if not missing:
        return None

    try:
        added = _reword(missing, candidate)
    except SummaryError as exc:
        return _failed(candidate, exc)

    # Wording for sentences no longer in the history is let go.
    merged = {}
    for sentence in _all_steps(rows):
        plain = added.get(sentence) or wording.get(sentence)
        if plain:
            merged[sentence] = plain
    return _save(
        candidate,
        status="summarized",
        plain_steps=merged,
        model_used=ai_client.current_model_name(),
    )


def current_wording(candidate_id) -> dict:
    """
    The plain wording from the latest Analyze / Re-analyze that worked, so a
    failed one leaves the rows as they were. An older overview has none.
    """
    latest = (
        CandidateHistorySummary.objects.filter(
            candidate_id=candidate_id, status="summarized"
        )
        .only("plain_steps")
        .first()
    )
    wording = latest.plain_steps if latest else {}
    return wording if isinstance(wording, dict) else {}
