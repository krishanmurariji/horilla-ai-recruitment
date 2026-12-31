"""
vertex/teams_notices.py

Ariel HR's notices in Microsoft Teams: every notice that goes to the bell, from any part of the system, is also shown
privately in the person's Teams activity feed by the "Ariel HR" Teams app (Settings > Vertex > Teams Notifications).

* Every bell notice is made with ``notify.send``, and ``on_notify`` listens to that. Vertex notices come through
  ``vertex.notify.notify_employees`` instead, which calls ``queue`` itself because it knows the shorter text for Teams.
  Both only write a row; the sending happens in the background straight after and, for what is left, every minute
  (``run_due``). Nothing here can stop a page from saving, and the bell and the mail never wait for Teams.
* The keys are those of Settings > Microsoft Entra ID, and its user sync says which Microsoft account belongs to whom.
  Someone without a linked account simply gets no Teams notice.
* The notice's row number is sent as Microsoft's ``chainId``: a notice sent again after an unclear answer replaces the
  first one instead of showing twice.
* Teams shows part of a notice on locked phones, so a notice with a reason, a note or a rating in it is sent to Teams in
  a shorter form (``teams=`` in ``notify_employees``); the person reads the rest in Ariel HR.
* A link in a notice must open something inside Teams. It opens the app's own tab (vertex/teams_app.py), which passes
  the person on to the Ariel HR page in their browser and lists all their notices.
"""

import io
import json
import logging
import threading
import time
import uuid
import zipfile
from datetime import timedelta
from urllib.parse import quote, urlsplit

import requests
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from entra_id import graph
from entra_id.models import EntraConfig
from horilla.background_utils import with_db_cleanup
from vertex.models import TeamsNotice, TeamsNoticeMode, TeamsNoticeSetting

logger = logging.getLogger(__name__)

APP_NAME = "Ariel HR"
TAB_ID = "home"
SCOPE = "access_as_user"  # what Teams asks the Azure application for, on behalf of the person
# Microsoft's own ids of the Teams programs that may ask without a question to the person
TEAMS_CLIENTS = (
    ("1fec8e78-bce4-4aaf-ab1b-5451cc387264", _lazy("Teams on a computer or phone")),
    ("5e3ce6c0-2b1f-4285-8d4b-75ee78787346", _lazy("Teams in a browser")),
)
TEXT_LIMIT = 150  # what Teams shows of a line
TIMEOUT = (10, 30)
PAUSE = 0.25  # Microsoft takes 5 notices a second from one company
RUN_SECONDS = 50
CLAIM = timedelta(minutes=5)  # a server that stopped in the middle: tried again after this
MAX_ATTEMPTS = 5
SETUP_RETRY = timedelta(minutes=15)
TOO_OLD = timedelta(hours=24)  # a reminder from yesterday helps nobody
KEEP = timedelta(days=30)
REPEAT = timedelta(minutes=10)  # as the mails: the same notice does not go to the same person twice in a row
# pages whose notices say too much for a locked phone: Teams only says that there is something to read
PRIVATE_PATHS = ("/employee/disciplinary-actions",)

_sending = threading.Lock()  # one background sender per server process, however many notices come at once


class NotSent(Exception):
    """Microsoft refused this notice; asking again will not help."""


class RetryLater(Exception):
    def __init__(self, message, seconds=None):
        super().__init__(message)
        self.seconds = seconds


class SetupProblem(Exception):
    """The keys or the connection: no notice can go out until it is solved."""


# ---------------------------------------------------------------------------
# Taking notices in
# ---------------------------------------------------------------------------


def shorten(text):
    text = " ".join(str(text).split())
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1].rstrip() + "…"


def page_path(path):
    """The address a notice carries, as a path of this site: some are "#" or miss their first slash."""
    path = str(path or "").strip()
    if path.startswith("http"):
        return path
    return "/" + path.lstrip("/#")


