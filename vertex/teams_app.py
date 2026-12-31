"""
vertex/teams_app.py

What people see when they open the "Ariel HR" app inside Microsoft Teams: all their own bell notices, from every part of
the system, which they can read, filter and open.

* ``open_page`` is public and holds no data. Browsers keep the Ariel HR sign-in away from a page shown inside Teams, so
  its script asks Teams for a token that says who is there and sends it with each call.
* ``feed`` and ``mark_read`` check that token (Microsoft's signature, this company, this application, not expired) and
  find the person as "Sign in with Microsoft" does. A person only ever reaches their own notices, as in the bell, so
  there is no permission to give. The calls ignore cookies, which is why they need no CSRF token.
"""

import logging
from functools import wraps

import jwt
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from entra_id import graph, signin
from entra_id.models import EntraConfig
from vertex import teams_notices
from vertex.models import TeamsNoticeMode, TeamsNoticeSetting

logger = logging.getLogger(__name__)

PAGE_SIZE = 30
RECENT = 300  # the filters offered are those of the latest notices

# where Teams may show the tab (Microsoft's list for personal tabs)
FRAME_ANCESTORS = (
    "frame-ancestors https://teams.microsoft.com https://*.teams.microsoft.com https://*.cloud.microsoft "
    "https://*.microsoft365.com https://*.office.com"
)

# key, label, how the address of its pages starts. The first that fits counts, so the narrower ones come first.
AREAS = (
    ("requests", _lazy("Shift & work type"), ("/employee/shift-request", "/employee/work-type-request", "/shift-request", "/work-type-request")),
    ("leave", _lazy("Leave"), ("/leave/",)),
    ("attendance", _lazy("Attendance"), ("/attendance/",)),
    ("payroll", _lazy("Payroll"), ("/payroll",)),
    ("vertex", _lazy("Vertex"), ("/vertex/",)),
    ("performance", _lazy("Performance"), ("/pms/",)),
    ("recruitment", _lazy("Recruitment"), ("/recruitment/",)),
    ("onboarding", _lazy("Onboarding"), ("/onboarding/",)),
    ("offboarding", _lazy("Offboarding"), ("/offboarding/",)),
    ("helpdesk", _lazy("Help desk"), ("/helpdesk/",)),
    ("asset", _lazy("Assets"), ("/asset/",)),
    ("project", _lazy("Projects"), ("/project/",)),
    ("employee", _lazy("Employee"), ("/employee/",)),
)
OTHER = ("general", _lazy("General"))


class NotAllowed(Exception):
    """Why the notices are not shown, as a sentence for the person."""


# ---------------------------------------------------------------------------
# Who is there
# ---------------------------------------------------------------------------


def _claims(config, token, host):
    """What a genuine token of this company for this application says. Teams' tokens come in two versions."""
    client = config.client_id.lower()
    tenant = config.tenant_id.lower()
    try:
        key = signin._jwks(config.tenant_id).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=[client, f"api://{client}", f"api://{host}/{client}"],
            options={"require": ["exp", "iat", "aud", "iss"]},
            leeway=120,
        )
    except jwt.PyJWTError as error:
        logger.warning("Teams token rejected: %s", error)
        raise NotAllowed(_("Microsoft's answer could not be verified. Please close the app and open it again.")) from error
    issuers = {f"{graph.LOGIN}/{tenant}/v2.0", f"https://sts.windows.net/{tenant}/"}
    if (claims.get("tid") or "").lower() != tenant or (claims["iss"] or "").lower() not in issuers:
        raise NotAllowed(_("This Microsoft account belongs to another organisation."))
    if teams_notices.SCOPE not in (claims.get("scp") or "").split() or not claims.get("oid"):
        raise NotAllowed(_("Microsoft's answer could not be verified. Please close the app and open it again."))
    return claims


def _person(request):
    if TeamsNoticeSetting.current().mode == TeamsNoticeMode.OFF:
        raise NotAllowed(_("Teams notifications are switched off at the moment."))
    config = EntraConfig.current()
    kind, _space, token = request.headers.get("Authorization", "").partition(" ")
    if kind.lower() != "bearer" or not token.strip() or not config.is_configured:
        raise NotAllowed(_("Open this page from the Ariel HR app in Teams."))
    claims = _claims(config, token.strip(), request.get_host().lower())
    try:
        # only names Microsoft vouches for: an "email" in a token may be anything
        employee = signin.find_employee(
            {"oid": claims["oid"], "preferred_username": claims.get("preferred_username") or claims.get("upn")}
        )
    except signin.SignInError as error:
        raise NotAllowed(str(error)) from error
    user = employee.employee_user_id
    if user is None or not user.is_active or not employee.is_active:
        raise NotAllowed(_("This account is archived. Please contact the manager for more information."))
    return employee, user


