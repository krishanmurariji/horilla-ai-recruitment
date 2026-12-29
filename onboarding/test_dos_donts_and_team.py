"""
Do's & Don'ts (an optional step in Configure Onboarding) and the two onboarding-portal steps that show only
for some candidates: Do's & Don'ts, and the Reporting Manager & Buddy.
"""

import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from base.models import Company, Department, JobPosition
from employee.models import EmployeeWorkInformation
from horilla.isolated_testcase import IsolatedTestCase
from horilla.test_access_control import grant, make_employee
from onboarding.models import OnboardingCandidateDetail, OnboardingPortal
from onboarding.self_onboarding_steps import portal_steps
from recruitment.models import Candidate, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
HX = {"HTTP_HX_REQUEST": "true"}


@override_settings(STORAGES=PLAIN_STATIC)
class Base(IsolatedTestCase):
    TOKEN = "dos-donts-tok"

    def setUp(self):
        self.company = Company.objects.create(company="DD Co", address="x", country="x", state="x", city="x", zip="0")
        department = Department.objects.create(department="Eng")
        self.job = JobPosition.objects.create(job_position="Team Lead", department_id=department)
        recruitment = Recruitment.objects.create(title="DD", company_id=self.company, job_position_id=self.job)
        recruitment.open_positions.add(self.job)
        self.candidate = Candidate.objects.create(
            name="Dee Dee", email="dd_candidate@example.com", recruitment_id=recruitment, job_position_id=self.job
        )
        self.detail = OnboardingCandidateDetail.objects.create(candidate_id=self.candidate)
        self.portal = OnboardingPortal.objects.create(candidate_id=self.candidate, token=self.TOKEN, count=2)

    def set_detail(self, **fields):
        OnboardingCandidateDetail.objects.filter(pk=self.detail.pk).update(**fields)

    def set_portal(self, **fields):
        OnboardingPortal.objects.filter(pk=self.portal.pk).update(**fields)

    def fresh_portal(self):
        return OnboardingPortal.objects.get(pk=self.portal.pk)

    def keys(self):
        return [step["key"] for step in portal_steps(self.fresh_portal())]

    def url(self, name, *args):
        return reverse(name, args=[self.TOKEN, *args])

    def person(self, username, first_name):
        _user, employee = make_employee(username)
        employee.employee_first_name = first_name
        employee.save()
        EmployeeWorkInformation.objects.filter(employee_id=employee).update(job_position_id=self.job)
        return type(employee).objects.get(pk=employee.pk)


class ConfigureStepTests(Base):
    def setUp(self):
        super().setUp()
        user, _employee = make_employee("dd_hr")
        grant(user, "recruitment", "change_candidate")
        self.staff = Client()
        self.staff.force_login(user)
        self.set_detail(furthest_step_key="dos_donts")

    def step(self, key, data=None):
        url = reverse("onboarding-stepper-step", args=[self.candidate.pk, key])
        return self.staff.get(url, **HX) if data is None else self.staff.post(url, data, **HX)

    def test_saved_text_is_sanitized_and_shown_on_finalize(self):
        page = self.step("dos_donts", {"dos": "<p>Ask early</p><script>alert(1)</script>", "donts": "<p>Share passwords</p>"})
        self.assertEqual(page.context["active_key"], "employee_checklist")
        self.detail.refresh_from_db()
        self.assertIn("Ask early", self.detail.dos)
        self.assertNotIn("<script", self.detail.dos)
        self.set_detail(furthest_step_key="finalize")
        final = self.step("finalize")
        self.assertContains(final, "Ask early")
        self.assertContains(final, "Share passwords")

    def test_the_step_is_optional_and_an_emptied_editor_counts_as_empty(self):
        for blank in ("", "<p><br></p>", "<p>&nbsp;</p>"):
            page = self.step("dos_donts", {"dos": blank, "donts": blank})
            self.assertEqual(page.context["active_key"], "employee_checklist")
            self.detail.refresh_from_db()
            self.assertEqual((self.detail.dos, self.detail.donts), ("", ""))
        self.assertNotIn("dos_donts", self.keys())
        self.set_detail(furthest_step_key="finalize")
        self.assertContains(self.step("finalize"), "Not filled in")


