from django.db.models import F, Q

from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import decorator_with_arguments
from onboarding.models import OnboardingStage, OnboardingTask
from recruitment.models import Candidate, Recruitment


@decorator_with_arguments
def recruitment_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = Recruitment.objects.filter(recruitment_managers=employee).exists()
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


@decorator_with_arguments
def stage_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = (
            OnboardingStage.objects.filter(employee_id=employee)
            or Recruitment.objects.filter(recruitment_managers=employee).exists()
        )
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


@decorator_with_arguments
def all_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = (
            OnboardingTask.objects.filter(employee_id=employee).exists()
            or OnboardingStage.objects.filter(employee_id=employee)
            or Recruitment.objects.filter(recruitment_managers=employee).exists()
        )
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


def managed_candidates(user):
    """
    The candidates this user is onboarding: as a manager of their recruitment, of a stage of its
    onboarding, or of one of the onboarding tasks given to them.
    """
    me = Employee.objects.entire().filter(employee_user_id=user).first()
    if me is None:
        return Candidate.objects.none()
    in_onboarding = Q(hired=True) | Q(onboarding_stage__isnull=False)
    return (
        Candidate.objects.entire()
        .filter(in_onboarding)
        .filter(
            Q(recruitment_id__recruitment_managers=me)
            | Q(recruitment_id__onboarding_stage__employee_id=me)
            | Q(candidate_task__onboarding_task_id__employee_id=me)
            | Q(cand_onboarding_task__employee_id=me)
        )
    )


def manages_new_hire(user, employee):
    """
    Whether ``employee`` joined through one of the candidates this user is onboarding. Somebody who
    already worked here when they applied is not a new hire, so applying for a job does not open
    their record to the managers of that recruitment.
    """
    return (
        managed_candidates(user)
        .filter(
            converted_employee_id=employee,
            created_at__lte=F("converted_employee_id__employee_user_id__date_joined"),
        )
        .exists()
    )


def may_do_onboarding_step(user, perm, employee_ids):
    """
    Whether the user may do an onboarding step that needs ``perm`` for all of these employees:
    anyone holding it, and the managers of a new hire for that new hire.
    """
    if user.has_perm(perm):
        return True
    employee_ids = set(employee_ids)
    return bool(employee_ids) and all(
        str(employee_id).isdecimal() and manages_new_hire(user, employee_id)
        for employee_id in employee_ids
    )


@decorator_with_arguments
def onboarding_step_permission(function, perm):
    """
    For the steps of the allocation page. The employee is ``instance_id``, and the views read it
    from the URL and from the form, so both have to pass.
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        employee_ids = request.GET.getlist("instance_id") + request.POST.getlist(
            "instance_id"
        )
        if may_do_onboarding_step(request.user, perm, employee_ids):
            return function(self, *args, **kwargs)
        return handle_no_permission(request)

    return _function


def may_open_allocations(user, candidate=None, employee=None):
    """
    Whether the user may open the allocation page of this candidate or employee: those who may view
    recruitments, and the managers of the candidate.
    """
    if user.has_perm("recruitment.view_recruitment"):
        return True
    managed = managed_candidates(user)
    if candidate is not None:
        return managed.filter(pk=candidate.pk).exists()
    return managed.filter(converted_employee_id=employee).exists()


def may_convert_candidate(user, candidate):
    """Whether the user may turn this candidate into an employee."""
    return (
        user.has_perm("recruitment.change_candidate")
        or managed_candidates(user).filter(pk=candidate.pk).exists()
    )
