"""
horilla/error_views.py

What people see when a request is refused with "400 Bad Request" (``handler400`` in horilla/urls.py).

A file refused by horilla/upload_handler.py never reaches the page's own form, so the form cannot
say what was wrong. This answers in its place: a page sends the reason with a way back to the form,
and a pop-up form gets the reason as text, which static/index/index.js shows over the form it keeps.
"""

from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.views.defaults import bad_request as default_bad_request

from horilla.upload_handler import UploadRefused

UPLOAD_REFUSED_HEADER = "X-Upload-Refused"


def bad_request(request, exception):
    if not isinstance(exception, UploadRefused):
        return default_bad_request(request, exception)
    message = str(exception)
    is_page = (
        "text/html" in request.headers.get("Accept", "")
        and "HX-Request" not in request.headers
        and request.headers.get("X-Requested-With") != "XMLHttpRequest"
    )
    if is_page:
        # no request: the context processors would look at the request that could not be read
        response = render(None, "upload_refused.html", {"message": message}, status=400)
    else:
        response = HttpResponseBadRequest(message, content_type="text/plain; charset=utf-8")
    response[UPLOAD_REFUSED_HEADER] = "1"
    return response
