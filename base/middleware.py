"""
middleware.py
"""

import logging
from urllib.parse import urlparse

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.core.cache import cache
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _

from base.backends import ConfiguredEmailBackend
from base.context_processors import AllCompany
from base.horilla_company_manager import HorillaCompanyManager
from base.models import Company, ShiftRequest, WorkTypeRequest
from employee.models import (
    DisciplinaryAction,
    Employee,
    EmployeeBankDetails,
    EmployeeWorkInformation,
)
from horilla.horilla_middlewares import _thread_locals, set_selected_company
from horilla.methods import get_horilla_model_class
from horilla_documents.models import DocumentRequest

logger = logging.getLogger(__name__)

CACHE_KEY = "horilla_company_models_cache_key"


# class CompanyMiddleware:
#     """
#     Middleware to handle company-specific filtering for models.
#     """

#     def __init__(self, get_response):
#         self.get_response = get_response

#     def _get_company_id(self, request):
#         """
#         Retrieve the company ID from the request or session.
#         """
#         if getattr(request, "user", False) and not request.user.is_anonymous:
#             try:
#                 if com_id := request.session.get("selected_company", None):
#                     return (
#                         Company.objects.filter(id=com_id).first()
#                         if com_id != "all"
#                         else None
#                     )
#                 else:
#                     return getattr(
#                         request.user.employee_get.employee_work_info, "company_id", None
#                     )
#             except AttributeError:
#                 pass
#         return None

#     def _set_company_session(self, request, company_id):
#         """
#         Set the company session data based on the company ID.
#         """
#         try:
#             user = request.user.employee_get
#         except Exception:
#             logout(request)
#             messages.error(
#                 request,
#                 _("An employee related to this user's credentials does not exist."),
#             )
#             return redirect("login")
#         user_company_id = getattr(
#             getattr(user, "employee_work_info", None), "company_id", None
#         )
#         if company_id and request.session.get("selected_company") != "all":
#             if company_id == "all":
#                 text = "All companies"
#             elif company_id == user_company_id:
#                 text = "My Company"
#             else:
#                 text = "Other Company"

#             request.selected_company_instance = company_id
#             request.session["selected_company"] = str(company_id.id)
#             request.session["selected_company_instance"] = {
#                 "company": company_id.company,
#                 "icon": company_id.icon.url,
#                 "text": text,
#                 "id": company_id.id,
#             }
#         else:
#             request.selected_company_instance = (
#                 user_company_id
#                 if not user_company_id
#                 else Company.objects.filter(hq=True).first()
#             )
#             request.session["selected_company"] = "all"
#             all_company = AllCompany()
#             request.session["selected_company_instance"] = {
#                 "company": all_company.company,
#                 "icon": all_company.icon.url,
#                 "text": all_company.text,
#                 "id": all_company.id,
#             }

#     def _add_company_filter(self, model, company_id):
#         """
#         Add company filter to the model if applicable.
#         """
#         is_company_model = model in self._get_company_models()
#         company_field = getattr(model, "company_id", None)
#         is_horilla_manager = isinstance(model.objects, HorillaCompanyManager)
#         related_company_field = getattr(model.objects, "related_company_field", None)

#         if is_company_model:
#             if company_field:
#                 model.add_to_class("company_filter", Q(company_id=company_id))
#             elif is_horilla_manager and related_company_field:
#                 model.add_to_class(
#                     "company_filter", Q(**{related_company_field: company_id})
#                 )
#         else:
#             if company_field:
#                 model.add_to_class(
#                     "company_filter",
#                     Q(company_id=company_id) | Q(company_id__isnull=True),
#                 )
#             elif is_horilla_manager and related_company_field:
#                 model.add_to_class(
#                     "company_filter",
#                     Q(**{related_company_field: company_id})
#                     | Q(**{f"{related_company_field}__isnull": True}),
#                 )

#     def _get_company_models(self):
#         """
#         Retrieve the list of models that are company-specific.
#         """
#         company_models = cache.get(CACHE_KEY)

#         if company_models is None:
#             company_models = [
#                 Employee,
#                 ShiftRequest,
#                 WorkTypeRequest,
#                 DocumentRequest,
#                 DisciplinaryAction,
#                 EmployeeBankDetails,
#                 EmployeeWorkInformation,
#             ]