def for_teams_user(view):
    """``view(request, employee, user)`` for the person whose Teams this is; a 401 with the reason for anyone else."""

    @csrf_exempt
    @never_cache
    @wraps(view)
    def wrapped(request):
        try:
            employee, user = _person(request)
        except NotAllowed as error:
            return JsonResponse({"error": str(error)}, status=401)
        return view(request, employee, user)

    return wrapped


# ---------------------------------------------------------------------------
# The notices
# ---------------------------------------------------------------------------


def _redirect(notice):
    return (notice.data or {}).get("redirect") if isinstance(notice.data, dict) else ""


def area_of(path):
    path = teams_notices.page_path(path)
    return next((key for key, _label, starts in AREAS if path.startswith(starts)), OTHER[0])


def _name(actor):
    """Whom the bell names too; the system's own user has no employee record and is not named."""
    return actor.get_full_name() if getattr(actor, "employee_first_name", "") else ""


def _shown(notice):
    data = notice.data if isinstance(notice.data, dict) else {}
    return {
        "id": notice.pk,
        "text": notice.verb,
        "by": str(data.get("label") or _name(notice.actor)),
        "at": notice.timestamp.isoformat(),
        "unread": notice.unread,
        "area": area_of(data.get("redirect")),
        "path": teams_notices.page_path(data.get("redirect")),
    }


@require_GET
@for_teams_user
def feed(request, employee, user):
    """The latest notices, or the ones before ``before``; ``unread=1`` and ``area=leave`` narrow them down."""
    mine = user.notifications.filter(deleted=False)
    recent = [area_of(redirect) for redirect in mine.order_by("-pk").values_list("data__redirect", flat=True)[:RECENT]]
    labels = [(key, label) for key, label, _starts in AREAS] + [OTHER]
    rows = mine
    if request.GET.get("unread") == "1":
        rows = rows.filter(unread=True)
    try:
        rows = rows.filter(pk__lt=int(request.GET["before"]))
    except (KeyError, ValueError):
        pass
    area = request.GET.get("area")
    if area in dict(labels):
        rows = _in_area(rows, area)
    rows = list(rows.order_by("-pk").prefetch_related("actor")[: PAGE_SIZE + 1])
    return JsonResponse({
        "name": employee.employee_first_name,
        "unread": mine.filter(unread=True).count(),
        "areas": [{"key": key, "label": str(label)} for key, label in labels if key in recent],
        "items": [_shown(notice) for notice in rows[:PAGE_SIZE]],
        "more": len(rows) > PAGE_SIZE,
    })


def _in_area(rows, area):
    """The same division as ``area_of``, asked of the database."""
    before = Q()
    for key, _label, starts in AREAS:
        fits = Q()
        for start in starts:
            fits |= Q(data__redirect__startswith=start) | Q(data__redirect__startswith=start[1:])
        if key == area:
            return rows.filter(fits).exclude(before) if before else rows.filter(fits)
        before |= fits
    return rows.exclude(pk__in=rows.filter(before).values("pk"))


@for_teams_user
@require_POST
def mark_read(request, employee, user):
    """``id`` one notice, ``path`` the ones about a page (opened from the activity feed), ``all=1`` every one."""
    mine = user.notifications.filter(deleted=False, unread=True)
    if request.POST.get("all") == "1":
        mine.update(unread=False)
    elif request.POST.get("path"):
        mine.filter(data__redirect=request.POST["path"]).update(unread=False)
    elif request.POST.get("id", "").isdecimal():
        mine.filter(pk=int(request.POST["id"][:18])).update(unread=False)
    return JsonResponse({"unread": user.notifications.filter(deleted=False, unread=True).count()})


@xframe_options_exempt
def open_page(request):
    response = render(request, "vertex/teams_open.html")
    response["Content-Security-Policy"] = FRAME_ANCESTORS
    return response