def on_notify(sender, recipient=None, verb="", own_teams_notice=False, **kwargs):
    """Receives every ``notify.send``. Never raises."""
    if own_teams_notice:
        return
    try:
        with transaction.atomic():
            if TeamsNoticeSetting.current().mode == TeamsNoticeMode.OFF:
                return
            if isinstance(recipient, Group):
                recipient = recipient.user_set.all()
            elif not isinstance(recipient, (QuerySet, list, tuple, set)):
                recipient = [recipient]
            users = {user.pk for user in recipient if user is not None}
        path = page_path(kwargs.get("redirect"))
        if path.startswith(PRIVATE_PATHS):
            verb = _("You have a private notification in Ariel HR.")
        _queue(Q(employee__employee_user_id__in=users), verb, path)
    except Exception:
        logger.exception("Could not note a notice for Teams")


def queue(employees, text, path):
    """Note this notice for those of ``employees`` who get Teams notices. Never raises."""
    try:
        return _queue(Q(employee_id__in={employee.pk for employee in employees}), text, page_path(path))
    except Exception:
        logger.exception("Could not note a Vertex notice for Teams")
        return 0


def _queue(people, text, path):
    from vertex.notify import site_link

    with transaction.atomic():  # a failure here must not spoil the save it is part of
        setting = TeamsNoticeSetting.current()
        if setting.mode == TeamsNoticeMode.OFF:
            return 0
        ids = set(_linked().filter(people).values_list("employee_id", flat=True))
        if setting.mode == TeamsNoticeMode.TRIAL:
            ids &= set(setting.people.values_list("pk", flat=True))
        text = shorten(text)
        # the address is that of the site the person is on: the background work does not know it
        link = site_link(path)[:500]
        ids -= set(
            TeamsNotice.objects.filter(
                text=text, link=link, employee_id__in=ids, created_at__gte=timezone.now() - REPEAT
            ).values_list("employee_id", flat=True)
        )
        if not ids or not text:
            return 0
        TeamsNotice.objects.bulk_create([TeamsNotice(employee_id=pk, text=text, link=link) for pk in sorted(ids)])
    _start()
    return len(ids)


def _linked():
    from entra_id.models import EntraUserLink

    return EntraUserLink.objects.filter(account_enabled=True, employee__is_active=True)


def _start():
    from django.conf import settings

    from base.mail_helpers import run_in_background

    if getattr(settings, "VERTEX_EMAIL_BACKGROUND", True):
        transaction.on_commit(lambda: None if _sending.locked() else run_in_background(_send_in_background))


@with_db_cleanup
def _send_in_background():
    if not _sending.acquire(blocking=False):
        return  # the sender at work takes these too, or else the job that runs every minute
    try:
        while run_due():  # what came in meanwhile
            pass
    finally:
        _sending.release()


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


def run_due():
    """Send what is waiting; returns how many went out. Several workers may do this at once: each row is claimed."""
    now = timezone.now()
    TeamsNotice.objects.filter(created_at__lt=now - KEEP).delete()
    TeamsNotice.objects.filter(state=TeamsNotice.PENDING, created_at__lt=now - TOO_OLD).update(
        state=TeamsNotice.FAILED, error=_("Given up: it could not be sent within a day.")
    )
    setting = TeamsNoticeSetting.current()
    waiting = TeamsNotice.objects.filter(state=TeamsNotice.PENDING).filter(
        Q(next_try_at=None) | Q(next_try_at__lte=now)
    )
    if setting.mode == TeamsNoticeMode.OFF or not waiting.exists():
        return 0
    started, sent = time.monotonic(), 0
    with requests.Session() as session:
        for pk in list(waiting.order_by("pk").values_list("pk", flat=True)[:1000]):
            if time.monotonic() - started > RUN_SECONDS:
                break
            notice = _claim(pk)
            if notice is None:
                continue
            try:
                sent += _deliver(session, setting, notice)
            except SetupProblem:
                break
            time.sleep(PAUSE)
    return sent


def send_now(notice):
    """Send one notice while the person waits (the test). Its state and error say how it went."""
    claimed = _claim(notice.pk)
    if claimed is not None:
        with requests.Session() as session:
            try:
                _deliver(session, TeamsNoticeSetting.current(), claimed)
            except SetupProblem:
                pass  # kept on the settings
        notice.refresh_from_db()
    return notice


