from horilla.post_only import post_only
import os
from datetime import datetime

from django.apps import apps
from django.contrib import messages
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from base.backends import logger
from horilla.decorators import (
    check_integration_enabled,
    login_required,
    permission_required,
)
from horilla.http.response import HorillaRedirect
from horilla_meet.methods import cloud_credential_for, get_google_credentials
from horilla_meet.models import *


@login_required
def google_authenticate(request):

    cred = cloud_credential_for(request)
    if not cred:
        messages.error(
            request,
            "No Google Cloud Credential is set up for your company. "
            "Add one under Settings > Integrations > Google Meet.",
        )
        return redirect("gmeet-view")

    redirect_uri = request.build_absolute_uri("/meet/auth-callback/")
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": cred.client_id,
                "client_secret": cred.client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://accounts.google.com/o/oauth2/token",
                "redirect_uris": cred.redirect_uri_list,
            }
        },
        scopes=[
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/meetings.space.created",
        ],
        redirect_uri=redirect_uri,
    )

    auth_url, state = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
    )

    request.session["oauth_state"] = state
    # Flow.authorization_url() auto-generates a PKCE code_verifier that
    # only lives on this in-memory Flow instance - the callback request
    # builds a brand-new Flow, so the verifier has to be persisted here
    # (mirroring oauth_state) or Google rejects the token exchange with
    # "Missing code verifier". Mirrors gmail_auth's GoogleApi.oauth_code_verifier.
    request.session["oauth_code_verifier"] = flow.code_verifier
    return redirect(auth_url)


@login_required
def google_auth_callback(request):

    state = request.session.pop("oauth_state", None)
    code_verifier = request.session.pop("oauth_code_verifier", None)
    if not state or state != request.GET.get("state"):
        return HttpResponse("Invalid state", status=400)

    cred = cloud_credential_for(request)
    if not cred:
        messages.error(request, "Google Cloud Credential not found.")
        return redirect("gmeet-view")

    redirect_uri = request.build_absolute_uri("/meet/auth-callback/")
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": cred.client_id,
                "client_secret": cred.client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://accounts.google.com/o/oauth2/token",
                "redirect_uris": cred.redirect_uri_list,
            }
        },
        scopes=[
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/meetings.space.created",
        ],
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
    )

    authorization_response_uri = request.build_absolute_uri()
    # Google requires https in production, but explicitly allows plain
    # http for localhost redirect URIs during local testing - only
    # force-upgrade the scheme when it's not a localhost callback, so
    # local dev (manage.py runserver, no TLS) keeps working. Mirrors
    # gmail_auth.views.gmail_callback's handling of the same issue.
    is_localhost = request.get_host().split(":")[0] in ("localhost", "127.0.0.1")
    if not is_localhost:
        authorization_response_uri = authorization_response_uri.replace(
            "http://", "https://"
        )
    else:
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    # include_granted_scopes="true" above means Google can hand back
    # previously-granted scopes from other clients under the same Cloud
    # project/consent screen (e.g. gmail_auth's gmail.readonly) alongside
    # the ones requested here - oauthlib treats that mismatch as a hard
    # warning-turned-exception unless told to relax the check.
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    flow.fetch_token(authorization_response=authorization_response_uri)

    credentials = flow.credentials
    GoogleCredential.from_google_credentials(request.user.employee_get, credentials)
    messages.success(request, "Successfully authenticated with Google credentials.")

    return redirect("gmeet-view")


@post_only
@login_required
@permission_required("horilla_meet.delete_googlecloudcredential")
def delete_google_credentials(request, obj_id):
    try:
        GoogleCloudCredential.objects.get(id=obj_id).delete()
        messages.success(request, "Google Cloud Credential deleted successfully.")
        return HorillaRedirect(request)
    except GoogleCloudCredential.DoesNotExist:
        messages.error(request, "Google Cloud Credential not found.")
        return HorillaRedirect(request)
    except Exception as e:
        messages.error(request, f"Error deleting Google Cloud Credential: {e}")
        return HorillaRedirect(request)


@login_required
@permission_required("horilla_meet.add_googlemeeting")
@check_integration_enabled(app_name="horilla_meet")
def create_google_meet_link(request):
    google_credetial = GoogleCredential.objects.filter(
        employee_id=request.user.employee_get
    )
    if not google_credetial.exists():
        return redirect("authenticate-gmeet")
    messages.error(request, "Google Credential not found. Please authenticate first.")
    return HttpResponseRedirect(request.META.get("HTTP_REFERER", "/"))


