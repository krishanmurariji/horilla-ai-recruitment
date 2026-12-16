"""
Tests for the horilla_theme app
"""

from html.parser import HTMLParser

from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase


class ViewButtons(HTMLParser):
    """Collects the attribute names of each view button (list, card...) in the nav."""

    def __init__(self):
        super().__init__()
        self.buttons = []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class") or ""
        if tag == "li" and "nav-view-btn" in classes.split():
            self.buttons.append([name for name, _value in attrs])


class NavViewButtonsTests(TestCase):
    """
    The list and card buttons in a list page's nav (generic/horilla_nav.html,
    used by the Candidates page among others) once had a stray copy of the end
    of their style attribute after it. The browser read that text as
    attributes, one of them named ":", which Alpine takes for a binding, so
    every such page logged "Uncaught SyntaxError: Unexpected token '}'".
    """

    def test_view_buttons_have_only_their_own_attributes(self):
        request = RequestFactory().get("/recruitment/candidate-view/")
        html = render_to_string(
            "generic/horilla_nav.html",
            {
                "request": request,
                "search_url": "/recruitment/list-candidate/",
                "search_swap_target": "#listContainer",
                "view_types": [
                    {
                        "type": "list",
                        "icon": "list-outline",
                        "url": "/recruitment/list-candidate/",
                        "attrs": "",
                    },
                    {
                        "type": "card",
                        "icon": "grid-outline",
                        "url": "/recruitment/card-candidate/",
                        "attrs": "",
                    },
                ],
                "active_view": {"type": "list"},
            },
        )
        parser = ViewButtons()
        parser.feed(html)

        self.assertEqual(len(parser.buttons), 2)
        for names in parser.buttons:
            self.assertEqual(
                names,
                [
                    "hx-swap",
                    "data-url",
                    "data-type",
                    "hx-get",
                    "class",
                    "style",
                    "onclick",
                ],
            )