#             app_model_mappings = {
#                 "recruitment": ["recruitment", "candidate"],
#                 "leave": [
#                     "leaverequest",
#                     "restrictleave",
#                     "availableleave",
#                     "leaveallocationrequest",
#                     "compensatoryleaverequest",
#                 ],
#                 "asset": ["assetassignment", "assetrequest"],
#                 "attendance": [
#                     "attendance",
#                     "attendanceactivity",
#                     "attendanceovertime",
#                     "workrecords",
#                 ],
#                 "payroll": [
#                     "contract",
#                     "loanaccount",
#                     "payslip",
#                     "reimbursement",
#                 ],
#                 "helpdesk": ["ticket"],
#                 "offboarding": ["offboarding"],
#                 "pms": ["employeeobjective"],
#             }

#             for app_label, models in app_model_mappings.items():
#                 if apps.is_installed(app_label):
#                     company_models.extend(
#                         [get_horilla_model_class(app_label, model) for model in models]
#                     )

#             cache.set(CACHE_KEY, company_models)

#         return company_models

#     def __call__(self, request):
#         if getattr(request, "user", False) and not request.user.is_anonymous:
#             company_id = self._get_company_id(request)
#             self._set_company_session(request, company_id)

#             app_models = [
#                 model for model in apps.get_models() if model._meta.app_label in settings.APPS
#             ]
#             for model in app_models:
#                 self._add_company_filter(model, company_id)

#         response = self.get_response(request)
#         return response


