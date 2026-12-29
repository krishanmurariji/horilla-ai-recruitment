"""
The Reporting Manager and Buddy a candidate meets in the onboarding portal's "Your Reporting Manager & Buddy"
step. Name, designation and photo only: no email or phone.
"""

from django.utils.translation import gettext_lazy as _


def team_members(candidate):
    """
    [{"employee", "roles", "designation", "has_photo"}], Reporting Manager first; one entry when the same
    person is both. Empty until HR has finished Configure Onboarding (before that the choice is a draft),
    and people who have left are not shown.
    """
    from recruitment.portal_photos import employee_photo

    detail = getattr(candidate, "onboarding_detail", None)
    if detail is None or detail.configuration_finalized_at is None or candidate.canceled:
        return []
    members = {}
    for employee, role in (
        (detail.reporting_manager_id, _("Reporting Manager")),
        (detail.buddy_id, _("Buddy")),
    ):
        if employee is None or not employee.is_active:
            continue
        if employee.pk in members:
            members[employee.pk]["roles"].append(role)
            continue
        position = employee.get_job_position()
        members[employee.pk] = {
            "employee": employee,
            "roles": [role],
            "designation": str(position) if position else "",
            "has_photo": employee_photo(employee) is not None,
        }
    return list(members.values())


def has_team(candidate):
    """Whether team_members would list anyone, without looking up photos and designations."""
    detail = getattr(candidate, "onboarding_detail", None)
    if detail is None or detail.configuration_finalized_at is None or candidate.canceled:
        return False
    return any(
        employee is not None and employee.is_active
        for employee in (detail.reporting_manager_id, detail.buddy_id)
    )
