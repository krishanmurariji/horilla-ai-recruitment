"""
Candidate profile tabs load in any server process.

The profile page loads each tab from its own URL. Those URLs used to be added
only when a server process first built a profile page, so with several
gunicorn workers a tab request reaching another worker got a 404 and the tab
showed only its title until the whole page was reloaded.
"""

import re

from django.test import Client
from django.urls import resolve, reverse
from django.utils import translation
from django.utils.functional import lazy

from employee.models import Employee
from horilla_auth.models import HorillaUser
from horilla_views import profile_tab_urls
from recruitment.cbv.candidate_profile import CandidateProfileView
from recruitment.tests.test_ai_scoring import AIScoringTestCase


class CandidateProfileTabTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.user = HorillaUser.objects.create_superuser(
            username="tabsuser", email="tabsuser@example.com", password="Pass123!"
        )
        Employee.objects.create(
            employee_user_id=self.user,
            employee_first_name="Tabs",
            employee_last_name="Tester",
            email="tabsuser@example.com",
        )
        self.client = Client()
        self.client.login(username="tabsuser", password="Pass123!")
        self.candidate = self.make_candidate()

    def tearDown(self):
        from horilla.horilla_middlewares import _thread_locals

        _thread_locals.request = None
        super().tearDown()

    def get(self, url):
        return self.client.get(url, HTTP_HX_REQUEST="true")

    def test_tab_urls_exist_from_start_up(self):
        # Nothing here builds a profile page first, as in a worker that has
        # not served one yet.
        self.assertIn(
            "candidateprofileview-<str:tab_title>/<int:pk>/",
            [str(p.pattern) for p in profile_tab_urls.urlpatterns],
        )
        match = resolve(f"/candidateprofileview-AI Insights/{self.candidate.id}/")
        self.assertEqual(match.func, CandidateProfileView.tab_view)

    def test_every_tab_on_the_profile_page_loads(self):
        page = self.get(reverse("candidate-view", args=[self.candidate.id]))
        self.assertEqual(page.status_code, 200)
        tab_urls = re.findall(
            r'hx-get="(/candidateprofileview-[^"]+)"', page.content.decode()
        )
        self.assertGreaterEqual(len(tab_urls), 10)
        for url in tab_urls:
            with self.subTest(url=url):
                self.assertEqual(self.get(url).status_code, 200)

    def test_unknown_tab_is_not_found(self):
        resp = self.get(f"/candidateprofileview-No Such Tab/{self.candidate.id}/")
        self.assertEqual(resp.status_code, 404)

    def test_tab_url_is_the_same_in_every_users_language(self):
        # Workers build the URL for whoever asks first; it must not depend on
        # that user's language.
        title = lazy(
            lambda: {"de": "Über"}.get(translation.get_language(), "About"), str
        )()
        with translation.override("de"):
            self.assertEqual(str(title), "Über")
            self.assertEqual(CandidateProfileView.tab_url_title({"title": title}), "About")
