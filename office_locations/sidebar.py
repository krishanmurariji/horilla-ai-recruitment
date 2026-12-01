"""STEP 7 - menu entry (same pattern as payroll_pro/sidebar.py)."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

MENU = _("Office Locations")
IMG_SRC = "images/ui/wallet-outline.svg"

SUBMENUS = [
    {
        "menu": _("Locations"),
        "redirect": reverse("ol-list"),
        "accessibility": "office_locations.sidebar.location_accessibility",
    },
]


def location_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.has_perm("office_locations.view_officelocation")
