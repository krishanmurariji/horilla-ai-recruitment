"""
entra_id/sync.py

The Microsoft Entra ID user sync: it fills in an employee's Work Email with the address of the Microsoft
account IT created for them.

How an account is matched to an employee:
1. an account already linked to an employee (by its Microsoft user ID) stays with that employee;
2. otherwise, one of the account's "Other emails" equals the employee's personal email (the one the
   candidate applied with), ignoring case;
3. otherwise, the account's own address is already the Work Email of exactly one employee who has no account
   yet (people who joined before the sync was used). Sign in with Microsoft matches the same way.

Rules: an empty Work Email is filled in; an equal one is left; a different one is never overwritten,
only reported. Anything ambiguous (one personal email on two employees, two accounts for one employee,
an address that is already someone else's Work Email) is skipped and reported, never guessed.

Speed: Microsoft is read before the database transaction starts (999 users a page); the employees are read
in one query; only changed rows are written, in one transaction.
"""

import logging
import threading
from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from entra_id import graph
from entra_id.models import EntraConfig, EntraSyncRun, EntraUserLink
from horilla.background_utils import with_db_cleanup

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=30)  # a "running" marker older than this belongs to a sync that died
KEEP_RUNS = 100
DETAIL_LIMIT = 200  # rows kept per list in one run's details


# ---------------------------------------------------------------------------
# One sync at a time
# ---------------------------------------------------------------------------


def claim():
    """Take the 'a sync is running' marker in one database update; False when another sync holds it."""
    EntraConfig.current()  # make sure the row exists
    now = timezone.now()
    return bool(
        EntraConfig.objects.filter(pk=1)
        .filter(Q(sync_started_at__isnull=True) | Q(sync_started_at__lt=now - STALE_AFTER))
        .update(sync_started_at=now, last_attempt_at=now)
    )


def release():
    EntraConfig.objects.filter(pk=1).update(sync_started_at=None)


# ---------------------------------------------------------------------------
# Matching (pure: no database writes)
# ---------------------------------------------------------------------------


def _clean(address):
    return (address or "").strip().lower()


def _load_employees():
    from employee.models import Employee

    rows = (
        Employee.objects.entire()
        .filter(is_active=True)
        .values(
            "id",
            "employee_first_name",
            "employee_last_name",
            "email",
            "employee_work_info__email",
            "entra_link__object_id",
        )
    )
    employees = {}
    for row in rows:
        name = " ".join(p for p in (row["employee_first_name"], row["employee_last_name"]) if p)
        employees[row["id"]] = {
            "name": name,
            "personal": _clean(row["email"]),
            "work": _clean(row["employee_work_info__email"]),
            "link": row["entra_link__object_id"],
        }
    return employees


