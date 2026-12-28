"""
People onboarded before the job details were copied: fill the empty fields of their work information from what
HR chose in Configure Onboarding. A field that already has a value is never changed.
"""

from django.db import migrations

FIELDS = ("department_id", "job_role_id", "reporting_manager_id", "shift_id", "work_type_id", "employee_type_id")


def fill_missing(apps, schema_editor):
    Detail = apps.get_model("onboarding", "OnboardingCandidateDetail")
    WorkInformation = apps.get_model("employee", "EmployeeWorkInformation")
    details = Detail.objects.filter(candidate_id__converted_employee_id__isnull=False).select_related(
        "candidate_id", "reporting_manager_id"
    )
    for detail in details.order_by("pk"):
        employee_pk = detail.candidate_id.converted_employee_id_id
        for field in FIELDS:
            value = getattr(detail, f"{field}_id")
            if not value:
                continue
            if field == "reporting_manager_id" and (
                value == employee_pk or not detail.reporting_manager_id.is_active
            ):
                continue
            WorkInformation.objects.filter(
                employee_id=employee_pk, **{f"{field}__isnull": True}
            ).update(**{field: value})


class Migration(migrations.Migration):

    dependencies = [
        ("onboarding", "0029_dos_donts_and_team_steps"),
        ("employee", "0015_manager_of_manager_setting"),
        ("recruitment", "0070_interview_edit_permission"),
    ]

    operations = [migrations.RunPython(fill_missing, migrations.RunPython.noop)]
