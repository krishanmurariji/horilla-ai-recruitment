"""
chat/access.py

Who is chatting, and what they may do.

The person using chat (the "actor") is an employee (a logged-in user) or a candidate (logged in to the
portal, kept in the session as ``candidate_id``). A logged-in employee always wins over a candidate id that
may also be in the same browser's session.

Rules:
* Starting a one-to-one chat (and searching people) needs ``chat.change_startchat``. The people found are
  active employees and candidates of the starter's own company. Candidates never get it: a candidate can
  only reply in chats someone opened with them.
* Creating a group needs ``chat.change_creategroupchat``. Group admins (its creator, or whoever they make
  admin) add and remove members, picked from the same people as above. ``chat.change_moderatechat`` can
  manage any group and delete any message.
* Everyone may read and reply in a conversation they are an active member of, unless it is read-only, the
  other person in a one-to-one chat is gone (inactive employee, rejected candidate), or a candidate has used
  up their daily messages.
"""

from dataclasses import dataclass

from django.db.models import Q

PERM_START = "chat.change_startchat"
PERM_GROUP = "chat.change_creategroupchat"
PERM_MODERATE = "chat.change_moderatechat"
PERM_VIEW_SETTINGS = "chat.view_chatsetting"
PERM_CHANGE_SETTINGS = "chat.change_chatsetting"


@dataclass(frozen=True)
class Actor:
    employee: object = None
    candidate: object = None
    user: object = None

    @property
    def is_candidate(self):
        return self.employee is None

    @property
    def key(self):
        """The websocket group and identity key: e<employee id> or c<candidate id>."""
        return f"e{self.employee.pk}" if self.employee else f"c{self.candidate.pk}"

    def has_perm(self, perm):
        return bool(self.user is not None and self.employee is not None and self.user.has_perm(perm))

    def company(self):
        if self.employee is not None:
            return self.employee.get_company()
        recruitment = getattr(self.candidate, "recruitment_id", None)
        return getattr(recruitment, "company_id", None)

    def participant_filter(self, prefix=""):
        """Q matching this person's Participant rows (a converted candidate's rows carry both ids)."""
        if self.employee is not None:
            return Q(**{f"{prefix}employee": self.employee})
        return Q(**{f"{prefix}candidate": self.candidate})


def actor_from_request(request):
    """The person chatting, or None when nobody usable is logged in."""
    from employee.models import Employee
    from recruitment.models import Candidate

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        employee = Employee.objects.entire().filter(employee_user_id=user).first()
        if employee is not None and employee.is_active:
            # chats of a candidate who became this employee by a path that fired no signal
            from chat.onboarding import carry_over_for_employee

            carry_over_for_employee(employee)
            return Actor(employee=employee, user=user)
        return None
    candidate_id = request.session.get("candidate_id") if hasattr(request, "session") else None
    if candidate_id:
        candidate = Candidate.objects.entire().filter(pk=candidate_id).select_related("recruitment_id").first()
        if candidate is not None and candidate_usable(candidate):
            return Actor(candidate=candidate)
    return None


def candidate_usable(candidate):
    """A rejected (cancelled) or deactivated candidate's chats are frozen."""
    return bool(candidate.is_active and not candidate.canceled)


def can_start_chats(actor):
    return actor is not None and actor.has_perm(PERM_START)


def can_create_groups(actor):
    return actor is not None and actor.has_perm(PERM_GROUP)


def can_moderate(actor):
    return actor is not None and actor.has_perm(PERM_MODERATE)


def membership(actor, conversation):
    """The actor's active Participant row in the conversation, or None."""
    if actor is None:
        return None
    return (
        conversation.participants.filter(actor.participant_filter(), left_at__isnull=True)
        .select_related("employee", "candidate")
        .first()
    )


def can_manage_group(actor, conversation, member=None):
    """Rename the group and add or remove its members."""
    if conversation.kind != conversation.GROUP or actor is None or actor.is_candidate:
        return False
    if can_moderate(actor):
        return True
    member = member if member is not None else membership(actor, conversation)
    return bool(member and member.is_admin)


def can_delete_message(actor, message, member=None):
    if actor is None or message.is_system or message.is_deleted:
        return False
    if can_moderate(actor):
        return True
    member = member if member is not None else membership(actor, message.conversation)
    return bool(member and message.sender_id == member.pk)


def reachable_people(actor, query="", limit=20, candidates_only=False):
    """
    The employees and candidates this actor may add to a chat: active, of the actor's company (when the
    actor has one), never the actor themself. Candidates who became employees show up as the employee only.
    candidates_only: no employees, and room for more candidates (the people picker's "Candidates only" switch).
    """
    from employee.models import Employee
    from recruitment.models import Candidate

    company = actor.company()
    # entire(): the managers would otherwise also narrow to the company picked in the top bar
    employees = Employee.objects.entire().filter(is_active=True)
    candidates = Candidate.objects.entire().filter(is_active=True, canceled=False, converted_employee_id__isnull=True)
    if company is not None:
        employees = employees.filter(employee_work_info__company_id=company)
        candidates = candidates.filter(recruitment_id__company_id=company)
    if actor.employee is not None:
        employees = employees.exclude(pk=actor.employee.pk)
    query = (query or "").strip()
    if query:
        parts = query.split()
        for part in parts:
            employees = employees.filter(
                Q(employee_first_name__icontains=part)
                | Q(employee_last_name__icontains=part)
                | Q(email__icontains=part)
            )
            candidates = candidates.filter(Q(name__icontains=part) | Q(email__icontains=part))
    employees = employees.select_related("employee_work_info__job_position_id").order_by(
        "employee_first_name", "employee_last_name"
    )
    candidates = candidates.select_related("recruitment_id").order_by("name")
    if candidates_only:
        return [], list(candidates[: limit * 3])
    return list(employees[:limit]), list(candidates[:limit])


def person_reachable(actor, employee=None, candidate=None):
    """True when this employee / candidate is one the actor may add (same rules as reachable_people)."""
    company = actor.company()
    if employee is not None:
        if not employee.is_active or (actor.employee and employee.pk == actor.employee.pk):
            return False
        return company is None or employee.get_company() == company
    if candidate is not None:
        if not candidate_usable(candidate) or candidate.converted_employee_id_id:
            return False
        return company is None or getattr(candidate.recruitment_id, "company_id", None) == company
    return False
