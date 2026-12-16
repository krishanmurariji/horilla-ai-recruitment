"""
The requests after a generic page work whichever server process serves them.

The dev and production servers run several gunicorn workers. A list's Bulk Update
and import, a form's "Dynamic create" pop-up and the delete confirmation's lists
used URLs added to urlpatterns while the page was served: only the worker that
served the page knew them (any other answered 404, and so did that one after a
restart), and urlpatterns grew with every page. They are now fixed routes; what
they need is in the cache (a database table every worker reads) or in their URL.

Each test serves the page, then puts the URLs back as a freshly started worker has
them before calling the request after it, the way another worker would serve it.
"""

import html
import io
import re

import openpyxl
from django.core.cache import cache as CACHE
from django.template import engines
from django.test import override_settings
from django.urls import clear_url_caches, resolve, reverse

import horilla.urls
from employee.models import Employee
from horilla.test_access_control import HX, AccessTestCase, grant
from recruitment.models import Candidate, Recruitment, Skill, Stage


def found(pattern, response):
    """The first group of pattern in the response's HTML, its entities decoded."""
    match = re.search(pattern, response.content.decode())
    assert match, f"{pattern!r} not in the page"
    return html.unescape(match.group(1))


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)
class FollowUpTestCase(AccessTestCase):
    def setUp(self):
        super().setUp()
        # base's context processor module adds a URL when imported (the
        # middleware imports it when a worker starts): every worker has it.
        for engine in engines.all():
            getattr(engine, "engine", None) and engine.engine.template_context_processors
        self.start_up_urls = list(horilla.urls.urlpatterns)
        self.addCleanup(self.as_another_process)

    def as_another_process(self):
        """
        The URLs as another worker has them: those every worker adds at start-up.
        Fails if serving the page added any.
        """
        added = len(horilla.urls.urlpatterns) - len(self.start_up_urls)
        horilla.urls.urlpatterns[:] = self.start_up_urls
        clear_url_caches()
        self.assertEqual(added, 0, "serving the page added URLs to urlpatterns")

    def make_pipeline(self):
        self.recruitment = Recruitment.objects.bulk_create(
            [Recruitment(title="Dev hiring")]
        )[0]
        self.new, self.interview = Stage.objects.bulk_create(
            [
                Stage(
                    recruitment_id=self.recruitment,
                    stage="New",
                    stage_type="initial",
                    sequence=1,
                ),
                Stage(
                    recruitment_id=self.recruitment,
                    stage="Interview",
                    stage_type="interview",
                    sequence=2,
                ),
            ]
        )
        self.asha, self.ravi = Candidate.objects.bulk_create(
            [
                Candidate(
                    name="Asha",
                    email="asha@example.com",
                    recruitment_id=self.recruitment,
                    stage_id=self.new,
                ),
                Candidate(
                    name="Ravi",
                    email="ravi@example.com",
                    recruitment_id=self.recruitment,
                    stage_id=self.new,
                ),
            ]
        )


