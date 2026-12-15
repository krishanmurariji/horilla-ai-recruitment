"""
horilla_views/profile_tab_urls.py

URLs of the profile views' tabs (HorillaProfileView.tabs), included by
horilla_views/urls.py. Each profile view adds its URL here as soon as its
class is defined, so every server process has it from start-up.
"""

from django.urls import path

urlpatterns = []


def register(prefix, view):
    """
    Gives a profile view one URL for all its tabs: /<prefix>-<tab title>/<pk>/
    """
    urlpatterns.append(path(f"{prefix}-<str:tab_title>/<int:pk>/", view))
