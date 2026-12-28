"""
An interviewer without HR permissions can open the Interview page the menu shows them, sees only the
interviews they are on, and can't open someone else's interview. Scheduling, editing and deleting an interview
each have their own permission, and every button shows only to whoever its form lets in.
"""

import datetime
import importlib

from django.apps import apps as django_apps
from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.test_access_control import HX, AccessTestCase, grant, make_employee
from recruitment.models import Candidate, InterviewSchedule, Recruitment
from recruitment.sidebar import interview_accessibility

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class InterviewerAccessTests(AccessTestCase):
    def setUp(self):
        super().setUp()
        company = Company.objects.create(company="Test Co", address="x", country="x", state="x", city="x", zip="0")
        department = Department.objects.create(department="Eng")
        job = JobPosition.objects.create(job_position="Dev", department_id=department)
        recruitment = Recruitment.objects.create(
            title="Dev", closed=False, is_active=True, company_id=company, job_position_id=job
        )
        recruitment.open_positions.add(job)
        self.interviewer_user, self.interviewer = make_employee("panel_member")
        self.other_user, self.other = make_employee("other_panel")
        self.outsider_user, _ = make_employee("not_on_a_panel")
        candidate = Candidate.objects.create(
            name="Jane Doe", email="jane@example.com", recruitment_id=recruitment, job_position_id=job
        )
        self.mine = InterviewSchedule.objects.create(
            candidate_id=candidate, interview_date=datetime.date.today(), interview_time=datetime.time(15)
        )
        self.mine.employee_id.add(self.interviewer)
        self.theirs = InterviewSchedule.objects.create(
            candidate_id=candidate, interview_date=datetime.date.today(), interview_time=datetime.time(16)
        )
        self.theirs.employee_id.add(self.other)

    def test_the_interviewer_can_open_the_interview_page(self):
        response = self.client_for(self.interviewer_user).get(reverse("interview-view"))
        self.assertEqual(response.status_code, 200)

    def test_the_list_shows_only_their_interviews(self):
        response = self.client_for(self.interviewer_user).get(reverse("interview-list-view"), **HX)
        self.assertEqual(response.status_code, 200)
        ids = {obj.pk for obj in response.context["queryset"]}
        self.assertEqual(ids, {self.mine.pk})

    def test_they_can_open_their_interview_but_not_someone_elses(self):
        client = self.client_for(self.interviewer_user)
        shown = client.get(reverse("interview-detail-view", args=[self.mine.pk]), **HX)
        self.assertEqual(shown.context["object"], self.mine)
        # the generic detail view answers "No record found" instead of showing someone else's interview
        hidden = client.get(reverse("interview-detail-view", args=[self.theirs.pk]), **HX)
        self.assertIsNone(hidden.context and hidden.context.get("object"))

    def test_someone_on_no_panel_is_still_turned_away(self):
        response = self.client_for(self.outsider_user).get(reverse("interview-view"))
        self.assertNotEqual(response.status_code, 200)

    def test_the_menu_link_matches(self):
        class Req:
            pass

        for user, expected in ((self.interviewer_user, True), (self.outsider_user, False)):
            req = Req()
            req.user = user
            self.assertEqual(interview_accessibility(req), expected)

    def test_an_interviewer_gets_no_edit_button_the_edit_form_would_refuse(self):
        client = self.client_for(self.interviewer_user)
        edit_url = reverse("edit-interview", args=[self.mine.pk])
        self.assertNotContains(client.get(reverse("interview-list-view"), **HX), edit_url)
        self.assertNotContains(client.get(reverse("interview-detail-view", args=[self.mine.pk]), **HX), edit_url)

    def test_a_recruitment_manager_gets_the_edit_button_and_the_form(self):
        self.mine.candidate_id.recruitment_id.recruitment_managers.add(self.interviewer)
        client = self.client_for(self.interviewer_user)
        edit_url = reverse("edit-interview", args=[self.mine.pk])
        self.assertContains(client.get(reverse("interview-list-view"), **HX), edit_url)
        self.assertContains(client.get(reverse("interview-detail-view", args=[self.mine.pk]), **HX), edit_url)
        self.assertContains(client.get(edit_url, **HX), "<form")

    # one permission per action ------------------------------------------------
    def urls(self):
        candidate = self.mine.candidate_id
        return {
            "add_interviewschedule": reverse("interview-schedule", args=[candidate.pk]),
            "change_interviewschedule": reverse("edit-interview", args=[self.mine.pk]),
            "delete_interviewschedule": reverse("delete-interview", args=[self.mine.pk]),
        }

    def person_with(self, *codenames):
        user, _ = make_employee("holds_" + "_".join(c.split("_")[0] for c in codenames))
        grant(user, "recruitment", *codenames)
        return user

    def test_scheduling_does_not_include_editing(self):
        client = self.client_for(self.person_with("add_interviewschedule", "view_interviewschedule", "view_recruitment"))
        edit_url = reverse("edit-interview", args=[self.mine.pk])
        self.assertContains(client.get(reverse("create-interview-schedule"), **HX), "<form")
        self.assertTemplateUsed(client.get(edit_url, **HX), "decorator_404.html")
        self.assertNotContains(client.get(reverse("interview-list-view"), **HX), edit_url)
        self.assertNotContains(client.get(reverse("interview-detail-view", args=[self.mine.pk]), **HX), edit_url)
        # saving is refused as well, before anything is read from the form
        refused = client.post(edit_url, {"interview_time": "09:00"}, **HX)
        self.assertTemplateUsed(refused, "decorator_404.html")
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.interview_time, datetime.time(15))

    def test_editing_needs_only_its_own_permission(self):
        client = self.client_for(self.person_with("change_interviewschedule", "view_interviewschedule", "view_recruitment"))
        edit_url = reverse("edit-interview", args=[self.mine.pk])
        self.assertContains(client.get(edit_url, **HX), "<form")
        self.assertContains(client.get(reverse("interview-list-view"), **HX), edit_url)
        self.assertContains(client.get(reverse("interview-detail-view", args=[self.mine.pk]), **HX), edit_url)
        self.assertTemplateUsed(client.get(reverse("create-interview-schedule"), **HX), "decorator_404.html")
        self.assertTemplateUsed(
            client.get(reverse("interview-schedule", args=[self.mine.candidate_id.pk]), **HX), "decorator_404.html"
        )

    def test_the_candidate_tab_shows_each_button_to_whoever_its_form_lets_in(self):
        tab = f"/candidateprofileview-Scheduled Interviews/{self.mine.candidate_id.pk}/"
        urls = self.urls()
        page = self.client_for(self.person_with("view_candidate")).get(tab, **HX)
        self.assertEqual(page.status_code, 200)
        for url in urls.values():
            self.assertNotContains(page, url)
        for codename, url in urls.items():
            page = self.client_for(self.person_with("view_candidate", codename)).get(tab, **HX)
            self.assertContains(page, url, msg_prefix=codename)
            for other in set(urls.values()) - {url}:
                self.assertNotContains(page, other, msg_prefix=codename)
        self.mine.candidate_id.recruitment_id.recruitment_managers.add(self.interviewer)
        page = self.client_for(self.interviewer_user).get(tab, **HX)
        for url in urls.values():
            self.assertContains(page, url)

    def test_the_interviewers_own_tab_shows_edit_and_delete_by_permission(self):
        tab = reverse("employee-interview-tab")
        urls = self.urls()
        edit_url, delete_url = urls["change_interviewschedule"], urls["delete_interviewschedule"]
        page = self.client_for(self.interviewer_user).get(tab, **HX)
        self.assertContains(page, "panel_member")  # the interview is listed, with its interviewer
        self.assertNotContains(page, edit_url)
        self.assertNotContains(page, delete_url)
        grant(self.interviewer_user, "recruitment", "change_interviewschedule")
        page = self.client_for(self.interviewer_user).get(tab, **HX)
        self.assertContains(page, edit_url)
        self.assertNotContains(page, delete_url)
        grant(self.interviewer_user, "recruitment", "delete_interviewschedule")
        self.assertContains(self.client_for(self.interviewer_user).get(tab, **HX), delete_url)


