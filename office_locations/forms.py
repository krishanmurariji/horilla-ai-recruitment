"""STEP 3 - the form: validation + rendering of inputs (like a ViewModel + DataAnnotations)."""

from django import forms

from office_locations.models import OfficeLocation


class OfficeLocationForm(forms.ModelForm):
    class Meta:
        model = OfficeLocation
        fields = ["name", "city", "address", "is_headquarters"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "oh-input w-full"}),
            "city": forms.TextInput(attrs={"class": "oh-input w-full"}),
            "address": forms.Textarea(attrs={"class": "oh-input w-full", "rows": 3}),
            "is_headquarters": forms.CheckboxInput(attrs={"class": "oh-switch__checkbox"}),
        }
