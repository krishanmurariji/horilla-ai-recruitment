"""
Backfill: candidates whose onboarding configuration was already finalized before chat existed get their
Reporting Manager and Buddy chats now, with the same opening message new ones get (chat/onboarding.py).
Rejected candidates, inactive people, and pairs that already have such a chat are skipped. A candidate who
already became an employee gets the chats on their employee as well.

Kept self-contained (historical models only) so later changes to chat/onboarding.py cannot break it.
Reversing it removes only the chats it made: system-opened Reporting Manager / Buddy chats with nothing
but that opening message.
"""

import datetime

from django.db import migrations
from django.utils import timezone

RM = "reporting_manager"
BUDDY = "buddy"


def _name(employee):
    last = employee.employee_last_name
    return f"{employee.employee_first_name} {last}" if last else employee.employee_first_name


def _welcome(purpose, employee, candidate_name):
    if purpose == RM:
        return (
            f"{_name(employee)} is {candidate_name}'s Reporting Manager. Use this chat for questions about the "
            "role, the team and joining."
        )
    return (
        f"{_name(employee)} is {candidate_name}'s Onboarding Buddy, the go-to person for everyday questions "
        "about settling in."
    )


def backfill(apps, schema_editor):
    Detail = apps.get_model("onboarding", "OnboardingCandidateDetail")
    Conversation = apps.get_model("chat", "Conversation")
    Participant = apps.get_model("chat", "Participant")
    Message = apps.get_model("chat", "Message")

    details = (
        Detail.objects.filter(configuration_finalized_at__isnull=False)
        .select_related("candidate_id__recruitment_id", "reporting_manager_id", "buddy_id")
    )
    for detail in details:
        candidate = detail.candidate_id
        if candidate is None or candidate.canceled or not candidate.is_active:
            continue
        candidate_name = candidate.name or "the new joiner"
        wanted = [(RM, detail.reporting_manager_id)]
        if detail.buddy_id_id and detail.buddy_id_id != detail.reporting_manager_id_id:
            wanted.append((BUDDY, detail.buddy_id))
        for purpose, employee in wanted:
            if employee is None or not employee.is_active:
                continue
            mine = Participant.objects.filter(candidate=candidate).values("conversation_id")
            theirs = Participant.objects.filter(employee=employee).values("conversation_id")
            if Conversation.objects.filter(purpose=purpose, pk__in=mine).filter(pk__in=theirs).exists():
                continue
            now = timezone.now()
            conversation = Conversation.objects.create(
                kind="direct",
                purpose=purpose,
                company_id=getattr(candidate.recruitment_id, "company_id_id", None),
                created_at=now,
                last_message_at=now,
            )
            # joined a hair before the welcome, so it counts as unread for both
            joined = now - datetime.timedelta(milliseconds=1)
            Participant.objects.create(conversation=conversation, employee=employee, joined_at=joined)
            Participant.objects.create(
                conversation=conversation,
                candidate=candidate,
                employee_id=candidate.converted_employee_id_id,
                joined_at=joined,
            )
            Message.objects.create(
                conversation=conversation,
                body=_welcome(purpose, employee, candidate_name),
                is_system=True,
                created_at=now,
            )


def remove_backfilled(apps, schema_editor):
    Conversation = apps.get_model("chat", "Conversation")
    Message = apps.get_model("chat", "Message")
    for conversation in Conversation.objects.filter(purpose__in=[RM, BUDDY]):
        messages = Message.objects.filter(conversation=conversation)
        if messages.exclude(is_system=True).exists() or messages.count() > 1:
            continue
        conversation.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0001_initial"),
        ("onboarding", "0028_exit_tasks"),
        ("recruitment", "0067_candidatehistorysummary_plain_steps"),
    ]

    operations = [migrations.RunPython(backfill, remove_backfilled)]
