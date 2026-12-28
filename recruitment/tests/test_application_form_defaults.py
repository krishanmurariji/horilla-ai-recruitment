"""The public application form: Gender starts unanswered instead of on "Male"."""

from django.test import override_settings

from base.models import Company, Department, JobPosition
from horilla.isolated_testcase import IsolatedTestCase
from recruitment.forms import ApplicationForm
from recruitment.models import Recruitment

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class ApplicationFormDefaults(IsolatedTestCase):
    def setUp(self):
        company = Company.objects.create(company="AF Co", address="x", country="x", state="x", city="x", zip="00000")
        job = JobPosition.objects.create(job_position="Dev", department_id=Department.objects.create(department="Eng"))
        Recruitment.objects.create(title="AF", company_id=company, job_position_id=job, is_published=True)

    def test_gender_starts_unanswered(self):
        form = ApplicationForm()
        self.assertEqual(form.initial.get("gender"), "")
        self.assertEqual(form.fields["gender"].choices[0][0], "")
        self.assertRegex(str(form["gender"]), r'<option value=""\s+selected')
        self.assertNotRegex(str(form["gender"]), r'value="male"\s+selected')
