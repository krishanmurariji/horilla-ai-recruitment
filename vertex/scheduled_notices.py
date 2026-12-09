"""
vertex/scheduled_notices.py

Scheduled notices: HR writes a message, picks a time and an audience. When the time comes, the audience
(every reporting manager, that is an active employee that at least one active employee reports to; or all
active employees) gets it once, in the bell and by e-mail. ``send_due`` is run every minute by the scheduler (vertex/scheduler.py).
"""

import logging

from django.utils import timezone

from vertex.models import NoticeAudience, NoticeStatus, ScheduledNotice
from vertex.notify import notify_employees, send_plain_email

logger = logging.getLogger(__name__)

BELL_LIMIT = 250  # the notification text column is 255 characters


def reporting_managers():
    """Active employees who are the reporting manager of at least one active employee."""
    from employee.models import Employee, EmployeeWorkInformation

    manager_ids = (
        EmployeeWorkInformation.objects.filter(
            reporting_manager_id__isnull=False, employee_id__is_active=True
        )
        .values_list("reporting_manager_id", flat=True)
        .distinct()
    )
    return Employee.objects.filter(pk__in=list(manager_ids), is_active=True)


def all_employees():
    """Every active employee."""
    from employee.models import Employee

    return Employee.objects.filter(is_active=True)


def recipients(audience):
    return all_employees() if audience == NoticeAudience.ALL_EMPLOYEES else reporting_managers()


def _bell_text(notice):
    text = f"{notice.title}: {notice.message}".replace("\r\n", " ").replace("\n", " ")
    return text if len(text) <= BELL_LIMIT else text[: BELL_LIMIT - 1] + "…"


def send_notice(notice):
    """Bell and e-mail ``notice`` to its audience now; returns how many people it reached."""
    managers = list(recipients(notice.audience))
    bell = notify_employees(None, managers, _bell_text(notice), redirect="/", icon="megaphone-outline", email=False)
    addresses = sorted({(m.email or "").strip() for m in managers if (m.email or "").strip()})
    send_plain_email(addresses, notice.title, notice.message, tag="Notice", team="Ariel HR")
    return bell


def send_due(now=None):
    """Send every scheduled notice whose time has come, each exactly once; returns the ids sent."""
    now = now or timezone.now()
    sent = []
    for pk in list(
        ScheduledNotice.objects.filter(status=NoticeStatus.SCHEDULED, send_at__lte=now).values_list("pk", flat=True)
    ):
        # claim it first: with several server processes only one gets a row back
        claimed = ScheduledNotice.objects.filter(pk=pk, status=NoticeStatus.SCHEDULED).update(
            status=NoticeStatus.SENT, sent_at=timezone.now()
        )
        if not claimed:
            continue
        notice = ScheduledNotice.objects.get(pk=pk)
        try:
            count = send_notice(notice)
        except Exception:
            logger.exception("Scheduled notice %s failed while sending", pk)
            count = 0
        ScheduledNotice.objects.filter(pk=pk).update(recipient_count=count)
        sent.append(pk)
    return sent
