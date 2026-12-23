from django import forms
from django.utils.translation import gettext_lazy as _

from chat.models import ChatSetting


class ChatSettingForm(forms.ModelForm):
    class Meta:
        model = ChatSetting
        fields = [
            "candidate_daily_limit",
            "candidate_limit_in_onboarding_chats",
            "max_message_length",
            "max_attachment_mb",
        ]
        widgets = {
            "candidate_daily_limit": forms.NumberInput(attrs={"class": "oh-input w-100", "min": 1, "max": 1000}),
            "max_message_length": forms.NumberInput(attrs={"class": "oh-input w-100", "min": 100, "max": 10000}),
            "max_attachment_mb": forms.NumberInput(attrs={"class": "oh-input w-100", "min": 1, "max": 50}),
            "candidate_limit_in_onboarding_chats": forms.CheckboxInput(attrs={"class": "oh-switch__checkbox"}),
        }

    def _between(self, name, low, high):
        value = self.cleaned_data[name]
        if value is None or not low <= value <= high:
            raise forms.ValidationError(_("Enter a number from %(low)s to %(high)s.") % {"low": low, "high": high})
        return value

    def clean_candidate_daily_limit(self):
        return self._between("candidate_daily_limit", 1, 1000)

    def clean_max_message_length(self):
        return self._between("max_message_length", 100, 10000)

    def clean_max_attachment_mb(self):
        return self._between("max_attachment_mb", 1, 50)
