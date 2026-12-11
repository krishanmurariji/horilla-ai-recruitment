"""
recruitment/ai_history_summary.py

AI overview of a candidate's tracked history (stage moves, field edits, who
made them, and when): two or three sentences on where the candidate stands
and the key moments, shown above the History tab's rows. The rows
themselves are built without AI (recruitment/history_feed.py), so this
only has to tell the story in brief. Uses the configured AI provider
(recruitment/ai_client.py).
"""

import json
import logging
import re

from horilla_audit.methods import get_diff
from recruitment import ai_client
from recruitment.history_feed import HIDDEN_FIELDS
from recruitment.models import Candidate, CandidateHistorySummary

logger = logging.getLogger(__name__)

# Caps prompt size for candidates with unusually long change histories.
MAX_EVENTS = 60


class SummaryError(Exception):
    """Raised when the history could not be analyzed."""


def _who(entry: dict) -> str:
    updated_by = entry.get("updated_by")
    get_full_name = getattr(updated_by, "get_full_name", None)
    if callable(get_full_name):
        name = get_full_name()
        if name:
            return name
    name = str(updated_by)
    return "Ariel Bot" if name in ("None", "") else name


def _plain_value(value):
    """
    Strips the technical dressing a layperson does not need: the
    "- (Job Opening)" suffix on stage names and Python-style booleans.
    """
    if value is None:
        return ""
    text = str(value).strip()
    if text in ("True", "False"):
        return "Yes" if text == "True" else "No"
    if text in ("None", ""):
        return ""
    return re.sub(r"\s*-\s*\(.*\)\s*$", "", text).strip()


def _plain_change(record: dict) -> str:
    """
    One short, everyday-English sentence for a change, e.g. "Admin User
    marked the candidate as hired." Used both as the model's input (so it
    only has to polish, not decode field names) and as the fallback.
    """
    who = record["who"]
    field = record["field"]
    key = field.lower()
    old = _plain_value(record["old"])
    new = _plain_value(record["new"])
    if key == "stage":
        if old and new:
            return f"{who} moved the candidate from {old} to {new}."
        return f"{who} moved the candidate to {new}."
    if new in ("Yes", "No") and old in ("Yes", "No", ""):
        flags = {
            "hired": ("marked the candidate as hired", "took off the hired mark"),
            "canceled": ("cancelled the candidate", "reopened the cancelled candidate"),
            "start onboard": ("started onboarding", "stopped onboarding"),
            "joining date confirmed": (
                "confirmed the joining date",
                "un-confirmed the joining date",
            ),
        }
        yes, no = flags.get(
            key, (f"turned on {key}", f"turned off {key}")
        )
        return f"{who} {yes if new == 'Yes' else no}."
    if key in ("profile", "resume"):
        what = "profile picture" if key == "profile" else "resume"
        return f"{who} updated the candidate's {what}."
    if not new:
        return f"{who} cleared the {key}."
    if not old:
        return f"{who} set the {key} to {new}."
    return f"{who} changed the {key} from {old} to {new}."


def _resolve_fk_value(pair_record, change: dict):
    """
    Mirrors the `fk_history` template filter: resolves a foreign-key
    field on a historical record to its current display value, falling
    back to the raw stored id if the related row no longer exists.
    """
    try:
        return getattr(pair_record, change["field_name"])
    except Exception:
        raw_id = pair_record.__dict__.get(f"{change['field_name']}_id")
        return f"{raw_id} (deleted)"


def _event_records(candidate: Candidate) -> list[dict]:
    """
    Structured, chronological (oldest-first) list of every tracked event
    for this candidate - each a dict describing when it happened, who
    did it, and what changed.
    """
    tracking = get_diff(candidate)
    records = []
    # `tracking` is newest-first; reverse for a chronological narrative.
    for entry in reversed(tracking):
        newer, older = entry["pair"]
        when = newer.history_date.strftime("%d %b %Y").lstrip("0")
        who = _who(entry)
        if entry["type"] != "Changes":
            records.append(
                {"when": when, "who": who, "kind": "created", "text": entry["type"]}
            )
            continue
        for change in entry.get("changes", []):
            # Same bookkeeping fields the History tab's rows leave out.
            if change.get("field_name") in HIDDEN_FIELDS:
                continue
            if change.get("is_fk"):
                old = _resolve_fk_value(older, change)
                new = _resolve_fk_value(newer, change)
            else:
                old, new = change.get("old"), change.get("new")
            records.append(
                {
                    "when": when,
                    "who": who,
                    "kind": "change",
                    "field": change["field"],
                    "old": old,
                    "new": new,
                }
            )
    return records[-MAX_EVENTS:]


