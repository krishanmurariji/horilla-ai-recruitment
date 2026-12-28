"""
horilla_dbtemplate/test_loader.py

Which text the database template loader serves, and how many queries it needs.
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.sites.models import Site
from django.template.loader import get_template, render_to_string
from django.test import RequestFactory, override_settings
from django.utils import translation
from django.utils.timezone import now

from horilla.horilla_middlewares import _thread_locals
from horilla.isolated_testcase import IsolatedTestCase
from horilla_dbtemplate.models import STATE_ARCHIVED, STATE_DRAFT, Template

NAME = "mail/letterhead_base.html"


@override_settings(ALLOWED_HOSTS=["*"])
class LoaderTests(IsolatedTestCase):
    def setUp(self):
        self.file = self.shown()

    def start_request(self, host="testserver"):
        _thread_locals.request = RequestFactory().get("/", HTTP_HOST=host)

    def shown(self, host="testserver", language="en", at=None):
        """What a new request gets for NAME."""
        self.start_request(host)
        clock = patch("horilla_dbtemplate.models.now", return_value=at or now())
        with clock, translation.override(language):
            return render_to_string(NAME)

    def save(self, template, sites=()):
        """Save as another server process does: the request here is not told."""
        request, _thread_locals.request = _thread_locals.request, None
        with self.captureOnCommitCallbacks(execute=True):
            template.save(skip_validation=True)
            if sites:
                template.sites.set(sites)
        _thread_locals.request = request
        return template

    def add(self, content, sites=(), name=NAME, **fields):
        return self.save(Template(name=name, content=content, **fields), sites)

    def test_files_cost_one_query_per_request(self):
        self.start_request()
        with self.assertNumQueries(1):
            for name in (NAME, "vertex/mail/letterhead.html", "404.html", "index.html"):
                get_template(name)

    def test_each_database_template_costs_one_more(self):
        names = ("one.html", "two.html", "three.html")
        for name in names:
            self.add("text", name=name)
        self.start_request()
        with self.assertNumQueries(5):  # the names, the site and one per template
            for name in names:
                get_template(name)

    def test_the_next_request_sees_what_another_process_changed(self):
        self.start_request()
        self.assertEqual(render_to_string(NAME), self.file)
        template = self.add("first")
        self.assertEqual(self.shown(), "first")
        template.content = "second"
        self.save(template)
        self.assertEqual(self.shown(), "second")
        template.delete()
        self.assertEqual(self.shown(), self.file)

    def test_a_request_sees_its_own_change(self):
        self.start_request()
        self.assertEqual(render_to_string(NAME), self.file)
        template = Template(name=NAME, content="mine")
        template.save(skip_validation=True)
        self.assertEqual(render_to_string(NAME), "mine")
        template.delete()
        self.assertEqual(render_to_string(NAME), self.file)

    def test_only_an_active_template_is_shown(self):
        self.add("draft", state=STATE_DRAFT)
        self.assertEqual(self.shown(), self.file)
        template = self.add("active")
        self.assertEqual(self.shown(), "active")
        self.add("next draft", state=STATE_DRAFT)
        self.assertEqual(self.shown(), "active")
        template.state = STATE_ARCHIVED
        self.save(template)
        self.assertEqual(self.shown(), self.file)

    def test_a_planned_template_is_shown_only_in_its_time(self):
        start, end = now() + timedelta(days=1), now() + timedelta(days=2)
        self.add("offer", active_from=start, active_until=end)
        second = timedelta(seconds=1)
        self.assertEqual(self.shown(), self.file)
        self.assertEqual(self.shown(at=start - second), self.file)
        self.assertEqual(self.shown(at=start), "offer")
        self.assertEqual(self.shown(at=end), "offer")
        self.assertEqual(self.shown(at=end + second), self.file)

    def test_the_site_counts_first_and_then_the_language(self):
        site = Site.objects.create(domain="one.example.com", name="One")
        self.add("One in French", sites=[site], language="fr")
        self.add("One", sites=[site])
        self.add("French", language="fr")
        everyone = self.add("everyone")
        expected = {
            ("one.example.com", "fr"): "One in French",
            ("one.example.com", "en"): "One",
            ("one.example.com:8000", "en"): "One",
            ("two.example.com", "fr"): "French",
            ("two.example.com", "en"): "everyone",
        }

        def check():
            self.assertEqual({key: self.shown(*key) for key in expected}, expected)

        check()  # read from the table
        check()  # and from the cache
        self.save(everyone)  # its text must not take the place of the others
        check()
