"""
A form with a "Dynamic create" choice (add an option in a pop-up, such as a skill on a job opening) still
offers it when a refused save shows the form again, with what the person had just chosen.
"""

import html
import re

from django.test import override_settings
from django.urls import reverse

from base.models import Company, Department, IntegrationApps, JobPosition
from horilla.test_access_control import HX, AccessTestCase
from recruitment.models import Recruitment, Skill

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class DynamicCreateAfterRefusalTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(company="Dyn Co", address="x", country="x", state="x", city="x", zip="0")
        self.job = JobPosition.objects.create(
            job_position="Dev", department_id=Department.objects.create(department="Eng")
        )
        IntegrationApps.objects.update_or_create(app_label="linkedin", defaults={"is_enabled": True})
        self.stored, self.chosen, self.other = (Skill.objects.create(title=t) for t in ("Stored", "Chosen", "Other"))
        self.recruitment = Recruitment.objects.create(title="Dev", company_id=self.company, description="<p>x</p>")
        self.recruitment.skills.add(self.stored)
        self.hr_user.is_superuser = True
        self.hr_user.save()
        self.client = self.client_for(self.hr_user)
        self.url = reverse("recruitment-update", args=[self.recruitment.pk])

    def save(self, **extra):
        data = {
            "title": "Dev", "description": "<p>x</p>", "open_positions": [self.job.pk], "start_date": "2027-01-01",
            "vacancy": "1", "company_id": self.company.pk, "is_published": "on",
            "skills": [self.chosen.pk, self.other.pk], **extra,
        }
        return self.client.post(self.url, data, **HX)

    def selected(self, page):
        select = re.search(r'<select[^>]*name="skills".*?</select>', page, re.S).group()
        self.assertIn('value="dynamic_create"', select)
        return {
            int(tag.group(1)) for tag in re.finditer(r'<option[^>]*value="(\d+)"[^>]*>', select) if "selected" in tag.group()
        }

    def scripts(self, page):
        return re.findall(r'<script class="dynamic_skills_scripts">(.*?)</script>', page, re.S)

    def test_opening_the_form_is_as_before(self):
        page = self.client.get(self.url, **HX).content.decode()
        self.assertEqual(self.selected(page), {self.stored.pk})

    def test_a_refused_save_keeps_the_choices_and_the_add_option(self):
        response = self.save(publish_in_linkedin="on")  # no LinkedIn account chosen
        page = response.content.decode()
        self.assertIn("At least one LinkedIn account is required", html.unescape(page))
        self.assertEqual(self.selected(page), {self.chosen.pk, self.other.pk})
        scripts = self.scripts(page)
        self.assertEqual(len(scripts), 2)
        self.assertNotIn("&lt;", "".join(scripts))
        self.assertIn(f".val([{self.chosen.pk}, {self.other.pk}])", scripts[0])
        self.assertIn('id="modalButtonskills"', page)

    def test_the_corrected_form_then_saves(self):
        self.save(publish_in_linkedin="on")
        self.save()
        self.assertEqual(set(self.recruitment.skills.values_list("pk", flat=True)), {self.chosen.pk, self.other.pk})

    def test_an_unknown_skill_is_still_refused(self):
        page = self.save(skills=[self.chosen.pk, 999999]).content.decode()
        self.assertIn("999999", re.sub(r"<script.*?</script>", "", page, flags=re.S))
        self.assertEqual(set(self.recruitment.skills.values_list("pk", flat=True)), {self.stored.pk})