def plan(microsoft_users, employees):
    """
    Decide what the sync would do. Returns a dict with the work-email updates, the links to keep and the
    lists for the report. ``employees`` maps an employee id to name / personal / work / link.
    """
    by_personal = defaultdict(list)
    work_owner = defaultdict(set)
    by_link = {}
    for emp_id, emp in employees.items():
        if emp["personal"]:
            by_personal[emp["personal"]].append(emp_id)
        if emp["work"]:
            work_owner[emp["work"]].add(emp_id)
        if emp["link"]:
            by_link[emp["link"]] = emp_id

    result = {
        "updates": {},  # employee id -> new work email
        "links": {},  # employee id -> microsoft user (dict)
        "updated": [],
        "already_set": 0,
        "different": [],
        "conflicts": [],
        "not_matched": [],
        "microsoft_users": 0,
    }

    def conflict(user, reason):
        result["conflicts"].append({"account": user["address"], "reason": reason})

    accounts = []
    for raw in microsoft_users:
        object_id = (raw.get("id") or "").strip()
        address = _clean(raw.get("mail")) or _clean(raw.get("userPrincipalName"))
        if not object_id or not address:
            continue
        result["microsoft_users"] += 1
        accounts.append(
            {
                "id": object_id,
                "address": address,
                "upn": _clean(raw.get("userPrincipalName")),
                "mail": _clean(raw.get("mail")),
                "enabled": bool(raw.get("accountEnabled", True)),
                "name": (raw.get("displayName") or "").strip(),
                "others": sorted({_clean(o) for o in (raw.get("otherMails") or []) if _clean(o)}),
            }
        )

    # 1. accounts already linked keep their employee (that wins over any Other-emails match)
    claimed = {}  # employee id -> account
    pending = []
    for account in accounts:
        emp_id = by_link.get(account["id"])
        if emp_id is not None:
            claimed[emp_id] = account
        else:
            pending.append(account)

    # 2. the rest are matched on Other emails
    unmatched = []  # (account, why Other emails did not help)
    wanted = defaultdict(list)  # employee id -> accounts asking for it
    for account in pending:
        if not account["others"]:
            unmatched.append((account, _("No Other emails set in Microsoft, and no employee has this Work Email")))
            continue
        matches = sorted({emp_id for other in account["others"] for emp_id in by_personal.get(other, [])})
        if not matches:
            unmatched.append((account, _("No employee has this personal email or Work Email")))
        elif len(matches) > 1:
            names = ", ".join(employees[m]["name"] for m in matches)
            conflict(account, _("Its Other emails match several employees: %(names)s") % {"names": names})
        else:
            wanted[matches[0]].append(account)

    for emp_id, asking in wanted.items():
        name = employees[emp_id]["name"]
        if emp_id in claimed:
            for account in asking:
                conflict(
                    account,
                    _("%(name)s is already linked to %(other)s") % {"name": name, "other": claimed[emp_id]["address"]},
                )
        elif len(asking) > 1:
            for account in asking:
                conflict(account, _("Several Microsoft accounts list the personal email of %(name)s") % {"name": name})
        else:
            claimed[emp_id] = asking[0]

    # 3. people who already have the account's address as their Work Email; two employees with it are not guessed at
    for account, reason in unmatched:
        owners = work_owner.get(account["address"], set())
        emp_id = next(iter(owners)) if len(owners) == 1 else None
        if len(owners) > 1:
            names = ", ".join(employees[m]["name"] for m in sorted(owners))
            conflict(account, _("It is the Work Email of several employees: %(names)s") % {"names": names})
        elif emp_id is None:
            result["not_matched"].append({"account": account["address"], "name": account["name"], "reason": reason})
        elif emp_id in claimed:
            conflict(
                account,
                _("%(name)s is already linked to %(other)s")
                % {"name": employees[emp_id]["name"], "other": claimed[emp_id]["address"]},
            )
        else:
            claimed[emp_id] = account

    # 4. what happens to each matched employee's Work Email
    for emp_id, account in claimed.items():
        emp = employees[emp_id]
        address = account["address"]
        if not emp["work"]:
            owners = work_owner.get(address, set()) - {emp_id}
            if owners:
                other = employees[min(owners)]["name"]
                conflict(account, _("This address is already the Work Email of %(name)s") % {"name": other})
                if emp["link"] == account["id"]:
                    result["links"][emp_id] = account  # an existing link stays; only the Work Email is held back
                continue
            result["updates"][emp_id] = address
            work_owner[address].add(emp_id)
            result["updated"].append({"employee": emp["name"], "work_email": address})
        elif emp["work"] == address:
            result["already_set"] += 1
        else:
            result["different"].append({"employee": emp["name"], "work_email": emp["work"], "microsoft": address})
        result["links"][emp_id] = account
    return result


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _apply(result):
    from employee.models import EmployeeWorkInformation

    now = timezone.now()
    with transaction.atomic():
        for emp_id, address in result["updates"].items():
            work_info, _created = EmployeeWorkInformation.objects.entire().get_or_create(employee_id_id=emp_id)
            work_info.email = address
            work_info.save()

        links = result["links"]
        keep_ids = [account["id"] for account in links.values()]
        # an employee now matched to a different (e.g. re-created) account, and accounts gone from Microsoft
        EntraUserLink.objects.filter(employee_id__in=links.keys()).exclude(object_id__in=keep_ids).delete()
        EntraUserLink.objects.exclude(object_id__in=keep_ids).delete()
        EntraUserLink.objects.bulk_create(
            [
                EntraUserLink(
                    employee_id=emp_id,
                    object_id=account["id"],
                    user_principal_name=account["upn"],
                    mail=account["mail"],
                    account_enabled=account["enabled"],
                    last_seen_at=now,
                )
                for emp_id, account in links.items()
            ],
            update_conflicts=True,
            unique_fields=["object_id"],
            update_fields=["employee", "user_principal_name", "mail", "account_enabled", "last_seen_at"],
            batch_size=500,
        )


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------


