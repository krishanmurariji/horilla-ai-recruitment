"""
Personal Details step of the candidate's self-onboarding: the name is split into first and last name,
Children is needed only from someone who has been married, and the required fields are starred.
"""

import re

from django.test import Client, override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.isolated_testcase import IsolatedTestCase
from onboarding.forms import EmployeeCreationForm
from onboarding.models import OnboardingPortal
from onboarding.views import PENDING_USER_SESSION_KEY
from recruitment.models import Candidate, Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

VALID = {
    "employee_first_name": "Riya", "employee_last_name": "Kapoor", "phone": "9876543210",
    "address": "12 MG Road, Pune", "country": "India", "state": "Maharashtra", "zip": "411001",
    "gender": "female",
}


@override_settings(STORAGES=PLAIN_STATIC)
class PersonalDetailsTests(IsolatedTestCase):
    TOKEN = "personal-details-tok"

    def setUp(self):
        company = Company.objects.create(company="PD Co", address="x", country="x", state="x", city="x", zip="00000")
        department = Department.objects.create(department="Eng")
        job = JobPosition.objects.create(job_position="Dev", department_id=department)
        recruitment = Recruitment.objects.create(title="PD", company_id=company, job_position_id=job)
        recruitment.open_positions.add(job)
        self.candidate = Candidate.objects.create(
            name="Riya Kapoor", email="riya.pd@example.com", recruitment_id=recruitment, job_position_id=job
        )
        OnboardingPortal.objects.create(candidate_id=self.candidate, token=self.TOKEN, used=False)

    def test_the_name_is_split_into_first_and_last(self):
        client = Client()
        session = client.session
        session[PENDING_USER_SESSION_KEY] = {"username": self.candidate.email, "password": "unused-hash"}
        session.save()
        page = client.get(reverse("employee-creation", kwargs={"token": self.TOKEN}))
        self.assertEqual(page.status_code, 200)
        form = page.context["form"]
        self.assertEqual(form.initial["employee_first_name"], "Riya")
        self.assertEqual(form.initial["employee_last_name"], "Kapoor")
        # the required fields are starred, Country and State included
        html = page.content.decode()
        self.assertIn('oh-label--req" for="id_country"', html)
        self.assertIn('oh-label--req" for="id_state"', html)
        self.assertIn('oh-label--req" for="id_children"', html)
        # the page script already stars a field with a "required" attribute: a second star doubled it
        first_name_input = re.search(r'<input[^>]*id="id_employee_first_name"[^>]*>', html).group(0)
        self.assertIn(" required", first_name_input)
        self.assertNotIn('oh-label--req" for="id_employee_first_name"', html)

    def test_children_is_not_needed_when_single(self):
        form = EmployeeCreationForm(data={**VALID, "marital_status": "single"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["children"], 0)

    def test_children_is_needed_when_married(self):
        form = EmployeeCreationForm(data={**VALID, "marital_status": "married"})
        self.assertFalse(form.is_valid())
        self.assertIn("children", form.errors)
        form = EmployeeCreationForm(data={**VALID, "marital_status": "married", "children": "1"})
        self.assertTrue(form.is_valid(), form.errors)
