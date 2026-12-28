import contextlib
import importlib
from urllib.parse import urlsplit

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from horilla_auth.models import HorillaUser


def get_model_class_from_path(model_path):
    """
    Resolves a "app_label.models.ClassName"-style dotted path (how a model
    choice gets stored on HorillaAutomation.model, DynamicField.model, ...)
    to the real model class.

    Deliberately goes through apps.get_model(app_label, model_name) rather
    than the __import__(module_name, fromlist=[class_name]) every one of the
    4 copies of this used to do: that imported and returned *any* Python
    object reachable by that dotted path - not necessarily a Django model
    at all - since the whole point of these fields is to let an app's own
    admin/config screens choose the model, that was a live way for someone
    with just automation/dynamic-field edit permission (not necessarily a
    superuser) to make the server import and inspect an arbitrary installed
    module. apps.get_model() can only ever resolve to a model that is
    genuinely registered with Django, and needs no database query (unlike
    ContentType-based lookups such as get_horilla_model_class above).

    Raises LookupError (via apps.get_model) if the path doesn't name a real,
    installed model - exactly the same failure mode __import__ raising
    ModuleNotFoundError/AttributeError produced before, just for a stricter,
    safer reason.
    """
    module_name, class_name = model_path.rsplit(".", 1)
    app_label = module_name.split(".")[0]
    return apps.get_model(app_label, class_name)


def get_horilla_model_class(app_label, model):
    """
    Retrieves the model class for the given app label and model name using Django's ContentType framework.

    Args:
        app_label (str): The label of the application where the model is defined.
        model (str): The name of the model to retrieve.

    Returns:
        Model: The Django model class corresponding to the specified app label and model name.

    """
    content_type = ContentType.objects.get(app_label=app_label, model=model)
    model_class = content_type.model_class()
    return model_class


def dynamic_attr(obj, attribute_path):
    """
    Retrieves the value of a nested attribute from a related object dynamically.

    Args:
        obj: The base object from which to start accessing attributes.
        attribute_path (str): The path of the nested attribute to retrieve, using
        double underscores ('__') to indicate relationship traversal.

    Returns:
        The value of the nested attribute if it exists, or None if it doesn't exist.
    """
    attributes = attribute_path.split("__")

    for attr in attributes:
        with contextlib.suppress(Exception):
            Contract = get_horilla_model_class(app_label="payroll", model="contract")
            if isinstance(obj.first(), Contract):
                obj = obj.filter(is_active=True).first()

        obj = getattr(obj, attr, None)
        if obj is None:
            break
    return obj


def horilla_users_with_perms(permissions):
    """
    Filters users who have any of the specified permissions or are superusers.

    :param permissions: A list of permission strings in the format 'app_label.codename'
                        or a single permission string.
    :return: A queryset of users who have any of the specified permissions or are superusers.
    """
    # Ensure permissions is a list even if a single permission string is provided
    if isinstance(permissions, str):
        permissions = [permissions]

    # Start with a queryset that includes all superusers
    users_with_permissions = HorillaUser.objects.filter(is_superuser=True)

    # Filter users based on the permissions list
    for perm in permissions:
        app_label, codename = perm.split(".")
        users_with_permissions |= HorillaUser.objects.filter(
            user_permissions__codename=codename,
            user_permissions__content_type__app_label=app_label,
        )

    return users_with_permissions.distinct()


def handle_no_permission(request, message=_("You don't have permission.")):
    messages.info(request, message)
    if request.headers.get("HX-Request"):
        return render(request, "decorator_404.html")

    previous_url = request.META.get("HTTP_REFERER", "/")

    # Prevent open redirect + XSS
    if not url_has_allowed_host_and_scheme(
        previous_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        previous_url = "/"

    # A page reloaded after it was closed to its reader names itself as the previous one: going back would never end
    here = urlsplit(previous_url)._replace(scheme="", netloc="", fragment="").geturl()
    if request.method == "GET" and here == request.get_full_path():
        previous_url = "/"

    return redirect(previous_url)


def get_urlencode(request):
    get_data = request.GET.copy()
    get_data.pop("instances_ids", None)
    previous_data = get_data.urlencode()
    return previous_data


def _error_sheet_cache_key(token):
    return f"horilla-import-error-sheet:{token}"


def store_error_sheet(response):
    """
    Keep an import's error sheet (an HttpResponse holding the file) for the
    user who ran the import, and return the path its "Download Error File"
    link opens (without the leading "/", which import_popup.html adds).

    The sheet is kept in the default cache, a database table every server
    process reads, so the download works whichever gunicorn worker serves it.
    It used to be served by a URL added to urlpatterns during the import,
    which only the worker that ran the import knew: any other answered 404,
    and every import made urlpatterns longer.
    """
    import uuid

    from django.core.cache import cache
    from django.urls import reverse

    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    token = uuid.uuid4()
    cache.set(
        _error_sheet_cache_key(token),
        {
            "content": response.content,
            "content_type": response["Content-Type"],
            "disposition": response.get("Content-Disposition", ""),
            "user_id": user.pk if user is not None and user.is_authenticated else None,
        },
        timeout=settings.SESSION_COOKIE_AGE,
    )
    return reverse("error-sheet", kwargs={"token": token}).lstrip("/")


def take_error_sheet(request, token):
    """
    The error sheet stored under token for this request's user, as a response,
    or None. A sheet is served once, as its URL was before.
    """
    from django.core.cache import cache
    from django.http import HttpResponse

    key = _error_sheet_cache_key(token)
    sheet = cache.get(key)
    if not sheet or sheet["user_id"] not in (None, request.user.pk):
        return None
    cache.delete(key)
    response = HttpResponse(sheet["content"], content_type=sheet["content_type"])
    if sheet["disposition"]:
        response["Content-Disposition"] = sheet["disposition"]
    return response


def remove_dynamic_url(path_info):
    """Function to remove a dynamically added URL from any app's urlpatterns."""

    # Iterate over all app URL patterns
    for app_urls in settings.APP_URLS:
        try:
            # Dynamically import the app's urls.py module
            urls_module = importlib.import_module(app_urls)
            # Access the urlpatterns in the module
            urlpatterns = getattr(urls_module, "urlpatterns", None)

            if urlpatterns:
                # Check if the pattern exists in this app's urlpatterns
                for path in urlpatterns:
                    if path.name == path_info:
                        urlpatterns.remove(path)
                        break

        except ModuleNotFoundError:
            print(f"Module {app_urls} not found. Skipping...")

    # Also remove it from the tracked dynamic paths
    if path_info in settings.DYNAMIC_URL_PATTERNS:
        settings.DYNAMIC_URL_PATTERNS.remove(path_info)
