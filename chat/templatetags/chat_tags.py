from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

register = template.Library()


@register.filter
def chat_list_time(value):
    """The time in the conversation list: 14:05 today, "Yesterday", the weekday this week, else a date."""
    if not value:
        return ""
    local = timezone.localtime(value)
    days = (timezone.localdate() - local.date()).days
    if days == 0:
        return local.strftime("%H:%M")
    if days == 1:
        return _("Yesterday")
    if days < 7:
        return date_format(local, "l")
    return date_format(local, "d/m/Y")


@register.filter
def chat_day(value):
    """The day divider in a conversation: Today, Yesterday, else 01 Aug 2026."""
    if not value:
        return ""
    local = timezone.localtime(value)
    days = (timezone.localdate() - local.date()).days
    if days == 0:
        return _("Today")
    if days == 1:
        return _("Yesterday")
    return date_format(local, "d M Y")


@register.filter
def chat_initials(name):
    parts = [p for p in str(name or "").split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"
