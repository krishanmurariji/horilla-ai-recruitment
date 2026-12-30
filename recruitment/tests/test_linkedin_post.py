"""
The LinkedIn post of a job opening: drafted from what is typed in the form, edited there, and posted
word for word. Nothing here talks to LinkedIn or the AI.
"""

import json
from unittest import mock

from django.contrib.messages.storage.fallback import FallbackStorage
from django.template import Context, Template
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from base.models import Company, Department, IntegrationApps, JobPosition
from horilla.test_access_control import HX, AccessTestCase, grant
from recruitment.ai_linkedin_post import LinkedInPostGenerationError
from recruitment.models import LinkedInAccount, Recruitment, Skill
from recruitment.views import linkedin

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
AI = "recruitment.views.linkedin.generate_linkedin_post_text"


class TextTests(SimpleTestCase):
    def test_brackets_are_escaped_and_hashtags_kept(self):
        self.assertEqual(
            linkedin._escape_little_text("Dev (Python) @HQ, C# #Hiring a_b"),
            r"Dev \(Python\) \@HQ, C\# #Hiring a\_b",
        )

    def test_the_careers_page_shows_plain_words(self):
        page = Template("{% load recruitmentfilters %}{{ text|plain_text }}").render(
            Context({"text": "<p>Roles &amp; Responsibilities</p><ul><li>Build</li><li>&lt;b&gt;</li></ul>"})
        )
        self.assertEqual(page, "Roles &amp; Responsibilities Build &lt;b&gt;")


@override_settings(STORAGES=PLAIN_STATIC)
class LinkedInPostTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(company="Post Co", address="x", country="x", state="x", city="x", zip="0")
        self.job = JobPosition.objects.create(
            job_position="Dev", department_id=Department.objects.create(department="Eng")
        )
        self.account = LinkedInAccount.objects.create(username="HR page", email="hr@example.com", sub_id="abc")
        IntegrationApps.objects.update_or_create(app_label="linkedin", defaults={"is_enabled": True})
        self.recruitment = Recruitment.objects.create(
            title="Dev", company_id=self.company, description="<p>Build things</p>", publish_in_linkedin=True
        )

    def draft(self, user, **data):
        return self.client_for(user).post(reverse("linkedin-post-draft"), data)

    def test_the_draft_uses_the_form_and_saves_nothing(self):
        grant(self.hr_user, "recruitment", "add_recruitment")
        skill = Skill.objects.create(title="Django")
        before = Recruitment.objects.count()
        with mock.patch(AI, return_value="We're hiring!") as write:
            response = self.draft(
                self.hr_user, title="Tester", description="<p>Test it</p>", skills=[skill.pk],
                company_id=self.company.pk, vacancy="3",
            )
        self.assertEqual(response.json(), {"text": "We're hiring!"})
        job, description, skills = write.call_args.args
        self.assertEqual((job.title, job.company_id, job.vacancy), ("Tester", self.company, 3))
        self.assertEqual((description, skills), ("Test it", ["Django"]))
        self.assertEqual(Recruitment.objects.count(), before)

    def test_without_the_ai_the_plain_template_is_offered(self):
        grant(self.hr_user, "recruitment", "add_recruitment")
        with mock.patch(AI, side_effect=LinkedInPostGenerationError("down")):
            text = self.draft(self.hr_user, title="Tester", description="<p>Test it</p>").json()["text"]
        self.assertIn("Tester", text)
        self.assertIn("Test it", text)

    def test_only_people_who_may_save_the_form(self):
        with mock.patch(AI) as write:
            self.assertEqual(self.draft(self.hr_user, title="x").status_code, 403)
            grant(self.hr_user, "recruitment", "add_recruitment")
            self.assertEqual(self.draft(self.hr_user, title=" ").status_code, 400)
            self.assertEqual(self.client_for(self.hr_user).get(reverse("linkedin-post-draft")).status_code, 405)
        write.assert_not_called()

    def publish(self):
        request = RequestFactory().post("/", HTTP_HOST="localhost")
        request.session = {}
        request._messages = FallbackStorage(request)
        answer = mock.Mock(status_code=201, headers={"x-restli-id": "urn:li:share:1"})
        with mock.patch("recruitment.views.linkedin.requests.post", return_value=answer) as post:
            self.assertTrue(linkedin.post_recruitment_in_linkedin(request, self.recruitment, self.account))
        return json.loads(post.call_args.kwargs["data"])["commentary"]

    def test_the_edited_text_is_posted_as_it_is(self):
        self.recruitment.linkedin_post_text = "Join us!\n#Hiring"
        with mock.patch(AI) as write:
            self.assertEqual(self.publish(), "Join us!\n#Hiring")
        write.assert_not_called()

    def test_left_empty_it_is_written_automatically(self):
        with mock.patch(AI, return_value="Auto post"):
            self.assertEqual(self.publish(), "Auto post")

    def form_data(self, **extra):
        return {
            "title": "Dev", "description": "<p>Build things</p>", "open_positions": [self.job.pk],
            "start_date": "2027-01-01", "vacancy": "1", "company_id": self.company.pk, "is_published": "on",
            "publish_in_linkedin": "on", "linkedin_accounts": [self.account.pk], **extra,
        }

    def test_the_form_saves_the_text_and_a_changed_text_is_posted_again(self):
        self.hr_user.is_superuser = True
        self.hr_user.save()
        client = self.client_for(self.hr_user)
        url = reverse("recruitment-update", args=[self.recruitment.pk])
        self.assertContains(client.get(url, **HX), 'id="linkedinPostBox"')
        target = "recruitment.cbv.recruitment_view.post_recruitment_in_linkedin"
        with mock.patch(target, return_value=True) as post:
            client.post(url, self.form_data(linkedin_post_text="One\r\nTwo"), **HX)
            self.recruitment.refresh_from_db()
            self.assertEqual(self.recruitment.linkedin_post_text, "One\nTwo")
            client.post(url, self.form_data(linkedin_post_text="One\r\nTwo"), **HX)
            self.assertEqual(post.call_count, 1)
            client.post(url, self.form_data(linkedin_post_text="Three"), **HX)
            self.assertEqual(post.call_count, 2)

    def test_no_box_when_linkedin_is_switched_off(self):
        IntegrationApps.objects.filter(app_label="linkedin").update(is_enabled=False)
        self.hr_user.is_superuser = True
        self.hr_user.save()
        page = self.client_for(self.hr_user).get(reverse("recruitment-update", args=[self.recruitment.pk]), **HX)
        self.assertNotContains(page, "linkedinPostBox")
