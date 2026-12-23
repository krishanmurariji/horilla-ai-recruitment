"""
gmail_auth/cbv/views.py

"""

from django.contrib import messages
from django.http import HttpResponse
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv import views
from gmail_auth import filters, forms, models


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="gmail_auth.view_googleapi"), name="dispatch"
)
class ServerNav(views.HorillaNavView):
    """
    ServerNav
    """

    model = models.GoogleApi
    search_url = reverse_lazy("gmail_server_list")

    def __init__(self, **kwargs):
        self.create_attrs = f"""
            onclick = "event.stopPropagation();"
            data-toggle="oh-modal-toggle"
            data-target="#genericModal"
            hx-target="#genericModalBody"
            hx-get="{reverse_lazy('gmail_server_create')}"
        """
        super().__init__(**kwargs)

    nav_title = _("Gmail Servers")
    filter_instance = filters.GoogleApiFilter()
    search_swap_target = "#listContainer"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="gmail_auth.view_googleapi"), name="dispatch"
)
class ServerList(views.HorillaListView):
    """
    ServerList
    """

    model = models.GoogleApi
    view_id = "listContainer"
    columns = [
        (_("Name"), "google_display_name"),
        (_("Email"), "google_email"),
        (_("Company"), "company"),
        (_("Token Expire"), "token_expire"),
        (_("Primary"), "is_primary"),
    ]
    show_filter_tags = False
    filter_class = filters.GoogleApiFilter
    search_url = reverse_lazy("gmail_server_list")
    action_method = "actions"
    selected_instances_key_id = "selectedRecords"
    header_attrs = {
        "action": """
            style = "width:298px !important"
        """,
    }


@method_decorator(login_required, name="dispatch")
class ServerForm(views.HorillaFormView):
    """
    ServerForm
    """

    model = models.GoogleApi
    form_class = forms.GmailServerForm
    new_display_title = _("Add mailbox")
    template_name = "integrations/account_form.html"

    def dispatch(self, request, *args, **kwargs):
        # Editing an existing mail server needs change_googleapi, not
        # add_googleapi - someone granted only "add" shouldn't be able to
        # repoint or overwrite an already-connected mailbox's credentials.
        perm = "gmail_auth.change_googleapi" if kwargs.get("pk") else "gmail_auth.add_googleapi"
        if not request.user.has_perm(perm):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form: forms.GmailServerForm) -> HttpResponse:

        if form.is_valid():
            if form.instance.pk:
                message = _("Mailbox updated.")
            else:
                message = _("Mailbox added. Click Sign in to connect it.")
            form.save()
            messages.success(self.request, message)
            return self.HttpResponse(script="window.location.reload();")
        return super().form_valid(form)