def _claim(pk):
    now = timezone.now()
    claimed = TeamsNotice.objects.filter(pk=pk, state=TeamsNotice.PENDING).filter(
        Q(next_try_at=None) | Q(next_try_at__lte=now)
    ).update(next_try_at=now + CLAIM, attempts=F("attempts") + 1)
    return TeamsNotice.objects.select_related("employee").get(pk=pk) if claimed else None


def _deliver(session, setting, notice):
    """Send a claimed notice and keep what came of it. True when it went out."""
    now = timezone.now()
    try:
        _post(session, setting, notice)
    except SetupProblem as problem:
        _finish(notice, error=str(problem), next_try_at=now + SETUP_RETRY, attempts=notice.attempts - 1)
        TeamsNoticeSetting.objects.filter(pk=setting.pk).update(last_error=str(problem)[:500])
        logger.warning("Notices do not reach Teams: %s", problem)
        raise
    except RetryLater as problem:
        if notice.attempts >= MAX_ATTEMPTS:
            _finish(notice, error=str(problem), state=TeamsNotice.FAILED)
        else:
            seconds = problem.seconds or 60 * 2**notice.attempts
            _finish(notice, error=str(problem), next_try_at=now + timedelta(seconds=seconds))
        return False
    except NotSent as problem:
        _finish(notice, error=str(problem), state=TeamsNotice.FAILED)
        return False
    except Exception:
        logger.exception("Teams notice %s failed", notice.pk)
        _finish(notice, error=_("Something went wrong in Ariel HR. See the server log."), state=TeamsNotice.FAILED)
        return False
    _finish(notice, state=TeamsNotice.SENT, sent_at=now)
    TeamsNoticeSetting.objects.filter(pk=setting.pk).exclude(last_error="").update(last_error="")
    return True


def _finish(notice, error="", next_try_at=None, **fields):
    TeamsNotice.objects.filter(pk=notice.pk).update(error=error[:500], next_try_at=next_try_at, **fields)


def message_body(config, setting, notice):
    parts = urlsplit(notice.link)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    context = quote(json.dumps({"subEntityId": path}), safe="")
    app_id = setting.app_id or manifest_id(config)
    return {
        "topic": {
            "source": "text",
            "value": APP_NAME,
            "webUrl": f"https://teams.microsoft.com/l/entity/{app_id}/{TAB_ID}"
            f"?webUrl={quote(notice.link, safe='')}&label={quote(APP_NAME)}&context={context}&tenantId={config.tenant_id}",
        },
        "activityType": "systemDefault",
        "chainId": notice.pk,
        "previewText": {"content": _("Select to open it in Ariel HR.")},
        "templateParameters": [{"name": "systemDefaultText", "value": notice.text}],
    }


def _post(session, setting, notice):
    config = EntraConfig.current()
    link = _linked().filter(employee_id=notice.employee_id).first()
    if link is None:
        raise NotSent(_("This person has no active Microsoft account linked any more."))
    url = f"{graph.GRAPH}/users/{quote(link.object_id, safe='')}/teamwork/sendActivityNotification"
    body = message_body(config, setting, notice)
    for fresh in (False, True):
        try:
            token = graph.app_token(config, session)
        except graph.EntraError as error:
            raise SetupProblem(str(error)) from error
        try:
            response = session.post(url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT)
        except requests.RequestException as error:
            raise RetryLater(_("Microsoft could not be reached (%(error)s).") % {"error": type(error).__name__}) from error
        if response.status_code not in (401, 403) or fresh:
            break
        graph.forget_token(config)  # a token from before a permission was given lacks it for an hour
    if response.status_code < 300:
        return
    try:
        message = (response.json().get("error") or {}).get("message") or response.reason
    except (ValueError, AttributeError):
        message = response.reason
    answer = _("Microsoft answered %(status)s: %(message)s") % {"status": response.status_code, "message": message or ""}
    if response.status_code == 401:
        raise SetupProblem(answer)
    if response.status_code == 429 or response.status_code >= 500:
        try:
            seconds = min(3600, max(1, int(response.headers.get("Retry-After", ""))))
        except ValueError:
            seconds = None
        raise RetryLater(answer, seconds)
    if response.status_code == 403:
        answer = _("The Ariel HR app is probably not installed in Teams for this person, or IT has not approved it yet.") + " " + answer
    raise NotSent(answer)