class CompanyMiddleware:
    """
    Responsible ONLY for:
    • setting request context
    • deciding current company
    • storing company in contextvar
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def _get_user_default_company(self, request):
        """Fallback if session has no company selected"""
        try:
            return request.user.employee_get.employee_work_info.company_id
        except Exception:
            return None

    def _get_company_obj(self, request, com_id=None):
        """
        Retrieve the company ID from the request or session.
        """
        if getattr(request, "user", False) and not request.user.is_anonymous:
            try:
                if com_id:
                    return (
                        Company.objects.filter(id=com_id).first()
                        if com_id != "all"
                        else None
                    )
                else:
                    return getattr(
                        request.user.employee_get.employee_work_info, "company_id", None
                    )
            except AttributeError:
                pass
        return None

    def _set_company_session(self, request, company_id):
        """
        Set the company session data based on the company ID.

        Only actually writes to request.session when a value has changed -
        Django marks the session modified (and so saves a row to the
        session store) the moment anything is assigned into it, even the
        exact value that was already there, so assigning unconditionally on
        every single authenticated request meant a session write on every
        single authenticated request.
        """
        try:
            user = request.user.employee_get
        except Exception:
            logout(request)
            messages.error(
                request,
                _("An employee related to this user's credentials does not exist."),
            )
            return redirect("login/")
        user_company_id = getattr(
            getattr(user, "employee_work_info", None), "company_id", None
        )
        if company_id and request.session.get("selected_company") != "all":
            if company_id == "all":
                text = "All companies"
            elif company_id == user_company_id:
                text = "My Company"
            else:
                text = "Other Company"

            request.selected_company_instance = company_id
            new_selected_company = str(company_id.id)
            new_selected_company_instance = {
                "company": company_id.company,
                "icon": company_id.icon.url,
                "text": text,
                "id": company_id.id,
            }
        else:
            request.selected_company_instance = (
                user_company_id
                if not user_company_id
                else Company.objects.filter(hq=True).first()
            )
            new_selected_company = "all"
            all_company = AllCompany()
            new_selected_company_instance = {
                "company": all_company.company,
                "icon": all_company.icon.url,
                "text": all_company.text,
                "id": all_company.id,
            }

        if request.session.get("selected_company") != new_selected_company:
            request.session["selected_company"] = new_selected_company
        if request.session.get("selected_company_instance") != new_selected_company_instance:
            request.session["selected_company_instance"] = new_selected_company_instance

    def __call__(self, request):
        # ✅ make request globally accessible (safe)
        _thread_locals.request = request

        if not request.user.is_authenticated:
            set_selected_company(None)
            return self.get_response(request)

        selected_company = request.session.get("selected_company")

        # Only someone who can change the active company (the permission
        # update_selected_company requires) can ever have *chosen* a
        # company other than their own. For everyone else the session value
        # is just a leftover - typically "all", written at first login while
        # their work information had no company yet - and without this it
        # outlives the company being assigned afterwards, so the sidebar
        # kept saying "All Company" until they logged out and in again.
        if not request.user.has_perm("base.change_company"):
            own_company = self._get_user_default_company(request)
            if own_company and selected_company != str(own_company.id):
                selected_company = str(own_company.id)
                request.session["selected_company"] = selected_company

        # --- Determine company ---
        # A specific company id is looked up at most once below (was two
        # identical queries: an .exists() check here, then .first() again a
        # few lines later inside _get_company_obj for that same id).
        selected_company_row = None
        if selected_company == "all":
            company_id = "all"

        elif selected_company:
            selected_company_row = Company.objects.filter(id=selected_company).first()
            company_id = selected_company if selected_company_row else None

        else:
            # First login or session expired → set user's own company
            default_company = self._get_user_default_company(request)
            if default_company:
                request.session["selected_company"] = str(default_company.id)
                company_id = default_company.id
            else:
                request.session["selected_company"] = "all"
                company_id = "all"

        # ✅ Store in context
        set_selected_company(company_id)
        company_obj = (
            selected_company_row
            if selected_company_row is not None
            else self._get_company_obj(request, company_id)
        )
        self._set_company_session(request, company_obj)

        return self.get_response(request)


class ForcePasswordChangeMiddleware:
    """
    Middleware to force password change for new employees.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        excluded_paths = ["/change-password", "/login", "/logout"]
        if request.path.rstrip("/") in excluded_paths:
            return self.get_response(request)

        # Someone who signed in with Microsoft (entra_id) uses their Microsoft password, so an HRMS password of
        # their own is not needed and they are not sent to set one.
        signed_in_with_microsoft = hasattr(request, "session") and request.session.get(
            "signed_in_with_microsoft", False
        )
        if (
            hasattr(request, "user")
            and request.user.is_authenticated
            and not signed_in_with_microsoft
        ):
            if getattr(request.user, "is_new_employee", True):
                # HTMX sub-requests that originate from the change-password page
                # (e.g. the notification button's hx-trigger="load") must be allowed
                # through. Without this, the middleware redirects those sub-requests
                # back to /change-password/, HTMX swaps the full page HTML into the
                # notification container (which contains yet another notification
                # button), and the loop repeats indefinitely.
                hx_current_url = request.headers.get("HX-Current-URL", "")
                if request.headers.get("HX-Request") and hx_current_url:
                    current_path = urlparse(hx_current_url).path.rstrip("/")
                    if current_path in excluded_paths:
                        return self.get_response(request)

                # For HTMX navigation requests coming from other pages, respond with
                # HX-Redirect so the browser performs a proper full-page navigation
                # to /change-password/ instead of swapping partial content, which
                # would leave the URL and displayed content out of sync.
                messages.warning(
                    request,
                    _("You must change your password before continuing."),
                )
                if request.headers.get("HX-Request"):
                    response = HttpResponse(status=204)
                    response["HX-Redirect"] = "/change-password/"
                    return response

                return redirect("change-password")

        return self.get_response(request)


class TwoFactorAuthMiddleware:
    """
    Middleware to enforce two-factor authentication for specific users.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        excluded_paths = [
            "/change-password",
            "/login",
            "/logout",
            "/two-factor",
            "/send-otp",
        ]

        if request.path.rstrip("/") in excluded_paths:
            return self.get_response(request)

        if settings.TWO_FACTORS_AUTHENTICATION:
            user = getattr(request, "user", None)
            if (
                user is not None
                and user.is_authenticated
                and not request.session.get("otp_code_verified", False)
            ):
                try:
                    mail_configured = ConfiguredEmailBackend().configuration is not None
                except Exception:
                    # Fail closed: if we cannot tell, keep the check on. Letting
                    # everyone through on an error would switch 2FA off for
                    # whoever manages to trigger it.
                    logger.exception("2FA: could not read the email configuration")
                    mail_configured = True
                if mail_configured:
                    return redirect("/two-factor")
                # No mail server is set up, so no code could ever be delivered;
                # enforcing would lock every user out. Say so loudly instead.
                logger.warning(
                    "TWO_FACTORS_AUTHENTICATION is on but no outgoing email "
                    "server is configured, so 2FA is NOT being enforced."
                )

        return self.get_response(request)
