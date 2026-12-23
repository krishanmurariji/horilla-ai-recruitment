"""
chat/onboarding.py

The chats the system opens by itself:

* When HR finishes Configure Onboarding (stepper.finalize_onboarding), the candidate gets a chat with their
  Reporting Manager and one with their Buddy, each opened by a system message saying who this person is.
  A candidate never needs "Start chats" for these.
* When the Reporting Manager or Buddy is changed after that, the old chat becomes read-only ("... is no
  longer ...") and is kept. The new person gets a fresh chat. Changing back to an earlier person reopens
  their old chat, history included.
* When the candidate becomes an employee, every chat member row of the candidate gets the employee filled
  in (carry_over). Chats, history and unread state stay as they are, and the daily candidate limit stops
  applying.
* An employee can always chat with their own Reporting Manager (from their work information), even without
  "Start chats". The chat is made when they first open it, so nobody gets empty chats.

sync_onboarding_chats is idempotent: finalize, every later save of the stepper's details step and the
backfill migration all call it, and it only changes what is out of step.
"""

import logging

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from chat import services
from chat.models import Conversation, Participant

logger = logging.getLogger(__name__)

PURPOSES = (Conversation.PURPOSE_REPORTING_MANAGER, Conversation.PURPOSE_BUDDY)


def _candidate_name(candidate):
    return candidate.name or _("the new joiner")


def _welcome_text(purpose, employee, candidate_name):
    if purpose == Conversation.PURPOSE_REPORTING_MANAGER:
        return _(
            "%(employee)s is %(candidate)s's Reporting Manager. Use this chat for questions about the role, "
            "the team and joining."
        ) % {"employee": employee.get_full_name(), "candidate": candidate_name}
    return _(
        "%(employee)s is %(candidate)s's Onboarding Buddy, the go-to person for everyday questions about "
        "settling in."
    ) % {"employee": employee.get_full_name(), "candidate": candidate_name}


def _closed_text(purpose, employee, candidate_name):
    if purpose == Conversation.PURPOSE_REPORTING_MANAGER:
        return _("%(employee)s is no longer %(candidate)s's Reporting Manager. This chat is kept for reference.") % {
            "employee": employee.get_full_name(), "candidate": candidate_name,
        }
    return _("%(employee)s is no longer %(candidate)s's Buddy. This chat is kept for reference.") % {
        "employee": employee.get_full_name(), "candidate": candidate_name,
    }


def _purpose_chats(purpose, person_q, employee=None):
    """
    The purpose chats of one person (person_q matches their Participant row: by candidate, or by employee),
    optionally only those with this employee as the other member.
    """
    member_ids = Participant.objects.filter(person_q).values("conversation_id")
    chats = Conversation.objects.filter(purpose=purpose, pk__in=member_ids)
    if employee is not None:
        chats = chats.filter(pk__in=Participant.objects.filter(employee=employee).values("conversation_id"))
    return chats


def _candidate_q(candidate):
    from django.db.models import Q

    return Q(candidate=candidate)


@transaction.atomic
def _open_chat(purpose, employee, candidate=None, person_employee=None, welcome=None, company=None):
    """
    Open the purpose chat between ``employee`` (the RM / Buddy) and a candidate or an employee, or reopen
    the read-only one they already had. Returns (conversation, created_or_reopened).
    """
    from django.db.models import Q

    person_q = Q(candidate=candidate) if candidate is not None else Q(employee=person_employee)
    existing = (
        _purpose_chats(purpose, person_q, employee).select_for_update().order_by("read_only", "-last_message_at").first()
    )
    if existing is not None:
        if not existing.read_only:
            return existing, False
        existing.read_only = False
        existing.read_only_reason = ""
        existing.save(update_fields=["read_only", "read_only_reason"])
        for participant in existing.participants.all():
            if participant.left_at is not None:
                participant.left_at = None
                participant.save(update_fields=["left_at"])
        if welcome:
            services._system_message(existing, welcome)
        services._announce(existing, "conversation")
        return existing, True
    conversation = Conversation.objects.create(
        kind=Conversation.DIRECT,
        purpose=purpose,
        company=company,
    )
    now = services.join_time()
    Participant.objects.create(conversation=conversation, employee=employee, joined_at=now)
    if candidate is not None:
        Participant.objects.create(
            conversation=conversation,
            candidate=candidate,
            employee=candidate.converted_employee_id,
            joined_at=now,
        )
    else:
        Participant.objects.create(conversation=conversation, employee=person_employee, joined_at=now)
    if welcome:
        services._system_message(conversation, welcome)
    services._announce(conversation, "conversation")
    return conversation, True