# ---------------------------------------------------------------------------
# The app package for IT
# ---------------------------------------------------------------------------


def manifest_id(config):
    """The app's own id: always the same for the same Azure application, so a newer package updates the old one."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"ariel-hr-teams-app:{config.client_id.lower()}"))


def app_uri(config, site):
    """The "Application ID URI" of the Azure application: with it Teams can tell Ariel HR who opened the app."""
    return f"api://{urlsplit(site).netloc}/{config.client_id.lower()}"


def manifest(config, site):
    """``site`` is the https address of Ariel HR, without a slash at the end."""
    return {
        "$schema": "https://developer.microsoft.com/json-schemas/teams/v1.19/MicrosoftTeams.schema.json",
        "manifestVersion": "1.19",
        "version": "1.1.0",
        "id": manifest_id(config),
        "developer": {"name": APP_NAME, "websiteUrl": site, "privacyUrl": site, "termsOfUseUrl": site},
        "name": {"short": APP_NAME, "full": "Ariel HR notifications"},
        "description": {
            "short": "Your Ariel HR notifications in Teams",
            "full": "Shows your own Ariel HR notifications, such as approvals, reviews and reminders, in your Teams "
            "activity feed, and lists them all in the app. Only you see them. Selecting one opens the page in Ariel HR.",
        },
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#1F4E8C",
        "staticTabs": [
            {
                "entityId": TAB_ID,
                "name": APP_NAME,
                "contentUrl": f"{site}{reverse('vertex-teams-open')}",
                "websiteUrl": site,
                "scopes": ["personal"],
            }
        ],
        "validDomains": [urlsplit(site).netloc],
        "webApplicationInfo": {"id": config.client_id, "resource": app_uri(config, site)},
        "authorization": {
            "permissions": {"resourceSpecific": [{"name": "TeamsActivity.Send.User", "type": "Application"}]}
        },
    }


def _icon(size, background, ink):
    """A bell, drawn large and scaled down so its edges are smooth."""
    from PIL import Image, ImageDraw

    big = 768
    image = Image.new("RGBA", (big, big), background)
    draw = ImageDraw.Draw(image)
    draw.ellipse((344, 130, 424, 210), fill=ink)
    draw.pieslice((224, 170, 544, 490), 180, 360, fill=ink)
    draw.rectangle((224, 328, 544, 500), fill=ink)
    draw.polygon([(224, 480), (544, 480), (604, 570), (164, 570)], fill=ink)
    draw.pieslice((324, 560, 444, 670), 0, 180, fill=ink)
    out = io.BytesIO()
    image.resize((size, size), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()


def app_package(config, site):
    """The zip IT uploads in the Teams admin center."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("manifest.json", json.dumps(manifest(config, site), indent=2))
        package.writestr("color.png", _icon(192, (31, 78, 140, 255), (255, 255, 255, 255)))
        package.writestr("outline.png", _icon(32, (255, 255, 255, 0), (255, 255, 255, 255)))
    return out.getvalue()


# ---------------------------------------------------------------------------
# The settings page
# ---------------------------------------------------------------------------


def overview():
    from employee.models import Employee

    week = TeamsNotice.objects.filter(created_at__gte=timezone.now() - timedelta(days=7))
    active = Employee.objects.filter(is_active=True)
    linked = _linked().values("employee_id")
    missing = active.exclude(pk__in=linked).order_by("employee_first_name", "employee_last_name")
    return {
        "active": active.count(),
        "linked": active.filter(pk__in=linked).count(),
        "missing": missing[:10],
        "missing_more": max(0, missing.count() - 10),
        "sent": week.filter(state=TeamsNotice.SENT).count(),
        "waiting": week.filter(state=TeamsNotice.PENDING).count(),
        "failed": week.filter(state=TeamsNotice.FAILED).count(),
        # who and why, never what the notice said
        "failures": week.filter(state=TeamsNotice.FAILED).select_related("employee").order_by("-pk")[:20],
    }