class InterviewEditPermissionMigrationTests(AccessTestCase):
    """Editing used to come with add_interviewschedule: the migration gives whoever held it the new permission."""

    def test_whoever_could_edit_keeps_it(self):
        migration = importlib.import_module("recruitment.migrations.0070_interview_edit_permission")
        add = Permission.objects.get(content_type__app_label="recruitment", codename="add_interviewschedule")
        change = Permission.objects.get(content_type__app_label="recruitment", codename="change_interviewschedule")
        schedulers = Group.objects.create(name="Schedulers (test)")
        schedulers.permissions.add(add)
        both = Group.objects.create(name="Schedule and edit (test)")
        both.permissions.add(add, change)
        neither = Group.objects.create(name="No interviews (test)")
        direct_user, _ = make_employee("direct_add")
        direct_user.user_permissions.add(add)
        grouped_user, _ = make_employee("add_and_group_change")
        grouped_user.user_permissions.add(add)
        grouped_user.groups.add(both)
        plain_user, _ = make_employee("no_interview_perms")

        migration.keep_who_could_edit(django_apps, None)
        migration.keep_who_could_edit(django_apps, None)  # a second run changes nothing more

        self.assertEqual(set(schedulers.permissions.all()), {add, change})
        self.assertEqual(set(both.permissions.all()), {add, change})
        self.assertFalse(neither.permissions.exists())
        self.assertEqual(set(direct_user.user_permissions.all()), {add, change})
        # their group already lets them edit, so they get nothing of their own
        self.assertEqual(set(grouped_user.user_permissions.all()), {add})
        self.assertFalse(plain_user.user_permissions.filter(pk=change.pk).exists())