def _close_chat(conversation, reason):
    if conversation.read_only:
        return
    conversation.read_only = True
    conversation.read_only_reason = reason[:200]
    conversation.save(update_fields=["read_only", "read_only_reason"])
    services._system_message(conversation, reason)
    services._announce(conversation, "conversation")


# --------------------------------------------------------------------------
# onboarding: candidate <-> Reporting Manager / Buddy
# --------------------------------------------------------------------------


@transaction.atomic
def sync_onboarding_chats(candidate):
    """
    Bring the candidate's Reporting Manager and Buddy chats in line with their onboarding details. Does
    nothing until the configuration has been finalized, or for a rejected candidate (their chats stay
    frozen).
    """
    detail = getattr(candidate, "onboarding_detail", None)
    if detail is None or detail.configuration_finalized_at is None:
        return []
    if candidate.canceled:
        return []
    company = getattr(candidate.recruitment_id, "company_id", None)
    name = _candidate_name(candidate)
    wanted = {
        Conversation.PURPOSE_REPORTING_MANAGER: detail.reporting_manager_id,
        Conversation.PURPOSE_BUDDY: detail.buddy_id,
    }
    # the same person as both: the Reporting Manager chat covers it
    if wanted[Conversation.PURPOSE_BUDDY] is not None and wanted[Conversation.PURPOSE_BUDDY] == wanted[Conversation.PURPOSE_REPORTING_MANAGER]:
        wanted[Conversation.PURPOSE_BUDDY] = None
    changed = []
    for purpose, employee in wanted.items():
        # close the chats with anyone who no longer holds the role
        for conversation in _purpose_chats(purpose, _candidate_q(candidate)).filter(read_only=False):
            other = conversation.participants.exclude(candidate=candidate).select_related("employee").first()
            if other is None or employee is None or other.employee_id != employee.pk:
                if other is not None and other.employee is not None:
                    _close_chat(conversation, _closed_text(purpose, other.employee, name))
                    changed.append(conversation)
        if employee is not None and employee.is_active:
            conversation, opened = _open_chat(
                purpose, employee, candidate=candidate,
                welcome=_welcome_text(purpose, employee, name), company=company,
            )
            if opened:
                changed.append(conversation)
    return changed


def sync_onboarding_chats_safely(candidate):
    """For the onboarding views: chat trouble must never stop HR saving onboarding."""
    try:
        return sync_onboarding_chats(candidate)
    except Exception:
        logger.exception("chat: could not set up the onboarding chats of candidate %s", candidate.pk)
        return []


# --------------------------------------------------------------------------
# candidate -> employee
# --------------------------------------------------------------------------


@transaction.atomic
def carry_over(candidate):
    """
    The candidate became an employee: their chat member rows get the employee as well, so the employee sees
    the same chats with the same history. One-to-one chats keyed on the candidate move to the employee's key
    unless the employee already has a chat with that person (then both stay, the older one keyed as it was).
    Returns how many member rows were linked.
    """
    employee_id = candidate.converted_employee_id_id
    if not employee_id:
        return 0
    rows = list(Participant.objects.filter(candidate=candidate, employee__isnull=True).select_related("conversation"))
    if not rows:
        return 0
    Participant.objects.filter(pk__in=[r.pk for r in rows]).update(employee_id=employee_id)
    old_key, new_key = f"c{candidate.pk}", f"e{employee_id}"
    for row in rows:
        conversation = row.conversation
        if conversation.direct_key and old_key in conversation.direct_key.split(":"):
            other = [k for k in conversation.direct_key.split(":") if k != old_key]
            key = services._direct_key(new_key, other[0]) if other else None
            if key and not Conversation.objects.filter(direct_key=key).exists():
                Conversation.objects.filter(pk=conversation.pk).update(direct_key=key)
    keys = set()
    for row in rows:
        keys.update(services._member_keys(row.conversation))
    keys.add(new_key)
    conversation_ids = [r.conversation_id for r in rows]
    transaction.on_commit(lambda: [services.realtime.notify(keys, "conversation", cid) for cid in conversation_ids])
    return len(rows)


