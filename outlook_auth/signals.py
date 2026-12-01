from django.db.models.signals import post_save
from django.dispatch import receiver

from horilla.config import logger
from horilla.horilla_middlewares import _thread_locals
from outlook_auth.methods import (
    add_teams_event_attachment,
    create_teams_calendar_event,
    get_azure_api,
    invite_teams_attendees,
    update_teams_calendar_event,
)
from outlook_auth.models import OutlookMeeting


def _create_event_with_files(api, instance, data, files):
    """
    Create the event WITHOUT its attendees, add the files, then add the attendees. Outlook sends the invitation
    when the attendees are added, so one mail carries the meeting link and the files. (A file sent inside the
    create-event request is silently ignored by Microsoft - checked live - so it must go on an existing event.)
    A file Microsoft refuses never stops the meeting: the attendees are invited without it.
    """
    event = create_teams_calendar_event(api, {**data, "attendees": []})
    event_id = event.get("id")
    # remember the event at once, so a later failure is retried as an update and not as a second event
    join_url = (event.get("onlineMeeting") or {}).get("joinUrl", instance.join_url)
    OutlookMeeting.objects.filter(id=instance.id).update(join_url=join_url, event_id=event_id)
    for attachment in files:
        try:
            add_teams_event_attachment(
                api, event_id, attachment["name"], attachment["content"], attachment["content_type"]
            )
        except Exception:
            logger.exception(f"Could not add the file {attachment.get('name')!r} to the Teams event {event_id}")
    return invite_teams_attendees(api, event_id, data["attendees"]) or event


@receiver(post_save, sender=OutlookMeeting)
def handle_outlook_meeting_save(sender, instance, created, **kwargs):
    """
    Handles creation and updates of OutlookMeeting. Mirrors
    horilla_meet.signals.handle_google_meeting_save.
    """
    request = getattr(_thread_locals, "request", None)
    api = get_azure_api(request)
    if not api:
        return

    data = {
        "title": instance.title,
        "description": instance.description,
        "start_time": instance.start_time,
        "duration": instance.duration,
        "attendees": instance.attendees,
        "is_online": instance.is_online,
    }

    # files for the invitation of a NEW event (set by whoever is creating the meeting, for example the candidate's
    # resume on an interview invite); an update of an existing event never re-sends them
    files = (getattr(_thread_locals, "event_attachments", None) or []) if created else []

    try:
        if created and files and data["attendees"]:
            created_event = _create_event_with_files(api, instance, data, files)
        elif created:
            created_event = create_teams_calendar_event(api, data)
        else:
            created_event = update_teams_calendar_event(api, data, instance.event_id)
    except Exception:
        logger.exception(
            f"Error {'creating' if created else 'updating'} Teams calendar "
            f"event for OutlookMeeting {instance.id}"
        )
        raise

    if not created_event:
        # Graph accepted the request but didn't hand back the event body
        # (seen as a transient hiccup - a retry normally succeeds). Don't
        # let it crash the caller, and don't wipe out the join_url/event_id
        # we already had from a previous successful save.
        logger.warning(
            f"Teams calendar API returned an empty response for "
            f"OutlookMeeting {instance.id}; keeping existing join_url/event_id."
        )
        return

    # Graph returns "onlineMeeting": null (not a missing key) for an
    # offline event, so `.get("onlineMeeting", {})` isn't enough - the key
    # is present with a None value, which the `or {}` below catches.
    join_url = (created_event.get("onlineMeeting") or {}).get(
        "joinUrl", instance.join_url
    )
    event_id = created_event.get("id") or instance.event_id
    OutlookMeeting.objects.filter(id=instance.id).update(
        join_url=join_url, event_id=event_id
    )
