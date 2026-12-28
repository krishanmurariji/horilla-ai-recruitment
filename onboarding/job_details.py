"""
The job details HR chooses in Configure Onboarding, carried to the new employee's work information.
"""

# the same field names on OnboardingCandidateDetail and EmployeeWorkInformation
JOB_DETAIL_FIELDS = (
    "department_id",
    "job_role_id",
    "reporting_manager_id",
    "shift_id",
    "work_type_id",
    "employee_type_id",
)


def copy_job_details(candidate, employee):
    """
    Fill the employee's empty work-information fields from the candidate: job position, joining date and
    everything in the Job Profile step. A field that already has a value is left alone, so nothing HR has
    set on the employee is ever overwritten.
    """
    from employee.models import EmployeeWorkInformation
    from onboarding.models import OnboardingCandidateDetail

    work_info = EmployeeWorkInformation.objects.entire().filter(employee_id=employee).first()
    if work_info is None:
        return
    values = {
        "job_position_id": candidate.job_position_id,
        "date_joining": candidate.joining_date,
    }
    detail = OnboardingCandidateDetail.objects.entire().filter(candidate_id=candidate).first()
    if detail is not None:
        values.update({field: getattr(detail, field) for field in JOB_DETAIL_FIELDS})
    manager = values.get("reporting_manager_id")
    if manager is not None and (not manager.is_active or manager.pk == employee.pk):
        values["reporting_manager_id"] = None
    if not values.get("department_id") and candidate.job_position_id:
        values["department_id"] = candidate.job_position_id.department_id

    changed = False
    for field, value in values.items():
        if value and not getattr(work_info, field):
            setattr(work_info, field, value)
            changed = True
    if changed:
        work_info.save()
