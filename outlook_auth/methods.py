"""
outlook_auth/methods.py
"""

import base64
import logging
from datetime import timedelta

from django.conf import settings

logger = logging.getLogger(__name__)


def sec_to_hm(seconds):
    """
    this method is used to formate seconds to H:M and return it
    args:
        seconds : seconds
    """

    hour = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    seconds = int((seconds % 3600) % 60)
    return f"{hour:02d}:{minutes:02d}"


def get_azure_api(request):
    """
    Returns the AzureApi row that should be used for the currently
    selected company (falling back to whichever is marked primary),
    mirroring the lookup already used by outlook_login/send_outlook_email.
    """
    from outlook_auth.models import AzureApi

    selected_company = request.session.get("selected_company") if request else None
    if not selected_company or selected_company == "all":
        return AzureApi.objects.filter(is_primary=True).first()
    return AzureApi.objects.filter(company=selected_company).first()


def _teams_event_body(data, include_online=True):
    attendees = data["attendees"]
    body = {
        "subject": data["title"],
        "body": {"contentType": "HTML", "content": data["description"]},
        "start": {
            "dateTime": data["start_time"].isoformat(),
            "timeZone": settings.TIME_ZONE,
        },
        "end": {
            "dateTime": (
                data["start_time"] + timedelta(minutes=data["duration"])
            ).isoformat(),
            "timeZone": settings.TIME_ZONE,
        },
        "attendees": [
            {"emailAddress": {"address": mail}, "type": "required"}
            for mail in attendees
        ],
    }
    if include_online and data.get("is_online", True):
        body["isOnlineMeeting"] = True
        body["onlineMeetingProvider"] = "teamsForBusiness"
    return body


def create_teams_calendar_event(api, data):
    """
    Create an Outlook calendar event with a Teams meeting attached, via
    Microsoft Graph. Requires the Calendars.ReadWrite scope to have been
    consented to on `api`. Mirrors horilla_meet.methods.create_calendar_event.
    """
    from outlook_auth.views import get_valid_oauth_session

    oauth = get_valid_oauth_session(api)
    response = oauth.post(
        f"{api.outlook_api_endpoint}/me/events", json=_teams_event_body(data)
    )
    response.raise_for_status()
    return response.json()


# Microsoft's documented limit for a file added in one request is "under 3 MB"; bigger files (up to 150 MB)
# go through an upload session. Checked live: a file sent inside the create-event request is silently ignored,
# so a file is always added to an event that already exists.
SINGLE_REQUEST_ATTACHMENT_BYTES = 3 * 1024 * 1024 - 64 * 1024
UPLOAD_CHUNK_BYTES = 3_000_000  # Microsoft recommends under 4 MB per request


def add_teams_event_attachment(api, event_id, name, content, content_type="application/octet-stream"):
    """
    Add one file to an existing event (it travels with the invitation the attendees get). Under 3 MB it is one
    request; bigger files use an upload session. Raises if Microsoft refuses the file.
    """
    import requests

    from outlook_auth.views import get_valid_oauth_session

    oauth = get_valid_oauth_session(api)
    base = f"{api.outlook_api_endpoint}/me/events/{event_id}/attachments"
    if len(content) <= SINGLE_REQUEST_ATTACHMENT_BYTES:
        response = oauth.post(
            base,
            json={
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": name,
                "contentType": content_type,
                "contentBytes": base64.b64encode(content).decode("ascii"),
            },
        )
        response.raise_for_status()
        return
    session = oauth.post(
        f"{base}/createUploadSession",
        json={"AttachmentItem": {"attachmentType": "file", "name": name, "size": len(content), "contentType": content_type}},
    )
    session.raise_for_status()
    upload_url = session.json()["uploadUrl"]
    total = len(content)
    for start in range(0, total, UPLOAD_CHUNK_BYTES):
        part = content[start : start + UPLOAD_CHUNK_BYTES]
        # the upload address is already authorised: no sign-in header is sent to it
        response = requests.put(
            upload_url,
            data=part,
            headers={
                "Content-Length": str(len(part)),
                "Content-Range": f"bytes {start}-{start + len(part) - 1}/{total}",
                "Content-Type": "application/octet-stream",
            },
            timeout=120,
        )
        response.raise_for_status()


def update_teams_calendar_event(api, data, event_id=None):
    """
    Updates an existing Teams calendar event. Mirrors
    horilla_meet.methods.update_calendar_event.

    The online-meeting properties are sent only when the event needs to CHANGE between online and offline.
    Checked live: sending isOnlineMeeting/onlineMeetingProvider again on an event that already has its Teams
    meeting removes the Teams meeting (the join link is lost), so a reschedule would have dropped the link.
    """
    if not event_id:
        raise Exception("Cannot update event: event_id is missing.")

    from outlook_auth.views import get_valid_oauth_session

    oauth = get_valid_oauth_session(api)
    url = f"{api.outlook_api_endpoint}/me/events/{event_id}"
    body = _teams_event_body(data, include_online=False)
    wanted_online = bool(data.get("is_online", True))
    try:
        current = oauth.get(url, params={"$select": "isOnlineMeeting"})
        is_online_now = bool(current.json().get("isOnlineMeeting")) if current.ok else wanted_online
    except Exception:  # cannot tell: leave the online meeting as it is
        is_online_now = wanted_online
    if wanted_online != is_online_now:
        body["isOnlineMeeting"] = wanted_online
        if wanted_online:
            body["onlineMeetingProvider"] = "teamsForBusiness"
    response = oauth.patch(url, json=body)
    response.raise_for_status()
    return response.json()


def invite_teams_attendees(api, event_id, attendees):
    """
    Add the attendees to an existing event; Outlook sends the invitation now. Only the attendees are sent, so
    the event keeps its Teams meeting and any files already on it.
    """
    from outlook_auth.views import get_valid_oauth_session

    oauth = get_valid_oauth_session(api)
    response = oauth.patch(
        f"{api.outlook_api_endpoint}/me/events/{event_id}",
        json={"attendees": [{"emailAddress": {"address": mail}, "type": "required"} for mail in attendees]},
    )
    response.raise_for_status()
    return response.json()


def delete_teams_calendar_event(api, event_id):
    """
    Cancels an existing Teams calendar event. Deleting an event you
    organized is what makes Outlook send attendees its own "Canceled:"
    notification - there's no separate cancellation email to compose.
    """
    if not event_id:
        raise Exception("Cannot cancel event: event_id is missing.")

    from outlook_auth.views import get_valid_oauth_session

    oauth = get_valid_oauth_session(api)
    response = oauth.delete(f"{api.outlook_api_endpoint}/me/events/{event_id}")
    if response.status_code == 404:
        # Already gone (deleted directly in Outlook, etc.) - nothing to do.
        return
    response.raise_for_status()
