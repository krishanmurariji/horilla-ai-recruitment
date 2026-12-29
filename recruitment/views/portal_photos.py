"""
The candidate portal's photos (see recruitment/portal_photos.py): the candidate adds or changes their own
photo, and the portal shows the candidate's photo and the photos of the people they deal with.
"""

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_GET, require_http_methods

from base.image_utils import MAX_PROFILE_IMAGE_SIZE
from employee.models import Employee
from recruitment import portal_photos
from recruitment.models import Candidate


class PortalPhotoForm(forms.Form):
    photo = forms.ImageField(
        error_messages={
            "required": _("Choose a picture."),
            "invalid_image": _("That file is not a picture. Choose a JPG, PNG, GIF or WEBP picture."),
        }
    )

    def clean_photo(self):
        photo = self.cleaned_data["photo"]
        extension = photo.name.rsplit(".", 1)[-1].lower() if "." in photo.name else ""
        if extension not in portal_photos.IMAGE_TYPES:
            raise ValidationError(_("Choose a JPG, PNG, GIF or WEBP picture."))
        if photo.size > MAX_PROFILE_IMAGE_SIZE:
            raise ValidationError(
                _("The picture is too big. Choose one under %(limit)s MB.")
                % {"limit": MAX_PROFILE_IMAGE_SIZE // (1024 * 1024)}
            )
        return photo


def _session_candidate(request):
    """The candidate whose portal this session shows (also when staff look at it), or None."""
    candidate_id = request.session.get("candidate_id")
    if not candidate_id:
        return None
    return Candidate.objects.filter(pk=candidate_id, is_active=True, canceled=False).first()


def _serve(field_file):
    response = FileResponse(field_file.open("rb"), content_type=portal_photos.content_type(field_file))
    # the address changes with the photo (?v=...), so the browser may keep a copy
    response["Cache-Control"] = "private, max-age=86400"
    return response


@require_http_methods(["GET", "POST"])
def candidate_portal_photo(request):
    """
    GET: the candidate's own photo. POST: the candidate adds or changes it. Only the candidate themself
    changes it: staff looking at the portal see the photo but change it from the candidate's profile.
    """
    candidate = _session_candidate(request)
    if candidate is None:
        raise Http404
    if request.method == "GET":
        photo = portal_photos.candidate_photo(candidate)
        if photo is None:
            raise Http404
        return _serve(photo)

    if request.user.is_authenticated:
        raise Http404
    form = PortalPhotoForm(request.POST, request.FILES)
    error = None
    if form.is_valid():
        candidate.profile = form.cleaned_data["photo"]
        try:
            candidate.save(update_fields=["profile", "profile_thumbnail"])
        except ValidationError as exc:
            error = next(iter(getattr(exc, "messages", None) or [_("The picture could not be saved.")]))
    else:
        error = form.errors["photo"][0]

    if request.headers.get("HX-Request"):
        from recruitment.views.views import render_candidate_portal

        if error is None:
            messages.success(request, _("Your photo is updated."))
        # the profile card shows the error beside the photo
        return render_candidate_portal(request, Candidate.objects.get(pk=candidate.pk), photo_error=error)
    if error is None:
        messages.success(request, _("Your photo is updated."))
    else:
        messages.error(request, error)
    return redirect("candidate-self-status-tracking")


@require_GET
def candidate_portal_person_photo(request, employee_id):
    """The photo of someone the candidate deals with: an interviewer, their Reporting Manager or Buddy."""
    candidate = _session_candidate(request)
    if candidate is None or employee_id not in portal_photos.people_of(candidate):
        raise Http404
    employee = Employee.objects.filter(pk=employee_id).first()
    photo = portal_photos.employee_photo(employee) if employee else None
    if photo is None:
        raise Http404
    return _serve(photo)