def _prompt_line(record: dict) -> str:
    if record["kind"] == "created":
        return f"{record['when']} - {record['who']} created the candidate record."
    return f"{record['when']} - {_plain_change(record)}"


def _current_state(candidate: Candidate) -> str:
    """Where the candidate stands now, in plain words, for the prompt."""
    parts = []
    stage = _plain_value(candidate.stage_id)
    if stage:
        parts.append(f"stage {stage}")
    if candidate.hired:
        parts.append("hired")
    if candidate.canceled:
        parts.append("cancelled")
    return ", ".join(parts) or "unknown"


def _display_name(candidate: Candidate) -> str:
    # Names typed in capitals ("BARUNDEV SHARMA") get misspelled by the
    # model; normal capitalization does not.
    name = " ".join(str(candidate.name or "").split())
    return name.title() if name.isupper() else name


def _call_llm(records: list[dict], candidate: Candidate) -> str:
    numbered = "\n".join(
        f"{i + 1}. {_prompt_line(record)}" for i, record in enumerate(records)
    )
    prompt = (
        "You are an HR assistant. Below is a numbered, chronological list "
        f"of every recorded change to {_display_name(candidate)}'s "
        "candidate record "
        "(stage moves, field edits, who made them, and when).\n\n"
        "Write a short overview of this candidate's journey for a "
        "recruiter who has not seen the record: 2 or 3 sentences, at most "
        "70 words in total. Say where the candidate stands now and the key "
        "moments, such as when the record was created and important stage "
        "moves. Always mention it if the candidate was hired, cancelled or "
        "rejected, and if that was later undone. Mention dates and people "
        "only where they matter. If there are only a few events, one "
        "sentence is enough. Keep the candidate's name, people's names and "
        "stage names exactly as given. If the current stage differs from "
        "where the last event left the candidate, just say where they are "
        "now, without guessing when or how they got there. Use everyday "
        "words: no field names, no quotation marks, and never the words "
        "True or False.\n\n"
        "CRITICAL - grounding rule: use ONLY the current state and the "
        "events listed below. Every fact must come from one of them: do "
        "not invent events, stages, dates, people or reasons.\n\n"
        "Respond with ONLY a JSON object with one key: overview (a "
        "string).\n\n"
        f"Current state: {_current_state(candidate)}.\n"
        f"Events:\n{numbered}"
    )
    try:
        content = ai_client.chat(prompt, json_mode=True, temperature=0)
        data = json.loads(content)
    except (ai_client.AIProviderError, ValueError) as exc:
        raise SummaryError(str(exc)) from exc

    overview = data.get("overview") if isinstance(data, dict) else None
    if not isinstance(overview, str) or not overview.strip():
        raise SummaryError(f"LLM response missing required fields: {data}")
    return " ".join(overview.split())


def summarize_candidate_history(candidate: Candidate) -> CandidateHistorySummary:
    """
    Writes a short AI overview of one candidate's tracked history. Always
    creates a CandidateHistorySummary row (one per attempt, history kept),
    mirroring CandidateAIScore's audit-trail shape.
    """
    company_id = getattr(candidate.recruitment_id, "company_id", None)

    records = _event_records(candidate)
    if not records:
        return CandidateHistorySummary.objects.create(
            candidate=candidate,
            status="no_history",
            company_id=company_id,
        )

    try:
        overview = _call_llm(records, candidate)
    except SummaryError as exc:
        logger.warning(
            "AI history analysis failed for candidate %s: %s", candidate.pk, exc
        )
        return CandidateHistorySummary.objects.create(
            candidate=candidate,
            status="error",
            error_message=str(exc),
            company_id=company_id,
        )

    return CandidateHistorySummary.objects.create(
        candidate=candidate,
        status="summarized",
        summary=overview,
        model_used=ai_client.current_model_name(),
        company_id=company_id,
    )
