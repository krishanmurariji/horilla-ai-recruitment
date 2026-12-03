"""
recruitment/access.py

Who may join a candidate's live chat. The chat shows the same stage notes the
pipeline pages show to staff, and those pages require ``recruitment.view_stagenote``
or being a stage / recruitment / onboarding manager (see ``all_manager_can_enter``
in recruitment/decorators.py). The websocket used to accept *any* logged-in
employee, so it is held to the same rule.
"""

CHAT_PERMISSION = "recruitment.view_stagenote"


def staff_can_use_chat(user):
    if not getattr(user, "is_authenticated", False):
        return False
    if user.has_perm(CHAT_PERMISSION):
        return True

    from employee.models import Employee
    from recruitment.models import Recruitment, Stage

    employee = Employee.objects.filter(employee_user_id=user).first()
    if employee is None:
        return False
    return bool(
        Stage.objects.filter(stage_managers=employee).exists()
        or Recruitment.objects.filter(recruitment_managers=employee).exists()
        or employee.onboardingstage_set.exists()
        or employee.onboarding_task.exists()
    )


# --------------------------------------------------------------------------
# Candidate notes (internal, staff-only; never shown on the candidate portal)
# --------------------------------------------------------------------------
# Rules, applied the same way by the profile "Notes" tab, the pipeline Notes tab
# and every note action:
#   view    - recruitment.view_candidatenote, or a manager of THIS candidate
#             (recruitment manager of their job, or manager of their current stage)
#   add     - recruitment.add_candidatenote, or a manager of this candidate
#   edit    - the note's author, or recruitment.change_candidatenote
#   delete  - the note's author, or recruitment.delete_candidatenote
# Having been allowed to write a note never lets someone change a colleague's.


def _employee_of(user):
    from employee.models import Employee

    if not getattr(user, "is_authenticated", False):
        return None
    return Employee.objects.filter(employee_user_id=user).first()


def manages_candidate(user, candidate):
    """True when the user is a recruitment manager of the candidate's job or a manager of the candidate's stage."""
    employee = _employee_of(user)
    if employee is None or candidate is None:
        return False
    recruitment = getattr(candidate, "recruitment_id", None)
    if recruitment is not None and recruitment.recruitment_managers.filter(pk=employee.pk).exists():
        return True
    stage = getattr(candidate, "stage_id", None)
    return bool(stage is not None and stage.stage_managers.filter(pk=employee.pk).exists())


def can_view_candidate_notes(user, candidate):
    if not getattr(user, "is_authenticated", False):
        return False
    return user.has_perm("recruitment.view_candidatenote") or manages_candidate(user, candidate)


def can_add_candidate_note(user, candidate):
    if not getattr(user, "is_authenticated", False):
        return False
    return user.has_perm("recruitment.add_candidatenote") or manages_candidate(user, candidate)


def _is_author(user, note):
    employee = _employee_of(user)
    return employee is not None and note.updated_by_id == employee.pk


def can_edit_candidate_note(user, note):
    if not getattr(user, "is_authenticated", False):
        return False
    return _is_author(user, note) or user.has_perm("recruitment.change_candidatenote")


def can_delete_candidate_note(user, note):
    if not getattr(user, "is_authenticated", False):
        return False
    return _is_author(user, note) or user.has_perm("recruitment.delete_candidatenote")
