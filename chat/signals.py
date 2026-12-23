"""
chat/signals.py

* A candidate saved with a converted employee: their chats move to the employee (chat/onboarding.carry_over).
  The candidate-to-employee paths that write the link with .update() call carry_over themselves, and
  access.actor_from_request links any rows still left the first time the employee uses chat.
* An employee's Reporting Manager changed in their work information: the open chat with the previous one
  becomes read-only.
"""

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from employee.models import EmployeeWorkInformation
from recruitment.models import Candidate


@receiver(post_save, sender=Candidate)
def candidate_converted(sender, instance, raw=False, **kwargs):
    if raw or not instance.converted_employee_id_id:
        return
    from chat.models import Participant
    from chat.onboarding import carry_over_safely

    if Participant.objects.filter(candidate=instance, employee__isnull=True).exists():
        carry_over_safely(instance)


@receiver(pre_save, sender=EmployeeWorkInformation)
def remember_reporting_manager(sender, instance, raw=False, **kwargs):
    instance._chat_previous_manager_id = None
    if raw or not instance.pk:
        return
    instance._chat_previous_manager_id = (
        sender._base_manager.filter(pk=instance.pk).values_list("reporting_manager_id", flat=True).first()
    )


@receiver(post_save, sender=EmployeeWorkInformation)
def reporting_manager_changed(sender, instance, raw=False, **kwargs):
    previous_id = getattr(instance, "_chat_previous_manager_id", None)
    if raw or not previous_id or previous_id == instance.reporting_manager_id_id:
        return
    import logging

    from chat.onboarding import reporting_manager_changed as close_previous
    from employee.models import Employee

    try:
        previous = Employee.objects.entire().filter(pk=previous_id).first()
        employee = Employee.objects.entire().filter(pk=instance.employee_id_id).first()
        if previous is not None and employee is not None:
            close_previous(employee, previous)
    except Exception:
        logging.getLogger(__name__).exception("chat: could not close the old Reporting Manager chat")