class DosDontsPortalTests(Base):
    def test_without_text_there_is_no_step(self):
        response = Client().post(self.url("roles-responsibility"), {"accept_roles": "on"})
        self.assertRedirects(response, self.url("document-upload"), fetch_redirect_response=False)
        response = Client().get(self.url("onboarding-dos-donts"))
        self.assertRedirects(response, self.url("document-upload"), fetch_redirect_response=False)
        self.assertEqual(self.fresh_portal().progress_label(), "3 / 7")

    def test_the_candidate_has_to_acknowledge(self):
        self.set_detail(dos="<p>Ask early</p>", donts="<p>Share passwords</p>")
        client = Client()
        response = client.post(self.url("roles-responsibility"), {"accept_roles": "on"})
        self.assertRedirects(response, self.url("onboarding-dos-donts"), fetch_redirect_response=False)
        page = client.get(self.url("onboarding-dos-donts"))
        self.assertContains(page, "Ask early")
        self.assertContains(page, "Share passwords")
        self.assertContains(page, "Step 4 of 8")
        refused = client.post(self.url("onboarding-dos-donts"), {})
        self.assertEqual(refused.status_code, 200)
        self.assertIsNone(self.fresh_portal().dos_donts_accepted_at)
        accepted = client.post(self.url("onboarding-dos-donts"), {"accept_dos_donts": "on"})
        self.assertRedirects(accepted, self.url("document-upload"), fetch_redirect_response=False)
        self.assertIsNotNone(self.fresh_portal().dos_donts_accepted_at)
        self.assertEqual(self.fresh_portal().progress_label(), "4 / 8")

    def test_only_the_filled_half_is_shown(self):
        self.set_detail(donts="<p>Share passwords</p>")
        page = Client().get(self.url("onboarding-dos-donts"))
        self.assertContains(page, '<section class="oh-dd__card oh-dd__card--dont">')
        self.assertNotContains(page, '<section class="oh-dd__card oh-dd__card--do">')

    def test_written_later_it_is_asked_before_the_form_goes_on(self):
        """HR fills it in after the candidate has passed its place: progress stays, the step is asked next."""
        self.set_portal(count=4)
        self.set_detail(dos="<p>Ask early</p>")
        for name in ("user-creation", "employee-creation"):
            response = Client().get(self.url(name))
            self.assertRedirects(response, self.url("onboarding-dos-donts"), fetch_redirect_response=False)
        response = Client().post(self.url("onboarding-dos-donts"), {"accept_dos_donts": "on"})
        self.assertRedirects(response, self.url("employee-creation"), fetch_redirect_response=False)
        self.assertEqual(self.fresh_portal().count, 4)

    def test_a_used_or_unknown_link_shows_nothing(self):
        self.set_detail(dos="<p>Ask early</p>")
        self.set_portal(used=True)
        for token in (self.TOKEN, "nope"):
            page = Client().get(reverse("onboarding-dos-donts", args=[token]))
            self.assertNotContains(page, "Ask early")


class TeamPortalTests(Base):
    def setUp(self):
        super().setUp()
        self.manager = self.person("dd_manager", "Maya")
        self.buddy = self.person("dd_buddy", "Bruno")

    def assign(self, **fields):
        self.set_detail(configuration_finalized_at=timezone.now(), **fields)

    def test_the_step_shows_when_either_is_assigned(self):
        self.assertNotIn("team", self.keys())
        self.assign()
        self.assertNotIn("team", self.keys())
        for fields in (
            {"reporting_manager_id": self.manager, "buddy_id": None},
            {"reporting_manager_id": None, "buddy_id": self.buddy},
            {"reporting_manager_id": self.manager, "buddy_id": self.buddy},
        ):
            self.assign(**fields)
            page = Client().get(self.url("onboarding-team"))
            for person in (self.manager, self.buddy):
                shown = person in fields.values()
                (self.assertContains if shown else self.assertNotContains)(page, person.get_full_name())
            self.assertContains(page, "Team Lead")

    def test_a_draft_choice_is_not_shown(self):
        self.set_detail(reporting_manager_id=self.manager)
        self.assertNotIn("team", self.keys())
        response = Client().get(self.url("onboarding-team"))
        self.assertRedirects(response, self.url("document-upload"), fetch_redirect_response=False)

    def test_one_person_in_both_roles_is_one_card(self):
        self.assign(reporting_manager_id=self.manager, buddy_id=self.manager)
        page = Client().get(self.url("onboarding-team"))
        self.assertEqual(page.content.decode().count('<section class="oh-team__card">'), 1)
        self.assertContains(page, '<span class="oh-team__role">Reporting Manager</span><span class="oh-team__role">Buddy</span>')

    def test_no_contact_details(self):
        self.manager.phone = "9988776655"
        self.manager.save()
        self.assign(reporting_manager_id=self.manager)
        page = Client().get(self.url("onboarding-team"))
        self.assertNotContains(page, "9988776655")
        self.assertNotContains(page, self.manager.email)

    def test_the_order_and_moving_on(self):
        self.set_detail(dos="<p>Ask early</p>")
        self.assign(reporting_manager_id=self.manager)
        self.assertEqual(
            self.keys(),
            ["account", "profile", "roles", "dos_donts", "team", "documents", "personal", "education", "experience"],
        )
        self.set_portal(count=3)
        response = Client().post(self.url("onboarding-dos-donts"), {"accept_dos_donts": "on"})
        self.assertRedirects(response, self.url("onboarding-team"), fetch_redirect_response=False)
        response = Client().post(self.url("onboarding-team"))
        self.assertRedirects(response, self.url("document-upload"), fetch_redirect_response=False)
        self.assertEqual(self.fresh_portal().progress_label(), "5 / 9")

    def test_photo_or_icon(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        with override_settings(MEDIA_ROOT=media):
            picture = BytesIO()
            Image.new("RGB", (40, 40), "teal").save(picture, "PNG")
            self.manager.employee_profile = SimpleUploadedFile("maya.png", picture.getvalue(), "image/png")
            self.manager.save()
            self.assign(reporting_manager_id=self.manager, buddy_id=self.buddy)
            page = Client().get(self.url("onboarding-team"))
            photo_url = self.url("onboarding-team-photo", self.manager.pk)
            self.assertContains(page, photo_url)
            self.assertNotContains(page, self.url("onboarding-team-photo", self.buddy.pk))
            self.assertContains(page, '<ion-icon name="person"', count=1)
            response = Client().get(photo_url)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response["Content-Type"].startswith("image/"))
            b"".join(response.streaming_content)
            # only the people on this candidate's own team, and only while the link is live
            stranger = self.person("dd_stranger", "Sam")
            type(stranger).objects.filter(pk=stranger.pk).update(employee_profile=self.manager.employee_profile.name)
            self.assertEqual(Client().get(self.url("onboarding-team-photo", stranger.pk)).status_code, 404)
            self.set_portal(used=True)
            self.assertEqual(Client().get(photo_url).status_code, 404)
