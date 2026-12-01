"""STEP 1 - the table. Each class attribute becomes a column."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from horilla.models import HorillaModel


class OfficeLocation(HorillaModel):
    name = models.CharField(max_length=100, unique=True, verbose_name=_("Name"))
    city = models.CharField(max_length=100, verbose_name=_("City"))
    address = models.TextField(blank=True, verbose_name=_("Address"))
    is_headquarters = models.BooleanField(default=False, verbose_name=_("Headquarters"))

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.city})"
