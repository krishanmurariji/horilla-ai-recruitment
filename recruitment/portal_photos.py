"""
Photos on the candidate portal.

The candidate is not signed in to the app, and employee photos (and the small copy of a candidate's own
photo) are private media that need a signed-in user. So the portal serves the photos it shows itself:
the candidate's own photo, and the photos of the people the candidate deals with (their interviewers, and
their Reporting Manager and Buddy once onboarding is set up). Anyone without a photo shows their initials.
"""

import hashlib

from django.urls import reverse

# only formats every browser shows as a plain picture (never SVG, which can carry script)
IMAGE_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}


def _readable(field_file):
    """The file when it is a picture that is really in storage, else None."""
    name = getattr(field_file, "name", "") or ""
    if not name or name.rsplit(".", 1)[-1].lower() not in IMAGE_TYPES:
        return None
    try:
        return field_file if field_file.storage.exists(name) else None
    except Exception:
        return None


def content_type(field_file):
    return IMAGE_TYPES[field_file.name.rsplit(".", 1)[-1].lower()]


def candidate_photo(candidate):
    """The candidate's photo: the small copy when there is one, else the original."""
    return _readable(candidate.profile_thumbnail) or _readable(candidate.profile)


def employee_photo(employee):
    return _readable(employee.employee_profile_thumbnail) or _readable(employee.employee_profile)


def _versioned(url, field_file):
    # a new photo gets a new address, so the browser does not keep showing the old one
    return f"{url}?v={hashlib.sha1(field_file.name.encode()).hexdigest()[:10]}"


def candidate_photo_url(candidate):
    photo = candidate_photo(candidate)
    return _versioned(reverse("candidate-portal-photo"), photo) if photo else None


def employee_photo_url(employee):
    photo = employee_photo(employee)
    if not photo:
        return None
    return _versioned(reverse("candidate-portal-person-photo", args=[employee.pk]), photo)


def people_of(candidate):
    """
    The employees whose photos this candidate may see: their interviewers, and their Reporting Manager
    and Buddy once HR has finalized the onboarding set-up (before that the choice is still a draft).
    """
    from recruitment.models import InterviewSchedule

    ids = set(
        InterviewSchedule.objects.filter(candidate_id=candidate)
        .exclude(employee_id=None)
        .values_list("employee_id", flat=True)
    )
    detail = getattr(candidate, "onboarding_detail", None)
    if detail is not None and detail.configuration_finalized_at and not candidate.canceled:
        ids.update(pk for pk in (detail.reporting_manager_id_id, detail.buddy_id_id) if pk)
    return ids