@post_only
@login_required
@permission_required("horilla_meet.delete_googlemeeting")
@check_integration_enabled(app_name="horilla_meet")
def delete_google_meet(request, id):
    meeting = get_object_or_404(GoogleMeeting, id=id)
    try:
        event_id = meeting.event_id
        if event_id:
            credentials = get_google_credentials(request)

            service = build("calendar", "v3", credentials=credentials)
            service.events().delete(calendarId="primary", eventId=event_id).execute()

        meeting.delete()
        messages.success(request, "Google Meet deleted successfully.")
        if request.GET.get("detail_view", False):
            return redirect("gmeet-list-view")
        return HttpResponse("")
    except GoogleMeeting.DoesNotExist:
        messages.error(request, "Google Meeting not found.")
        return HttpResponse("")
    except Exception as e:
        messages.error(request, f"Error deleting Google Meeting: {e}")
        return HttpResponse("")


if apps.is_installed("recruitment"):
    from recruitment.models import InterviewSchedule

    @post_only
    @login_required
    @permission_required("horilla_meet.add_googlemeeting")
    @check_integration_enabled(app_name="horilla_meet")
    def create_inteview_google_meeting(request):
        id = request.GET.get("id")
        try:
            interview = get_object_or_404(InterviewSchedule, id=id)
        except Exception as e:
            logger.error(f"Error fetching interview: {e}")
            return JsonResponse({"error": str(e)}, status=500)

        title = f"Interview for {interview.candidate_id}"
        description = interview.description or f"Interview for {interview.candidate_id}"
        start_time = datetime.combine(
            interview.interview_date, interview.interview_time
        )
        attendees = [employee.get_mail() for employee in interview.employee_id.all()]
        attendees.append(interview.candidate_id.get_email())

        interview_meeting_link = InterviewMeetingLink.objects.filter(
            interview=interview
        ).first()
        if interview_meeting_link:
            meeting_id = interview_meeting_link.meeting.id
        else:
            meeting_id = None

        try:
            meeting, created = GoogleMeeting.objects.update_or_create(
                id=meeting_id,
                defaults={
                    "title": title,
                    "start_time": start_time,
                    "description": description,
                    "attendees": attendees,
                },
            )

            meeting.refresh_from_db()
            if not interview_meeting_link:
                InterviewMeetingLink.objects.create(
                    interview=interview, meeting=meeting
                )

            if created:
                messages.success(request, "Meeting created successfully")
            else:
                messages.success(request, "Meeting updated successfully")

            return JsonResponse({"success": "true"})

        except Exception as e:
            logger.error(f"Error creating/updating Google Meeting: {e}")
            messages.error(f"Error creating/updating Google Meeting: {e}")
            return JsonResponse({"error": str(e)}, status=500)


if apps.is_installed("pms"):
    from pms.models import Meetings

    @post_only
    @login_required
    @permission_required("horilla_meet.add_googlemeeting")
    @check_integration_enabled(app_name="horilla_meet")
    def create_pms_google_meeting(request):
        id = request.GET.get("id")
        try:
            meeting = get_object_or_404(Meetings, id=id)
        except Exception as e:
            logger.error(f"Error fetching interview: {e}")
            return JsonResponse({"error": str(e)}, status=500)

        title = meeting.title
        start_time = meeting.date
        description = f"Meeting for {meeting.title}"
        employees = meeting.employee_id.all() | meeting.manager.all()
        attendees = [employee.get_mail() for employee in employees]

        pms_meeting_link = PmsMeetingLink.objects.filter(meeting=meeting).first()

        if pms_meeting_link:
            meeting_id = pms_meeting_link.google_meeting.id
        else:
            meeting_id = None

        try:
            Gmeeting, created = GoogleMeeting.objects.update_or_create(
                id=meeting_id,
                defaults={
                    "title": title,
                    "start_time": start_time,
                    "description": description,
                    "attendees": attendees,
                },
            )

            Gmeeting.refresh_from_db()
            if not pms_meeting_link:
                PmsMeetingLink.objects.create(meeting=meeting, google_meeting=Gmeeting)

            if created:
                messages.success(request, "Meeting created successfully")
            else:
                messages.success(request, "Meeting updated successfully")

            return JsonResponse({"success": "true"})

        except Exception as e:
            logger.error(f"Error creating/updating Google Meeting: {e}")
            messages.error(f"Error creating/updating Google Meeting: {e}")
            return JsonResponse({"error": str(e)}, status=500)