class ListBulkUpdateTests(FollowUpTestCase):
    def test_candidate_list_bulk_update_in_another_process(self):
        self.make_pipeline()
        grant(self.hr_user, "recruitment", "view_candidate", "change_candidate")
        client = self.client_for(self.hr_user)
        page = client.get(reverse("list-candidate"), **HX)
        self.assertEqual(page.status_code, 200)
        bulk_form_url = found(r'hx-post="(/list-action/[^"]+/bulk-form/[^"]*)"', page)

        self.as_another_process()
        self.assertEqual(resolve(bulk_form_url.split("?")[0]).url_name, "list-action")
        ids = str([self.asha.pk, self.ravi.pk])
        form = client.post(bulk_form_url, {"instance_ids": ids}, **HX)
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "(2 Records)")
        bulk_update_url = found(
            r'hx-post="(/list-action/[^"]+/bulk-update/[^"]*)"', form
        )

        self.as_another_process()
        saved = client.post(
            bulk_update_url, {"instance_ids": ids, "gender": "female"}, **HX
        )
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn(b"<form", saved.content)  # saved: the modal closes
        self.assertEqual(
            set(Candidate.objects.filter(pk__in=[self.asha.pk, self.ravi.pk])
                .values_list("gender", flat=True)),
            {"female"},
        )

    def test_pipeline_stage_list_bulk_update_in_another_process(self):
        self.make_pipeline()
        grant(self.hr_user, "recruitment", "view_recruitment", "change_candidate")
        client = self.client_for(self.hr_user)
        # the pipeline page keeps its candidates in the cache for its stage lists
        CACHE.set(
            client.session.session_key + "pipeline",
            {"candidates": Candidate.objects.all()},
        )
        page = client.get(
            reverse(
                "candidate-lists-cbv",
                kwargs={"stage_id": self.new.pk, "rec_id": self.recruitment.pk},
            ),
            **HX,
        )
        self.assertEqual(page.status_code, 200)
        bulk_form_url = found(r'hx-post="(/list-action/[^"]+/bulk-form/[^"]*)"', page)

        self.as_another_process()
        ids = str([self.asha.pk])
        form = client.post(bulk_form_url, {"instance_ids": ids}, **HX)
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "Interview")  # the job's own stages
        bulk_update_url = found(
            r'hx-post="(/list-action/[^"]+/bulk-update/[^"]*)"', form
        )

        self.as_another_process()
        saved = client.post(
            bulk_update_url, {"instance_ids": ids, "stage_id": self.interview.pk}, **HX
        )
        self.assertEqual(saved.status_code, 200)
        # the list's own selected-records key, set by its get() on the page
        self.assertContains(saved, f"#selectedCandidateRecords{self.new.pk}")
        asha = Candidate.objects.get(pk=self.asha.pk)
        self.assertEqual(asha.stage_id_id, self.interview.pk)
        self.assertEqual(asha.history_set.first().history_user_id, self.hr_user.pk)
        self.assertEqual(Candidate.objects.get(pk=self.ravi.pk).stage_id_id, self.new.pk)

    def test_a_stage_manager_may_bulk_update_in_another_process(self):
        # the permission is read from the stage, not the page's candidates
        self.make_pipeline()
        self.new.stage_managers.add(self.mgr)
        grant(self.mgr_user, "recruitment", "view_recruitment")
        client = self.client_for(self.mgr_user)
        CACHE.set(
            client.session.session_key + "pipeline",
            {"candidates": Candidate.objects.all()},
        )
        page = client.get(
            reverse(
                "candidate-lists-cbv",
                kwargs={"stage_id": self.new.pk, "rec_id": self.recruitment.pk},
            ),
            **HX,
        )
        bulk_form_url = found(r'hx-post="(/list-action/[^"]+/bulk-form/[^"]*)"', page)
        self.as_another_process()
        form = client.post(bulk_form_url, {"instance_ids": str([self.asha.pk])}, **HX)
        self.assertEqual(form.status_code, 200)
        self.assertNotEqual(form.content, b"You dont have permission")

    def test_another_session_cannot_use_the_lists_url(self):
        self.make_pipeline()
        for user in (self.hr_user, self.stranger_user):
            grant(user, "recruitment", "view_candidate", "change_candidate")
        page = self.client_for(self.hr_user).get(reverse("list-candidate"), **HX)
        bulk_form_url = found(r'hx-post="(/list-action/[^"]+/bulk-form/[^"]*)"', page)
        response = self.client_for(self.stranger_user).post(
            bulk_form_url, {"instance_ids": str([self.asha.pk])}, **HX
        )
        self.assertEqual(response.status_code, 404)

    def test_an_unknown_action_or_token_is_not_found(self):
        client = self.client_for(self.hr_user)
        for url in ("/list-action/nosuchtoken/bulk-form/", "/list-action/x/delete-all/"):
            self.assertEqual(client.post(url, **HX).status_code, 404)

    def test_pages_add_no_urls(self):
        self.make_pipeline()
        grant(self.hr_user, "recruitment", "view_candidate", "change_candidate")
        client = self.client_for(self.hr_user)
        for _ in range(3):
            self.assertEqual(client.get(reverse("list-candidate"), **HX).status_code, 200)
        self.assertEqual(
            len(horilla.urls.urlpatterns), len(self.start_up_urls)
        )


