"""
recruitment/ai_scoring.py

Reasoning-driven AI candidate scoring: reads a candidate's resume and
evaluates it against the job they applied for using the same local Ollama
model as the email intake feature (recruitment/intake.py), producing a
0-100 score plus specific reasons behind it. Deliberately separate from
the manual CandidateRating system - see recruitment/models.py:CandidateAIScore.

Besides the overall score, each attempt stores a breakdown (sub-scores,
experience in years, matched skills, strengths and concerns) for the AI
Insights tab. The overall score stays the model's own judgement; the
breakdown explains it. Wherever a number can be checked against the
resume text instead of trusted (matched skills, keyword match, whether
the job asks for any years at all), it is computed here, not by the model.
"""

import html
import json
import logging
import re

from django.utils.html import strip_tags
from django.utils.translation import gettext_lazy as _

from recruitment import ai_client
from recruitment.models import Candidate, CandidateAIScore
from recruitment.resume_utils import extract_resume_text

logger = logging.getLogger(__name__)

# Below this many words, extracted text is almost always a parsing failure
# (scanned image, near-empty doc) rather than a genuinely short resume -
# scoring it would just be the LLM hallucinating from noise.
MIN_RESUME_WORDS = 40

# If two independent scoring calls for the same resume disagree by more
# than this many points, the result isn't reliable enough to trust as-is.
CONSISTENCY_THRESHOLD = 20

# If the average of the model's own sub-scores (skills, experience,
# education) is further than this from its overall score, the breakdown
# doesn't explain the score and the result is flagged for review.
BREAKDOWN_CONSISTENCY_THRESHOLD = 15

# Score ceiling applied when the candidate's own name can't be found
# anywhere in their resume text - a strong signal this resume may not
# actually belong to them (wrong file attached, template artifact, etc.),
# so it should never read as a confident "good" score.
NAME_MISMATCH_SCORE_CAP = 50

# Bumped whenever the shape of CandidateAIScore.breakdown changes; 0 / a
# missing key means a score saved before breakdowns existed.
BREAKDOWN_VERSION = 1

MAX_POINTS = 6
MAX_POINT_LENGTH = 300
MAX_YEARS = 60

SUB_SCORE_KEYS = ("skills", "experience", "education", "keyword_match")

_YEAR_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

# "3 years", "3+ years", "2-4 yrs", "five years", "1.5 years", "18 months"
_YEARS_RE = re.compile(
    r"(?<![\w.])(\d{1,2}(?:\.\d)?|" + "|".join(_YEAR_WORDS) + r")"
    r"\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(years?|yrs?|months?)\b",
    re.IGNORECASE,
)

# Email addresses and web links, left out of skill matching: ".NET" isn't
# a skill because the contact line says "riya@studio.net".
_LINK_RE = re.compile(r"\S+@\S+|(?:https?://|www\.)\S+", re.IGNORECASE)


class ScoringError(Exception):
    """Raised when the resume could not be parsed or the LLM call failed."""


def _clamp_score(raw) -> int | None:
    try:
        return max(0, min(100, int(raw)))
    except (TypeError, ValueError):
        return None