def _notify_admins(message):
    """Bell notice to whoever may change the Entra ID settings; once per failure streak."""
    try:
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        from notifications.signals import notify

        perm = Permission.objects.filter(content_type__app_label="entra_id", codename="change_entraconfig").first()
        who = Q(is_superuser=True)
        if perm is not None:
            who |= Q(user_permissions=perm) | Q(groups__permissions=perm)
        users = get_user_model().objects.filter(is_active=True).filter(who).distinct()
        for user in users:
            notify.send(
                user,
                recipient=user,
                verb=_("Microsoft Entra ID sync failed: %(message)s") % {"message": message},
                icon="cloud-offline-outline",
                redirect="/entra/settings/",
                label="Microsoft Entra ID",
            )
    except Exception:  # noqa: BLE001  a notice must never break the sync bookkeeping
        logger.exception("Could not send the Entra ID failure notice")


def run(trigger=EntraSyncRun.MANUAL, user=None, claimed=False):
    """
    One sync. Returns the EntraSyncRun, or None when another sync is already running.
    ``claimed`` is True when the caller (Sync now) has already taken the running marker.
    """
    if not claimed and not claim():
        return None
    config = EntraConfig.current()
    record = EntraSyncRun.objects.create(trigger=trigger, started_by=user if getattr(user, "pk", None) else None)
    try:
        microsoft_users = list(graph.iter_users(config))
        result = plan(microsoft_users, _load_employees())
        _apply(result)
        record.status = EntraSyncRun.PARTIAL if result["conflicts"] else EntraSyncRun.SUCCESS
        record.microsoft_users = result["microsoft_users"]
        record.updated = len(result["updated"])
        record.already_set = result["already_set"]
        record.different = len(result["different"])
        record.conflicts = len(result["conflicts"])
        record.not_matched = len(result["not_matched"])
        record.details = {key: result[key][:DETAIL_LIMIT] for key in ("updated", "different", "conflicts", "not_matched")}
        record.message = _("Microsoft users read: %(count)s. Work Emails filled in: %(updated)s.") % {
            "count": record.microsoft_users,
            "updated": record.updated,
        }
    except graph.EntraError as error:
        record.status = EntraSyncRun.FAILED
        record.message = str(error)[:500]
        record.details = {"microsoft_error": True}
    except Exception:  # noqa: BLE001
        logger.exception("Microsoft Entra ID sync failed")
        record.status = EntraSyncRun.FAILED
        record.message = _("The sync stopped on an unexpected error; it has been logged.")
    finally:
        record.finished_at = timezone.now()
        record.save()
        _finish(config, record)
    return record


def _finish(config, record):
    failed = record.status == EntraSyncRun.FAILED
    fields = {"sync_started_at": None, "last_status": record.status, "last_message": record.message[:500]}
    if not failed:
        fields.update(last_success_at=record.finished_at, failure_notified=False, connection_ok=True)
        if config.connection_ok is not True:
            fields["connection_message"] = ""  # an old failure text no longer applies
    elif record.details.get("microsoft_error"):
        fields.update(connection_ok=False, connection_message=record.message[:500])
    EntraConfig.objects.filter(pk=1).update(**fields)
    if failed and not config.failure_notified:
        EntraConfig.objects.filter(pk=1).update(failure_notified=True)
        _notify_admins(record.message)
    stale = EntraSyncRun.objects.values_list("id", flat=True)[KEEP_RUNS:]
    EntraSyncRun.objects.filter(id__in=list(stale)).delete()


def start_in_background(user):
    """
    Sync now: take the running marker here (so the click gets an honest "already running"), then sync in a
    background thread so the page never waits on Microsoft. Returns False when a sync is already running.
    """
    if not claim():
        return False
    if getattr(settings, "ENTRA_SYNC_IN_BACKGROUND", True):
        threading.Thread(target=with_db_cleanup(run), args=(EntraSyncRun.MANUAL, user, True), daemon=True).start()
    else:
        run(EntraSyncRun.MANUAL, user, claimed=True)
    return True


def is_due(config, now=None):
    if not (config.auto_sync and config.is_configured) or config.is_running:
        return False
    if config.last_attempt_at is None:
        return True
    return (now or timezone.now()) >= config.last_attempt_at + timedelta(hours=config.sync_every_hours)


@with_db_cleanup
def tick():
    """Scheduler job (every 5 minutes): run the automatic sync when it is due. Interval changes need no restart."""
    try:
        if is_due(EntraConfig.current()):
            run(EntraSyncRun.AUTO)
    except Exception:  # noqa: BLE001  the scheduler must keep ticking
        logger.exception("Microsoft Entra ID automatic sync tick failed")