def carry_over_safely(candidate):
    try:
        return carry_over(candidate)
    except Exception:
        logger.exception("chat: could not move the chats of candidate %s to their employee", candidate.pk)
        return 0


def carry_over_for_employee(employee):
    """Link any chats of candidates who became this employee (catches conversions made with .update())."""
    from recruitment.models import Candidate

    if not Participant.objects.filter(employee__isnull=True, candidate__converted_employee_id=employee).exists():
        return 0
    linked = 0
    for candidate in Candidate.objects.entire().filter(converted_employee_id=employee):
        linked += carry_over_safely(candidate)
    return linked


# --------------------------------------------------------------------------
# employees: their own Reporting Manager
# --------------------------------------------------------------------------


def reporting_manager_of(employee):
    info = getattr(employee, "employee_work_info", None)
    manager = getattr(info, "reporting_manager_id", None)
    if manager is None or not manager.is_active or manager.pk == employee.pk:
        return None
    return manager


def rm_suggestion(actor):
    """The employee's Reporting Manager when they have no open chat with them yet (shown at the top of the list)."""
    if actor is None or actor.is_candidate:
        return None
    from django.db.models import Q

    manager = reporting_manager_of(actor.employee)
    if manager is None:
        return None
    open_chat = _purpose_chats(
        Conversation.PURPOSE_REPORTING_MANAGER, Q(employee=actor.employee, left_at__isnull=True), manager
    ).filter(read_only=False)
    return None if open_chat.exists() else manager


@transaction.atomic
def open_rm_chat(actor):
    """The employee opens the chat with their Reporting Manager; no permission needed."""
    if actor is None or actor.is_candidate:
        raise services.ChatError(_("You do not have permission to do this."))
    manager = reporting_manager_of(actor.employee)
    if manager is None:
        raise services.ChatError(_("You have no Reporting Manager set."))
    conversation, _created = _open_chat(
        Conversation.PURPOSE_REPORTING_MANAGER, manager, person_employee=actor.employee,
        company=actor.company(),
    )
    return conversation


def reporting_manager_changed(employee, previous_manager):
    """
    An employee's Reporting Manager changed in their work information: the open chat with the previous one
    becomes read-only. The new one is offered at the top of the list (opened when the employee wants).
    """
    from django.db.models import Q

    if previous_manager is None:
        return
    for conversation in _purpose_chats(
        Conversation.PURPOSE_REPORTING_MANAGER, Q(employee=employee), previous_manager
    ).filter(read_only=False):
        _close_chat(
            conversation,
            _("%(manager)s is no longer %(employee)s's Reporting Manager. This chat is kept for reference.")
            % {"manager": previous_manager.get_full_name(), "employee": employee.get_full_name()},
        )


def purpose_label(conversation, member, holder_id):
    """
    The tag on a Reporting Manager / Buddy chat, seen by ``member``. ``holder_id`` is the Participant id of
    the Reporting Manager / Buddy: always the first member _open_chat adds.
    """
    if conversation.purpose == Conversation.PURPOSE_REPORTING_MANAGER:
        return _("Your reportee") if member.pk == holder_id else _("Your Reporting Manager")
    if conversation.purpose == Conversation.PURPOSE_BUDDY:
        return _("You are their Buddy") if member.pk == holder_id else _("Your Buddy")
    return ""