def _first_number(raw):
    """A number, or the first number written in a string ('85%', '3+')."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return raw
    if isinstance(raw, str):
        match = re.search(r"\d+(?:\.\d+)?", raw)
        return float(match.group()) if match else None
    return None


def _clamp_percent(raw) -> int | None:
    value = _first_number(raw)
    if value is None or value != value:  # NaN
        return None
    return max(0, min(100, round(value)))


def _clamp_years(raw) -> float | None:
    value = _first_number(raw)
    if value is None or value != value:  # NaN
        return None
    return round(max(0.0, min(float(MAX_YEARS), float(value))), 1)


def _average(values, digits=0):
    present = [value for value in values if value is not None]
    if not present:
        return None
    mean = sum(present) / len(present)
    return round(mean) if digits == 0 else round(mean, digits)


def _as_dict(raw) -> dict:
    return raw if isinstance(raw, dict) else {}


def _clean_points(raw) -> list:
    if not isinstance(raw, list):
        return []
    points = []
    for point in raw:
        if isinstance(point, str) and point.strip():
            points.append(" ".join(point.split())[:MAX_POINT_LENGTH])
    return points[:MAX_POINTS]


def _term_pattern(term: str):
    """
    Case-insensitive pattern matching `term` as a whole term in resume
    text. Word edges are checked with lookarounds rather than \\b so terms
    that start or end with punctuation (".NET", "C++", "C#") still match,
    and the gaps between words accept any whitespace (extracted PDF text
    often breaks a skill across lines). Only a term that starts with a
    letter or digit needs a clean start ("SQL" isn't in "MySQL"); one that
    starts with punctuation doesn't, so ".NET" is found in "ASP.NET" and
    "VB.NET", which are .NET. A term may be followed by a version number
    ("HTML" is in "HTML5") but not by more letters ("Java" isn't in
    "JavaScript").
    """
    words = (term or "").split()
    if not words:
        return None
    pattern = r"\s+".join(re.escape(word) for word in words) + r"(?![^\W\d])"
    if re.match(r"\w", words[0]):
        pattern = r"(?<!\w)" + pattern
    return re.compile(pattern, re.IGNORECASE)


def _term_present_in_text(term: str, text: str) -> bool:
    """Whole-term, case-insensitive check."""
    pattern = _term_pattern(term)
    return pattern is not None and pattern.search(text) is not None


def _match_skills(skills: list, resume_text: str) -> list:
    """
    The skills (from `skills`) that actually appear in the resume text,
    most-mentioned first, each spelled the way the resume spells it
    (job skill titles are stored capitalized, e.g. "Asp.net core").
    """
    found = []
    seen = set()
    for index, skill in enumerate(skills):
        if not isinstance(skill, str):
            continue
        key = " ".join(skill.split()).lower()
        pattern = _term_pattern(skill)
        if pattern is None or key in seen:
            continue
        matches = pattern.findall(resume_text)
        if matches:
            seen.add(key)
            found.append((len(matches), index, " ".join(matches[0].split())))
    found.sort(key=lambda item: (-item[0], item[1]))
    return [display for _count, _index, display in found]


def _skill_search_text(text: str) -> str:
    """The resume text skills are matched in: without emails and links."""
    return _LINK_RE.sub(" ", text or "")


def _years_mentioned_in(text: str) -> float | None:
    """
    The first amount of experience `text` mentions, in years ("3+ years",
    "two years", "2-4 yrs", "18 months" is 1.5), or None when it mentions
    none at all. Job descriptions are rich text, so tags are stripped and
    entities decoded first (the editor writes "3&nbsp;years").
    """
    match = _YEARS_RE.search(html.unescape(strip_tags(text or "")))
    if not match:
        return None
    raw = match.group(1).lower()
    amount = float(_YEAR_WORDS.get(raw, 0) or raw)
    if match.group(2).lower().startswith("month"):
        amount = round(amount / 12, 1)
    return amount


def _name_present_in_resume(candidate_name: str, resume_text: str) -> bool:
    """
    Cheap, deterministic identity check: does any meaningful part of the
    candidate's recorded name appear as a whole word in the resume text?
    Not a hard block (nicknames/formatting can legitimately miss this) -
    used as a confidence signal, not a rejection.
    """
    if not candidate_name:
        return True
    parts = [p for p in re.split(r"\s+", candidate_name.strip()) if len(p) >= 3]
    if not parts:
        return True
    # Stricter than skill matching: a name part followed by digits
    # ("amit2000@...") doesn't count.
    return any(
        re.search(rf"(?<!\w){re.escape(part)}(?!\w)", resume_text, re.IGNORECASE)
        for part in parts
    )


def _verify_missing_skills(claimed_missing: list, resume_text: str) -> tuple[list, list]:
    """
    The LLM often asserts a skill is "missing" when it's actually right
    there in the text (seen live: it claimed "React" was missing from a
    resume that explicitly lists React under work experience). Rather
    than trust prose claims, the model reports missing_skills as its own
    structured field and every entry gets checked here - real ATS
    verification, not just trusting what the model says about itself.

    Returns (verified_missing, false_claims): skills confirmed absent,
    and skills the model wrongly claimed were absent (i.e. hallucinated).
    """
    verified_missing = []
    false_claims = []
    if not isinstance(claimed_missing, list):
        return verified_missing, false_claims
    for skill in claimed_missing:
        if not isinstance(skill, str) or not skill.strip():
            continue
        if _term_present_in_text(skill, resume_text):
            false_claims.append(skill)
        else:
            verified_missing.append(skill)
    return verified_missing, false_claims


def _missing_job_skills(job_skills: list, resume_text: str) -> list:
    """
    The job's own skills that the resume text doesn't contain, in the job's
    order and spelling, each once - the counterpart of _match_skills, so
    matched and missing together always cover every job skill.
    """
    missing = []
    seen = set()
    for skill in job_skills:
        key = " ".join(skill.split()).lower()
        if key in seen:
            continue
        seen.add(key)
        if not _term_present_in_text(skill, resume_text):
            missing.append(skill.strip())
    return missing


def _job_context(candidate: Candidate) -> dict:
    recruitment = candidate.recruitment_id
    if not recruitment:
        return {"title": "", "description": "", "full_description": "", "skills": []}
    description = recruitment.description or ""
    return {
        "title": recruitment.title or "",
        "description": description[:800],
        "full_description": description,
        "skills": [skill.title for skill in recruitment.skills.all()],
    }


def _call_llm(resume_text: str, job: dict) -> dict:
    skills_found = job.get("skills_found")
    if skills_found is None:
        skill_keys = (
            "matched_skills: a list of the job skills below (or, if that list "
            "is empty, the key technologies named in the job description) "
            "that appear in the resume text.\n"
            "missing_skills: a list of specific skills/technologies from the "
            "job skills list below that do NOT appear anywhere in the resume "
            "text - only list ones you are certain are absent; this list is "
            "independently checked against the resume text word-for-word, so "
            "do not guess or list anything you merely assume is missing.\n"
        )
        concerns_rule = (
            "do NOT make 'X is missing/not mentioned' claims here, those "
            "belong ONLY in missing_skills"
        )
        reasoning_rule = (
            ", without repeating missing-skill claims already captured in "
            "missing_skills"
        )
        skill_facts = ""
    else:
        # The job's skills were already checked against the resume text
        # (see score_candidate): hand the model the result as facts, so its
        # concerns don't call a skill missing that the resume shows.
        skill_keys = ""
        concerns_rule = (
            "never say a skill from the 'found in the resume text' list below "
            "is missing, lacking or not mentioned"
        )
        reasoning_rule = ""
        skill_facts = (
            "Job skills found in the resume text (checked word-for-word - "
            f"a fact): {json.dumps(skills_found)}\n"
            "Job skills whose exact wording is not in the resume text (it may "
            "still show an equivalent - judge that yourself): "
            f"{json.dumps(job.get('skills_not_found') or [])}\n"
        )
    prompt = (
        "You are an ATS (Applicant Tracking System) resume reviewer. Score "
        "how well this resume matches the job below, using standard ATS "
        "best practices: relevant skills coverage, years/relevance of "
        "experience, keyword alignment with the job description, and "
        "resume clarity/completeness.\n\n"
        "CRITICAL - grounding rule: base your evaluation ONLY on facts "
        "explicitly written in the resume text below. Do not infer, "
        "assume, or invent skills, job titles, employers, education, or "
        "experience that are not clearly stated. If the resume is thin, "
        "generic, incomplete, or missing basic sections (name, contact "
        "info, work history), say so plainly and score it low - never "
        "fill gaps with generic praise or give the benefit of the doubt.\n\n"
        "Respond with ONLY a JSON object with these keys:\n"
        "score: integer 0-100, your overall match score.\n"
        "sub_scores: an object of integers 0-100 - skills (coverage of the "
        "job's required skills, counting clear equivalents), experience "
        "(relevance and amount of work experience for this role), "
        "education (how well the stated degree level and field fit this "
        "role; null if the resume states no education), keyword_match "
        "(alignment with the job description's keywords).\n"
        "experience: an object - candidate_years (years of relevant work "
        "experience stated in, or clearly computable from dated roles in, "
        "the resume; 0 if the resume shows no work experience, i.e. a "
        "fresher), required_years (the minimum years of experience the job "
        "title or description explicitly asks for; 0 if it mentions none - "
        "such a job is open to freshers), technical (integer 0-100, how "
        "well the hands-on technical experience matches the job's "
        "technical requirements). When required_years is 0, do not lower "
        "the experience score for a lack of work experience - judge "
        "projects, internships and coursework instead.\n"
        f"{skill_keys}"
        "strengths: a list of 2-5 short, specific strengths grounded in "
        "the resume text (experience relevance, seniority, standout "
        "achievements).\n"
        "concerns: a list of 0-4 short, specific weaknesses or risks - "
        f"{concerns_rule}.\n"
        "reasoning: a short paragraph summarizing the evaluation, citing "
        f"specifics from the resume{reasoning_rule}.\n"
        "The score, sub_scores, strengths and concerns must be consistent "
        "with each other: a low score needs at least one clear concern, a "
        "high score needs at least one clear strength grounded in the "
        "resume text.\n\n"
        f"Job title: {job['title']}\n"
        f"Job description: {job['description']}\n"
        f"Job skills: {json.dumps(job['skills'])}\n"
        f"{skill_facts}\n"
        f"Resume text:\n{resume_text[:8000]}"
    )
    try:
        # Pinned to near-zero so the same resume scored twice in a row (see
        # score_candidate's consistency check) doesn't drift purely from
        # sampling noise.
        content = ai_client.chat(prompt, json_mode=True, temperature=0)
        data = json.loads(content)
    except (ai_client.AIProviderError, ValueError) as exc:
        raise ScoringError(str(exc)) from exc

    if not isinstance(data, dict) or "score" not in data:
        raise ScoringError(f"LLM response missing required fields: {data}")
    if not any(key in data for key in ("strengths", "concerns", "key_points")):
        raise ScoringError(f"LLM response missing required fields: {data}")
    return data


def _build_breakdown(
    candidate: Candidate,
    job: dict,
    resume_text: str,
    results: list,
    verified_missing: list,
) -> dict:
    """
    The AI Insights breakdown for one scoring attempt. Sub-scores and
    experience figures are averaged over both scoring passes (like the
    overall score); text comes from the first pass. `resume_text` is the
    text skills are matched in (see _skill_search_text).
    """
    first = results[0]
    sub_scores = {
        key: _average(
            [_clamp_percent(_as_dict(r.get("sub_scores")).get(key)) for r in results]
        )
        for key in SUB_SCORE_KEYS
    }

    # Keyword match and matched skills are checked against the resume
    # text, not trusted: the job's own skills when it has any, otherwise
    # the model's claimed matches (dropping any the text doesn't contain).
    job_skills = [skill for skill in job["skills"] if skill and skill.strip()]
    distinct = {" ".join(skill.split()).lower() for skill in job_skills}
    if job_skills:
        matched_skills = _match_skills(job_skills, resume_text)
        sub_scores["keyword_match"] = round(100 * len(matched_skills) / len(distinct))
        keyword_source = "job_skills"
    else:
        claimed = first.get("matched_skills")
        matched_skills = _match_skills(
            claimed if isinstance(claimed, list) else [], resume_text
        )
        keyword_source = "ai"

    experiences = [_as_dict(r.get("experience")) for r in results]
    candidate_years = _average(
        [_clamp_years(e.get("candidate_years")) for e in experiences], digits=1
    )
    if candidate_years is None:
        # No figure from the model: fall back to what's recorded on the
        # candidate; nothing recorded either means a fresher.
        years = candidate.experience_years or 0
        months = candidate.experience_months or 0
        candidate_years = round(years + months / 12, 1)

    # A job whose title and description mention no years at all is open
    # to freshers, whatever the model inferred (e.g. from "Senior").
    mentioned_years = _years_mentioned_in(f"{job['title']}\n{job['full_description']}")
    if mentioned_years is None:
        required_years = 0.0
    else:
        required_years = _average(
            [_clamp_years(e.get("required_years")) for e in experiences], digits=1
        )
        if required_years is None:
            required_years = mentioned_years

    return {
        "version": BREAKDOWN_VERSION,
        "sub_scores": sub_scores,
        "keyword_source": keyword_source,
        "job_skill_count": len(distinct),
        "matched_skills": matched_skills,
        "missing_skills": verified_missing,
        # "resume_text": the job's skills the text doesn't contain;
        # "ai": the model's own list, checked against the text.
        "missing_source": "resume_text" if job_skills else "ai",
        "experience": {
            "candidate_years": candidate_years,
            "required_years": required_years,
            "technical": _average(
                [_clamp_percent(e.get("technical")) for e in experiences]
            ),
        },
        "strengths": _clean_points(first.get("strengths")),
        "concerns": _clean_points(first.get("concerns")),
    }


def score_candidate(candidate: Candidate) -> CandidateAIScore:
    """
    Scores one candidate's resume against the job they applied for.
    Always creates a CandidateAIScore row (one per attempt, history kept)
    describing the outcome, whether it succeeded or not.
    """
    company_id = getattr(candidate.recruitment_id, "company_id", None)

    if not candidate.resume:
        return CandidateAIScore.objects.create(
            candidate=candidate,
            scored_against=candidate.recruitment_id,
            status="no_resume",
            company_id=company_id,
        )

    try:
        with candidate.resume.open("rb") as resume_file:
            resume_bytes = resume_file.read()
        resume_text = extract_resume_text(resume_bytes)
    except Exception:
        logger.exception("Failed to read/extract resume for candidate %s", candidate.pk)
        return CandidateAIScore.objects.create(
            candidate=candidate,
            scored_against=candidate.recruitment_id,
            status="error",
            error_message=_("The resume file could not be opened or read."),
            company_id=company_id,
        )

    if not resume_text.strip():
        return CandidateAIScore.objects.create(
            candidate=candidate,
            scored_against=candidate.recruitment_id,
            status="parse_failed",
            error_message=_(
                "No extractable text in the resume (likely a scanned image)."
            ),
            company_id=company_id,
        )

    word_count = len(resume_text.split())
    if word_count < MIN_RESUME_WORDS:
        return CandidateAIScore.objects.create(
            candidate=candidate,
            scored_against=candidate.recruitment_id,
            status="parse_failed",
            error_message=_(
                "Extracted resume text is too short to reliably score "
                "(%(count)d words) - likely a scanned/garbled document."
            )
            % {"count": word_count},
            company_id=company_id,
        )

    job = _job_context(candidate)
    skill_text = _skill_search_text(resume_text)
    job_skills = [skill for skill in job["skills"] if skill and skill.strip()]
    if job_skills:
        job["skills_found"] = _match_skills(job_skills, skill_text)
        job["skills_not_found"] = _missing_job_skills(job_skills, skill_text)
    try:
        result_a = _call_llm(resume_text, job)
    except ScoringError as exc:
        logger.warning("AI scoring failed for candidate %s: %s", candidate.pk, exc)
        return CandidateAIScore.objects.create(
            candidate=candidate,
            scored_against=candidate.recruitment_id,
            status="error",
            error_message=ai_client.plain_error(exc),
            company_id=company_id,
        )

    # Second independent pass purely to sanity-check consistency - a
    # resume the model can't reliably grade will produce two divergent
    # scores even at temperature=0 (small local models still vary run to
    # run). A transient failure here shouldn't discard a good first result.
    result_b = None
    score_b = None
    try:
        result_b = _call_llm(resume_text, job)
        score_b = _clamp_score(result_b.get("score"))
    except ScoringError:
        logger.warning(
            "Second consistency-check scoring pass failed for candidate %s; "
            "keeping the first result without a consistency comparison.",
            candidate.pk,
        )

    score_a = _clamp_score(result_a.get("score"))
    scores = [s for s in (score_a, score_b) if s is not None]
    score = round(sum(scores) / len(scores)) if scores else None

    flags = []
    confidence = "high"
    if score_a is not None and score_b is not None:
        if abs(score_a - score_b) > CONSISTENCY_THRESHOLD:
            confidence = "low"
            flags.append("score_inconsistent")

    if "strengths" in result_a or "concerns" in result_a:
        key_points = _clean_points(result_a.get("strengths")) + _clean_points(
            result_a.get("concerns")
        )
    else:
        key_points = list(result_a.get("key_points") or [])

    if job_skills:
        # The job lists its skills, so what's missing is worked out from the
        # resume text, like the matched skills are. The model's own
        # missing_skills isn't used: it often names skills the resume has
        # in other words (seen live: "Cloud services" missing from a resume
        # with "Azure cloud services"), and those mistakes alone used to
        # mark most scores low confidence.
        verified_missing = job["skills_not_found"]
        false_missing_claims = []
    else:
        verified_missing, false_missing_claims = _verify_missing_skills(
            result_a.get("missing_skills"), skill_text
        )
    if false_missing_claims:
        # The model asserted a skill was absent when it's actually in the
        # resume text - a confirmed hallucination, not just low confidence.
        confidence = "low"
        flags.append("hallucinated_missing_skill")
        logger.warning(
            "AI scoring for candidate %s claimed missing skills that are "
            "actually present in the resume text: %s",
            candidate.pk,
            false_missing_claims,
        )
    if verified_missing:
        if job_skills:
            message = _("Job skills not found in the resume: %(skills)s")
        else:
            message = _("Missing skills relevant to this job: %(skills)s")
        key_points.append(str(message % {"skills": ", ".join(verified_missing)}))

    results = [result for result in (result_a, result_b) if isinstance(result, dict)]
    breakdown = _build_breakdown(candidate, job, skill_text, results, verified_missing)

    ai_sub_scores = [
        breakdown["sub_scores"][key]
        for key in ("skills", "experience", "education")
        if breakdown["sub_scores"][key] is not None
    ]
    if score is not None and len(ai_sub_scores) >= 2:
        if (
            abs(sum(ai_sub_scores) / len(ai_sub_scores) - score)
            > BREAKDOWN_CONSISTENCY_THRESHOLD
        ):
            confidence = "low"
            flags.append("breakdown_inconsistent")

    if not _name_present_in_resume(candidate.name, resume_text):
        confidence = "low"
        flags.append("candidate_name_not_found")
        if score is not None:
            score = min(score, NAME_MISMATCH_SCORE_CAP)
        key_points.insert(
            0,
            str(
                _(
                    "Automated check could not find the candidate's name "
                    "anywhere in the resume text - verify this resume "
                    "actually belongs to this candidate before trusting "
                    "this score."
                )
            ),
        )

    score_obj = CandidateAIScore.objects.create(
        candidate=candidate,
        scored_against=candidate.recruitment_id,
        status="scored",
        score=score,
        key_points=key_points,
        reasoning=result_a.get("reasoning") or "",
        model_used=ai_client.current_model_name(),
        company_id=company_id,
        confidence=confidence,
        flags=flags,
        breakdown=breakdown,
    )
    # Kept in sync so the Candidates grid/Pipeline card/sort can read it
    # directly instead of querying the ai_scores relation every time.
    Candidate.objects.filter(pk=candidate.pk).update(latest_ai_score=score)
    return score_obj