class ListImportTests(FollowUpTestCase):
    def test_employee_import_sheet_and_import_in_another_process(self):
        grant(self.hr_user, "employee", "view_employee", "add_employee", "change_employee")
        # The sheet carries every column back, and a blank cell of a required one
        # is refused: a real employee has a phone and a login with a password.
        self.owner_user.set_password("Owner@12345")
        self.owner_user.save()
        Employee.objects.filter(pk=self.owner.pk).update(phone="9000000001")
        client = self.client_for(self.hr_user)
        page = client.get(reverse("employees-list"), **HX)
        self.assertEqual(page.status_code, 200)
        sheet_url = found(r'action="(/list-action/[^"]+/import-sheet/[^"]*)"', page)
        import_url = found(r'hx-post="(/list-action/[^"]+/import/[^"]*)"', page)

        self.as_another_process()
        # the sheet of the selected employees, a plain form post (no htmx)
        sheet = client.post(sheet_url, {"selected_ids": str([self.owner.pk])})
        self.assertEqual(sheet.status_code, 200)
        self.assertIn("spreadsheetml", sheet["Content-Type"])
        workbook = openpyxl.load_workbook(io.BytesIO(sheet.content))
        rows = list(workbook.active.iter_rows(values_only=True))
        header = list(rows[0])
        self.assertEqual(len(rows), 2)  # the header and the selected employee

        # the sheet sent back with a new last name updates that employee
        last_name = header.index("Last Name")
        workbook.active.cell(row=2, column=last_name + 1, value="Renamed")
        upload = io.BytesIO()
        workbook.save(upload)
        upload.seek(0)
        upload.name = "employees.xlsx"

        self.as_another_process()
        imported = client.post(import_url, {"file": upload}, **HX)
        self.assertEqual(imported.status_code, 200)
        self.assertNotContains(imported, "Traceback")
        self.assertEqual(
            Employee.objects.get(pk=self.owner.pk).employee_last_name, "Renamed"
        )


class DynamicCreateTests(FollowUpTestCase):
    def test_dynamic_create_in_another_process(self):
        grant(self.hr_user, "recruitment", "view_recruitment", "add_recruitment")
        client = self.client_for(self.hr_user)
        page = client.get(reverse("recruitment-create"), **HX)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, client.session.session_key)
        pop_up_url = found(r'hx-get="(/dynamic-create/skills/[^"]*)"', page)

        self.as_another_process()
        pop_up = client.get(pop_up_url, **HX)
        self.assertEqual(pop_up.status_code, 200)
        self.assertContains(pop_up, 'name="title"')

        self.as_another_process()
        created = client.post(pop_up_url, {"title": "Kotlin"}, **HX)
        self.assertEqual(created.status_code, 200)
        skill = Skill.objects.get(title="Kotlin")
        # what the form's select field reloads with: the new skill
        self.assertEqual(
            CACHE.get(client.session.session_key + "cbv" + "skills")["value"], skill.pk
        )

    def test_a_field_no_form_offered_is_not_found(self):
        client = self.client_for(self.hr_user)
        response = client.get("/dynamic-create/skills/?dynamic_field=skills", **HX)
        self.assertEqual(response.status_code, 404)


class DeleteConfirmationListTests(FollowUpTestCase):
    def test_related_lists_and_their_bulk_update_in_another_process(self):
        self.make_pipeline()
        grant(
            self.hr_user,
            "recruitment",
            "delete_recruitment",
            "change_candidate",
        )
        client = self.client_for(self.hr_user)
        page = client.get(
            reverse("generic-delete")
            + f"?model=recruitment.Recruitment&pk={self.recruitment.pk}",
            **HX,
        )
        self.assertEqual(page.status_code, 200)
        list_url = found(
            r'hx-get="(/generic-delete-related/recruitment\.Recruitment/'
            rf'{self.recruitment.pk}/recruitment\.Candidate/)"',
            page,
        )

        self.as_another_process()
        related = client.get(list_url, **HX)
        self.assertEqual(related.status_code, 200)
        self.assertContains(related, "Asha")
        self.assertContains(related, "Ravi")
        bulk_form_url = found(
            r'hx-post="(/list-action/[^"]+/bulk-form/[^"]*)"', related
        )

        self.as_another_process()
        form = client.post(
            bulk_form_url, {"instance_ids": str([self.asha.pk])}, **HX
        )
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, 'name="recruitment_id"')

    def test_the_lists_need_the_delete_permission(self):
        self.make_pipeline()
        url = reverse(
            "generic-delete-related",
            kwargs={
                "delete_model": "recruitment.Recruitment",
                "delete_pk": str(self.recruitment.pk),
                "related_model": "recruitment.Candidate",
            },
        )
        response = self.client_for(self.stranger_user).get(url, **HX)
        self.assertNotContains(response, "Asha")
