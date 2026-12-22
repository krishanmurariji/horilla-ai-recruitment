"""
vertex/tests/test_status_forms.py

Status update forms by department: which form a person fills in (their department's, else the default, else the
built-in one), what the status update modal asks, what an update keeps, how the project's Status tab shows the
answers, and HR's "Status Update Forms" page under Settings > Vertex, one permission per action.
"""

import re

from django.urls import reverse
from django.utils import timezone

from base.models import Department
from employee.models import EmployeeWorkInformation
from vertex import status_forms as sf
from vertex.forms import StatusUpdateForm
from vertex.models import (
    ProjectRole,
    StatusFormQuestion,
    StatusFormTemplate,
    StatusUpdate,
    StatusUpdateAnswer,
)
from vertex.tests.test_projects import HX, VertexTestBase, grant, join, make_employee, make_project

URL = "vertex-status-forms"
Q = sf.Question


def put_in(employee, department):
    info = EmployeeWorkInformation.objects.get(employee_id=employee)
    info.department_id = department
    info.save()


def save_form(department, questions):
    template = StatusFormTemplate.objects.create(department=department)
    for position, q in enumerate(questions):
        StatusFormQuestion.objects.create(
            template=template, key=q.key, label=q.label, question_type=q.type, required=q.required,
            help_text=q.help_text, options="\n".join(q.options), internal=q.internal, position=position,
        )
    return template


SALES_FORM = [
    Q("work_completed", "Calls and meetings today", sf.LONG_TEXT, True, "", (), False),
    Q("", "Leads contacted", sf.NUMBER, True, "", (), False),
    Q("", "Pipeline stage", sf.CHOICE, False, "", ("Prospect", "Proposal", "Closed"), False),
    Q("", "Follow-up date", sf.DATE, False, "", (), False),
    Q("", "Needs manager help", sf.YES_NO, False, "", (), True),
    Q(sf.CLIENT_SUMMARY, "Client-shareable summary", sf.LONG_TEXT, False, "", (), False),
]


class ResolveTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.sales = Department.objects.create(department="Sales")
        self.eng = Department.objects.create(department="Engineering")

    def test_with_no_saved_form_everyone_gets_the_built_in_form(self):
        for department in (None, self.sales):
            resolved = sf.resolve(department)
            self.assertEqual((resolved["source"], [q.key for q in resolved["questions"]]), ("built_in", sf.BUILT_IN_KEYS))

    def test_a_saved_default_form_is_used_by_departments_without_their_own(self):
        save_form(None, [sf.BUILT_IN[0], Q("", "Mood", sf.SHORT_TEXT, False, "", (), False)])
        self.assertEqual(sf.resolve(self.eng)["source"], "default")
        self.assertEqual([q.label for q in sf.resolve(None)["questions"]], ["Work completed", "Mood"])

    def test_a_department_form_wins_for_that_department_only(self):
        save_form(None, [sf.BUILT_IN[0]])
        save_form(self.sales, SALES_FORM)
        self.assertEqual(sf.resolve(self.sales)["source"], "department")
        self.assertEqual(sf.resolve(self.sales)["questions"][2].options, ("Prospect", "Proposal", "Closed"))
        self.assertEqual(sf.resolve(self.eng)["source"], "default")

    def test_one_form_per_department_and_one_default(self):
        from django.db import IntegrityError, transaction

        save_form(None, [sf.BUILT_IN[0]])
        save_form(self.sales, [sf.BUILT_IN[0]])
        for department in (None, self.sales):
            with self.assertRaises(IntegrityError), transaction.atomic():
                StatusFormTemplate.objects.create(department=department)

    def test_answers_read_well(self):
        self.assertEqual(str(sf.display_value(sf.YES_NO, "yes")), "Yes")
        self.assertEqual(sf.display_value(sf.DATE, "2027-03-04"), "04 Mar 2027")
        self.assertEqual(sf.display_value(sf.NUMBER, "12.50"), "12.5")
        self.assertEqual(sf.display_value(sf.SHORT_TEXT, ""), "")


class SubmitTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.sales = Department.objects.create(department="Sales")
        self.dev = make_employee("Dev", "dev@example.com", "9310000001")
        self.seller = make_employee("Seller", "seller@example.com", "9310000002")
        put_in(self.seller, self.sales)
        self.project = make_project("SFP")
        for person in (self.dev, self.seller):
            join(self.project, person)
            grant(person, "view_statusupdate", "add_statusupdate", "view_project")
        save_form(self.sales, SALES_FORM)

    def base(self, **extra):
        data = {
            "project": self.project.pk, "update_date": timezone.localdate().isoformat(), "billable_hours": "6",
            "non_billable_hours": "1", "status": "on_track",
        }
        data.update(extra)
        return data

    def field_names(self, employee):
        page = self.login(employee).get(reverse("vertex-status-new"), **HX)
        return page, page.context["form"]

    def test_someone_without_a_department_form_sees_the_form_as_it_was(self):
        page, form = self.field_names(self.dev)
        self.assertEqual(list(form.fields), [
            "project", "update_date", "billable_hours", "non_billable_hours", "status", "work_completed",
            "next_planned_work", "blockers", "dependencies", "client_shareable_summary", "internal_note",
        ])
        self.assertContains(page, "Work completed")

    def test_a_department_form_asks_its_own_questions_under_the_fixed_fields(self):
        page, form = self.field_names(self.seller)
        names = list(form.fields)
        self.assertEqual(names[:6], ["project", "update_date", "billable_hours", "non_billable_hours", "status", "work_completed"])
        self.assertEqual(len(names), 5 + len(SALES_FORM))
        for gone in ("blockers", "internal_note", "next_planned_work"):
            self.assertNotIn(gone, names)
        for text in ("Calls and meetings today", "Leads contacted", "Pipeline stage", "Proposal", "Needs manager help"):
            self.assertContains(page, text)

    def test_the_visibility_heading_only_heads_the_client_summary_and_internal_note(self):
        _page, form = self.field_names(self.dev)  # built-in form: summary and internal note come last
        self.assertEqual(form.vm_sections, {"work_completed": "Progress", "client_shareable_summary": "Visibility"})
        _page, form = self.field_names(self.seller)  # the sales form ends with the summary
        self.assertEqual(form.vm_sections.get("client_shareable_summary"), "Visibility")
        template = StatusFormTemplate.objects.get(department=self.sales)
        template.questions.filter(key="client_shareable_summary").update(position=0)
        template.questions.filter(key="work_completed").update(position=9)
        _page, form = self.field_names(self.seller)  # questions of the department's own follow it now
        self.assertEqual(form.vm_sections, {"client_shareable_summary": "Progress"})

    def answers(self, employee, **values):
        _page, form = self.field_names(employee)
        return {name: values[q.label] for q, name in zip(form.questions, form.question_names) if q.label in values}

    def test_a_submitted_update_keeps_its_questions_and_answers(self):
        data = self.base(**self.answers(
            self.seller, **{
                "Calls and meetings today": "Met Acme", "Leads contacted": "12", "Pipeline stage": "Proposal",
                "Follow-up date": "2027-01-15", "Needs manager help": "yes", "Client-shareable summary": "Going well",
            }
        ))
        self.login(self.seller).post(reverse("vertex-status-new"), data, **HX)
        update = StatusUpdate.objects.get()
        self.assertEqual((update.work_completed, update.client_shareable_summary, update.blockers), ("Met Acme", "Going well", ""))
        self.assertEqual(
            list(update.answers.values_list("label", "value")),
            [("Calls and meetings today", "Met Acme"), ("Leads contacted", "12"), ("Pipeline stage", "Proposal"),
             ("Follow-up date", "2027-01-15"), ("Needs manager help", "yes"), ("Client-shareable summary", "Going well")],
        )
        # HR changes the form later: the update keeps what it was asked
        StatusFormTemplate.objects.filter(department=self.sales).delete()
        self.assertEqual(update.answers.count(), 6)
        self.assertEqual(update.answers.get(position=1).label, "Leads contacted")

    def test_the_built_in_form_also_keeps_a_copy_of_its_questions(self):
        self.login(self.dev).post(reverse("vertex-status-new"), self.base(work_completed="Fixed bug", blockers="CI down"), **HX)
        update = StatusUpdate.objects.get()
        self.assertEqual(update.answers.count(), len(sf.BUILT_IN))
        self.assertEqual(update.answers.get(key="blockers").value, "CI down")

    def test_the_answers_are_checked(self):
        good = {
            "Calls and meetings today": "Met Acme", "Leads contacted": "12", "Pipeline stage": "Proposal",
            "Follow-up date": "2027-01-15", "Needs manager help": "no",
        }
        for bad in (
            {"Leads contacted": ""},  # required
            {"Leads contacted": "a dozen"},
            {"Pipeline stage": "Won big"},  # not one of the options
            {"Follow-up date": "15/01/2027"},
            {"Needs manager help": "maybe"},
            {"Calls and meetings today": "   "},
        ):
            values = {**good, **bad}
            self.login(self.seller).post(reverse("vertex-status-new"), self.base(**self.answers(self.seller, **values)), **HX)
        self.assertFalse(StatusUpdate.objects.exists())
        self.login(self.seller).post(reverse("vertex-status-new"), self.base(**self.answers(self.seller, **good)), **HX)
        self.assertEqual(StatusUpdate.objects.count(), 1)

    def test_a_question_that_changed_while_the_form_was_open_is_not_answered_by_the_old_one(self):
        stale = self.answers(self.seller, **{"Calls and meetings today": "Met Acme", "Leads contacted": "12"})
        template = StatusFormTemplate.objects.get(department=self.sales)
        template.questions.filter(label="Leads contacted").update(label="Demos given")
        self.login(self.seller).post(reverse("vertex-status-new"), self.base(**stale), **HX)
        self.assertFalse(StatusUpdate.objects.exists())  # "Demos given" is required and was never answered


class StatusTabTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.sales = Department.objects.create(department="Sales")
        self.pm = make_employee("Pm", "pm@example.com", "9320000001")
        self.seller = make_employee("Seller", "seller@example.com", "9320000002")
        self.mate = make_employee("Mate", "mate@example.com", "9320000003")
        self.biz = make_employee("Biz", "biz@example.com", "9320000004")
        self.project = make_project("TAB")
        join(self.project, self.pm, ProjectRole.PROJECT_MANAGER)
        join(self.project, self.seller)
        join(self.project, self.mate)
        join(self.project, self.biz, ProjectRole.BUSINESS_PERSON)
        for person in (self.pm, self.seller, self.mate, self.biz):
            grant(person, "view_project", "view_statusupdate")
        grant(self.pm, "change_project")
        update = StatusUpdate.objects.create(
            project=self.project, employee=self.seller, update_date=timezone.localdate(),
            work_completed="Met Acme", client_shareable_summary="Deal moving",
        )
        for position, (key, label, kind, internal, value) in enumerate([
            ("work_completed", "Calls and meetings today", sf.LONG_TEXT, False, "Met Acme"),
            ("", "Leads contacted", sf.NUMBER, False, "12"),
            ("", "Needs manager help", sf.YES_NO, True, "yes"),
            ("client_shareable_summary", "Client-shareable summary", sf.LONG_TEXT, False, "Deal moving"),
        ]):
            StatusUpdateAnswer.objects.create(
                update=update, key=key, label=label, question_type=kind, internal=internal, position=position, value=value,
            )

    def tab(self, person):
        return self.login(person).get(self.project.get_absolute_url(), {"tab": "status"})

    def test_teammates_see_the_questions_as_they_were_asked_but_not_internal_answers(self):
        page = self.tab(self.mate)
        for text in ("Calls and meetings today", "Met Acme", "Leads contacted", "12"):
            self.assertContains(page, text)
        self.assertNotContains(page, "Needs manager help")

    def test_the_project_manager_sees_internal_answers(self):
        page = self.tab(self.pm)
        self.assertContains(page, "Needs manager help")

    def test_business_people_still_see_only_the_client_summary(self):
        page = self.tab(self.biz)
        self.assertContains(page, "Deal moving")
        for hidden in ("Leads contacted", "Calls and meetings today", "Needs manager help"):
            self.assertNotContains(page, hidden)


class FormsPageTests(VertexTestBase):
    def setUp(self):
        super().setUp()
        self.sales = Department.objects.create(department="Sales")
        self.hr = make_employee("Hr", "hr@example.com", "9330000001")
        grant(self.hr, "view_statusformtemplate", "add_statusformtemplate", "change_statusformtemplate", "delete_statusformtemplate")

    def rows(self, department, *questions):
        """questions: (key, label, type, required, internal, help, options)"""
        data = {"action": "save", "department": department.pk if department else "default"}
        for i, (key, label, kind, required, internal, help_text, options) in enumerate(questions):
            data.update({f"key_{i}": key, f"label_{i}": label, f"type_{i}": kind, f"help_{i}": help_text, f"options_{i}": options})
            if required:
                data[f"required_{i}"] = "on"
            if internal:
                data[f"internal_{i}"] = "on"
        return data

    def post(self, data, who=None):
        return self.login(who or self.hr).post(reverse(URL), data)

    SALES_ROWS = (
        ("work_completed", "Calls today", "long_text", False, False, "", ""),
        ("", "Leads contacted", "number", True, False, "How many people", ""),
        ("", "Stage", "choice", False, True, "", "Prospect\nProposal\n\nproposal\nClosed"),
    )

    def test_the_page_needs_the_view_permission_and_sits_inside_settings(self):
        stranger = make_employee("Stranger", "s@example.com", "9330000002")
        self.assertEqual(self.login(stranger).get(reverse(URL)).status_code, 302)
        page = self.login(self.hr).get(reverse(URL))
        self.assertContains(page, 'id="settingsContainer"')
        self.assertContains(page, "Status Update Forms")
        self.assertContains(page, "Sales")
        # inside Settings a plain POST would go through ajax and lose the chosen department
        self.assertEqual(page.content.decode().count('data-settings-native="true"'), 1)  # nothing saved: no reset form

    def test_a_department_without_a_form_starts_from_the_default_form(self):
        save_form(None, [sf.BUILT_IN[0], Q("", "Mood today", sf.SHORT_TEXT, False, "", (), False)])
        page = self.login(self.hr).get(reverse(URL), {"department": self.sales.pk})
        self.assertContains(page, "Mood today")
        self.assertContains(page, "fills in the default form")
        page = self.login(self.hr).get(reverse(URL), {"department": "default"})
        self.assertContains(page, "Mood today")

    def test_the_default_form_starts_as_the_built_in_form(self):
        page = self.login(self.hr).get(reverse(URL))
        for q in sf.BUILT_IN:
            self.assertContains(page, f'value="{q.label}"')

    def test_every_built_in_question_but_work_completed_can_be_put_back(self):
        """A built-in question removed in the editor is offered back: its button is there, hidden while it is on the form."""
        save_form(self.sales, [sf.BUILT_IN[0], sf.BUILT_IN[2]])  # work completed and blockers
        page = self.login(self.hr).get(reverse(URL), {"department": self.sales.pk}).content.decode()
        self.assertNotIn('data-add-builtin="work_completed"', page)
        self.assertIn('data-add-builtin="blockers" style="display:none"', page)
        self.assertIn('data-add-builtin="dependencies" >', page)
        for key in ("next_planned_work", "blockers", "dependencies", "client_shareable_summary", "internal_note"):
            self.assertIn(f'id="sfBuiltin-{key}"', page)

    def test_a_question_card_shows_only_what_can_be_changed(self):
        """A built-in question has no answer type or visibility control; Work completed no Required switch."""
        page = self.login(self.hr).get(reverse(URL)).content.decode()
        # only the blank new-question card (its fields named __i__) has an answer type and an Internal switch
        self.assertEqual(re.findall(r'name="(type_[^"]*)"', page), ["type___i__"])
        self.assertEqual(re.findall(r'name="(internal_[^"]*)"', page), ["internal___i__"])
        self.assertNotIn('name="required_0"', page)  # Work completed: always required
        self.assertIn('name="required_1"', page)
        self.assertIn("Always on the form and always required.", page)

    def test_hr_saves_a_department_form(self):
        response = self.post(self.rows(self.sales, *self.SALES_ROWS))
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"department={self.sales.pk}", response["Location"])
        template = StatusFormTemplate.objects.get(department=self.sales)
        self.assertEqual(template.updated_by, self.hr)
        self.assertEqual(
            list(template.questions.values_list("key", "label", "question_type", "required", "internal", "options")),
            [
                ("work_completed", "Calls today", "long_text", True, False, ""),  # always required
                ("", "Leads contacted", "number", True, False, ""),
                ("", "Stage", "choice", False, True, "Prospect\nProposal\nClosed"),  # blanks and repeats dropped
            ],
        )
        self.assertFalse(StatusFormTemplate.objects.filter(department=None).exists())  # the default is untouched

    def test_built_in_questions_keep_their_type_and_visibility(self):
        self.post(self.rows(
            self.sales,
            ("work_completed", "", "number", False, True, "", ""),  # an empty name goes back to the built-in one
            ("internal_note", "Private", "short_text", False, False, "", ""),
            ("blockers", "Stuck on", "date", False, True, "", ""),
            ("blockers", "Twice", "long_text", False, False, "", ""),  # a built-in question is kept once
        ))
        rows = list(StatusFormTemplate.objects.get(department=self.sales).questions.values_list("key", "label", "question_type", "internal"))
        self.assertEqual(rows, [
            ("work_completed", "Work completed", "long_text", False),
            ("internal_note", "Private", "long_text", True),
            ("blockers", "Stuck on", "long_text", False),
        ])

    def test_a_forged_key_is_a_question_of_its_own(self):
        self.post(self.rows(self.sales, self.SALES_ROWS[0], ("password", "Anything", "short_text", False, False, "", "")))
        self.assertEqual(StatusFormTemplate.objects.get(department=self.sales).questions.get(label="Anything").key, "")

    def test_the_editor_refuses_a_broken_form(self):
        headline = self.SALES_ROWS[0]
        for rows in (
            (("", "Only a custom question", "short_text", False, False, "", ""),),  # Work completed left out
            (headline, ("", "Calls today", "short_text", False, False, "", "")),  # asked twice
            (headline, ("", "Stage", "choice", False, False, "", "Only one")),  # a choice needs two options
            (headline, ("", "x" * 201, "short_text", False, False, "", "")),
            (headline, ("", "Hint", "short_text", False, False, "h" * 301, "")),
            (headline, ("", "Stage", "choice", False, False, "", "a\n" + "b" * 101)),
            (headline, *[("", f"Q{n}", "short_text", False, False, "", "") for n in range(sf.MAX_QUESTIONS)]),
        ):
            response = self.post(self.rows(self.sales, *rows))
            self.assertEqual(response.status_code, 200)  # the page again, with the errors
        self.assertFalse(StatusFormTemplate.objects.exists())

    def test_an_unknown_type_becomes_a_paragraph_and_empty_new_rows_are_ignored(self):
        self.post(self.rows(self.sales, self.SALES_ROWS[0], ("", "Odd", "spreadsheet", False, False, "", ""),
                            ("", "", "short_text", True, False, "", "")))
        questions = StatusFormTemplate.objects.get(department=self.sales).questions
        self.assertEqual(list(questions.values_list("label", "question_type")), [("Calls today", "long_text"), ("Odd", "long_text")])

    def test_resetting_a_department_sends_it_back_to_the_default(self):
        save_form(self.sales, SALES_FORM)
        save_form(None, [sf.BUILT_IN[0]])
        self.post({"action": "reset", "department": self.sales.pk})
        self.assertFalse(StatusFormTemplate.objects.filter(department=self.sales).exists())
        self.assertEqual(sf.resolve(self.sales)["source"], "default")
        self.post({"action": "reset", "department": "default"})
        self.assertEqual(sf.resolve(self.sales)["source"], "built_in")

    def test_an_unknown_department_is_never_taken_for_the_default(self):
        for value in ("987654", "abc"):
            self.assertEqual(self.login(self.hr).get(reverse(URL), {"department": value}).status_code, 404)
            response = self.post({**self.rows(None, self.SALES_ROWS[0]), "department": value})
            self.assertEqual(response.status_code, 404)
        self.assertFalse(StatusFormTemplate.objects.exists())

    def test_a_nul_character_never_crashes_the_page(self):
        nul = chr(0)
        response = self.post(self.rows(self.sales, ("work_completed", "Calls" + nul, "long_text", False, False, "h" + nul, "")))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(StatusFormTemplate.objects.get().questions.get().label, "Calls")
        self.assertLess(self.login(self.hr).get(reverse(URL), {"department": "1" + nul}).status_code, 500)


class OnePermissionPerActionTests(VertexTestBase):
    """Each action of the forms page is its own permission: given alone it works, taken away it is refused."""

    def setUp(self):
        super().setUp()
        self.sales = Department.objects.create(department="Sales")
        self.person = make_employee("Admin", "a@example.com", "9340000001")

    def save(self):
        data = {"action": "save", "department": self.sales.pk, "key_0": "work_completed", "label_0": "Did today"}
        return self.login(self.person).post(reverse(URL), data)

    def test_view_alone_shows_the_page_read_only(self):
        grant(self.person, "view_statusformtemplate")
        page = self.login(self.person).get(reverse(URL), {"department": self.sales.pk})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Save form")
        self.save()
        self.assertFalse(StatusFormTemplate.objects.exists())

    def test_add_gives_a_department_its_first_form_but_does_not_edit_a_saved_one(self):
        grant(self.person, "view_statusformtemplate", "add_statusformtemplate")
        self.assertContains(self.login(self.person).get(reverse(URL), {"department": self.sales.pk}), "Save form")
        self.save()
        self.assertEqual(StatusFormTemplate.objects.get().questions.get().label, "Did today")
        StatusFormQuestion.objects.update(label="Changed by someone else")
        self.assertNotContains(self.login(self.person).get(reverse(URL), {"department": self.sales.pk}), "Save form")
        self.save()
        self.assertEqual(StatusFormQuestion.objects.get().label, "Changed by someone else")

    def test_change_edits_a_saved_form_but_does_not_create_one(self):
        grant(self.person, "view_statusformtemplate", "change_statusformtemplate")
        self.save()
        self.assertFalse(StatusFormTemplate.objects.exists())
        save_form(self.sales, [sf.BUILT_IN[0]])
        self.save()
        self.assertEqual(StatusFormQuestion.objects.get().label, "Did today")

    def test_delete_alone_resets_and_nothing_else(self):
        save_form(self.sales, [sf.BUILT_IN[0]])
        grant(self.person, "view_statusformtemplate")
        self.login(self.person).post(reverse(URL), {"action": "reset", "department": self.sales.pk})
        self.assertTrue(StatusFormTemplate.objects.exists())
        grant(self.person, "delete_statusformtemplate")
        page = self.login(self.person).get(reverse(URL), {"department": self.sales.pk})
        self.assertContains(page, "Use the default form instead")
        self.assertNotContains(page, "Save form")
        self.login(self.person).post(reverse(URL), {"action": "reset", "department": self.sales.pk})
        self.assertFalse(StatusFormTemplate.objects.exists())

    def test_the_settings_menu_lists_the_page_only_with_the_view_permission(self):
        from django.test import RequestFactory

        from horilla.menu.settings_menu import settings_registry

        def entries():
            request = RequestFactory().get("/")
            request.user = type(self.person.employee_user_id).objects.get(pk=self.person.employee_user_id.pk)
            return {str(e["title"]): [str(i["label"]) for i in e["items"]] for e in settings_registry.get_entries(request)}

        self.assertNotIn("Status Update Forms", entries().get("Vertex", []))
        grant(self.person, "view_statusformtemplate")
        self.assertIn("Status Update Forms", entries().get("Vertex", []))


# the departments Ariel HR has, so the whole flow is tried for each of them
DEPARTMENTS = [
    "Accounts", "Administration", "Business Development", "Delivery", "Design", "Designing", "Development",
    "Engineering", "Human Resource", "Management", "Quality Assurance",
]
# what a person types for a question of each answer type, and how the Status tab shows it
TYPED = {sf.SHORT_TEXT: "On track", sf.LONG_TEXT: "Two pages", sf.NUMBER: "7.50", sf.YES_NO: "yes", sf.CHOICE: "Beta", sf.DATE: "2027-01-15"}
KEPT = {**TYPED, sf.NUMBER: "7.5"}
SHOWN = {**KEPT, sf.YES_NO: "Yes", sf.DATE: "15 Jan 2027"}
# HR's default form: the built-in questions and one more
DEFAULT_FORM = list(sf.BUILT_IN[:4]) + [Q("", "Mood today", sf.SHORT_TEXT, False, "", (), False)] + list(sf.BUILT_IN[4:])


def department_form(i, name):
    """
    A form of the i-th department's own, different for each: a question of its own of every answer type in turn (some
    internal), Work completed renamed in some, Blockers required in some, Dependencies and the internal note left out
    of some.
    """
    kind = sf.TYPES[i % len(sf.TYPES)]
    questions = [
        Q(sf.HEADLINE, f"Work done in {name}" if i % 2 else "Work completed", sf.LONG_TEXT, True, "", (), False),
        Q("", f"{name} check", kind, True, f"Asked only in {name}", ("Alpha", "Beta", "Gamma") if kind == sf.CHOICE else (), i % 3 == 2),
        Q("next_planned_work", "Next planned work", sf.LONG_TEXT, False, "", (), False),
        Q("blockers", "Blockers", sf.LONG_TEXT, i % 4 == 0, "", (), False),
    ]
    if i % 3:
        questions.append(Q("dependencies", "Dependencies", sf.LONG_TEXT, False, "", (), False))
    questions.append(Q(sf.CLIENT_SUMMARY, "Client-shareable summary", sf.LONG_TEXT, False, "", (), False))
    if i % 2 == 0:
        questions.append(Q(sf.INTERNAL_NOTE, "Internal note", sf.LONG_TEXT, False, "", (), True))
    return questions


def editor_post(department, questions):
    """What the editor page sends for these questions: a built-in question has no answer type or visibility control,
    and Work completed no Required switch."""
    data = {"action": "save", "department": department.pk if department else "default"}
    for i, q in enumerate(questions):
        data.update({f"key_{i}": q.key, f"label_{i}": str(q.label), f"help_{i}": str(q.help_text)})
        if not q.key:
            data.update({f"type_{i}": q.type, f"options_{i}": "\n".join(q.options)})
            if q.internal:
                data[f"internal_{i}"] = "on"
        if q.required and q.key != sf.HEADLINE:
            data[f"required_{i}"] = "on"
    return data


def asks(questions):
    """A form's questions as the modal should ask them."""
    return [
        (q.key, str(q.label), q.type, bool(q.required or q.key == sf.HEADLINE), q.internal, tuple(q.options))
        for q in questions
    ]


def picker_groups(page):
    """The departments in each group of the editor's "Form for" picker."""
    html = page.content.decode()
    return {
        label: re.findall(r'<option value="\d+"[^>]*>([^<]+)</option>', body)
        for label, body in re.findall(r'<optgroup label="([^"]+)">(.*?)</optgroup>', html, re.S)
    }


class EveryDepartmentTests(VertexTestBase):
    """
    The whole flow, department by department: HR gives each department a form of its own through the editor page; the
    people of each department get exactly their department's questions in the status update modal (everyone else the
    default form) and submit an update with them; the project's Status tab shows each update's own questions; and
    resetting a department sends its people back to the default form while their submitted updates keep what they
    were asked.
    """

    def setUp(self):
        super().setUp()
        self.project = make_project("EVERY")
        self.hr = make_employee("Hr", "hr-every@example.com", "9351000000")
        grant(self.hr, "view_statusformtemplate", "add_statusformtemplate", "change_statusformtemplate", "delete_statusformtemplate")
        self.pm = make_employee("Pm", "pm-every@example.com", "9351000001")
        join(self.project, self.pm, ProjectRole.PROJECT_MANAGER)
        grant(self.pm, "view_project", "view_statusupdate", "change_project")
        self.departments = [Department.objects.create(department=name) for name in DEPARTMENTS]
        self.people = []  # (department or None, person), one person per department and one without a department
        for i, department in enumerate(self.departments + [None]):
            person = make_employee(f"Person{i}", f"p{i}-every@example.com", f"9350{i:06d}")
            if department is not None:
                put_in(person, department)
            join(self.project, person)
            grant(person, "view_project", "view_statusupdate", "add_statusupdate")
            self.people.append((department, person))
        self.clients = {}

    def client_of(self, person):
        if person.pk not in self.clients:
            self.clients[person.pk] = self.login(person)
        return self.clients[person.pk]

    def modal(self, person):
        page = self.client_of(person).get(reverse("vertex-status-new"), **HX)
        self.assertEqual(page.status_code, 200)
        return page, page.context["form"]

    def asked(self, person):
        """What the status update modal asks the person, read from the form and checked against the page."""
        page, form = self.modal(person)
        self.assertEqual(list(form.fields)[:5], StatusUpdateForm.FIXED)
        self.assertEqual(list(form.fields)[5:], form.question_names)  # nothing but the questions under the fixed fields
        rows = []
        for question, name in zip(form.questions, form.question_names):
            field = form.fields[name]
            self.assertEqual(str(field.label), str(question.label))
            self.assertContains(page, f'name="{name}"')
            rows.append((question.key, str(question.label), question.type, field.required, question.internal, tuple(question.options)))
        return rows

    def editor(self, department):
        page = self.client_of(self.hr).get(reverse(URL), {"department": department.pk if department else "default"})
        self.assertEqual(page.status_code, 200)
        return page

    def name(self, department):
        return department.department if department else "(no department)"

    def form_of(self, department, saved, default):
        """The questions people of ``department`` should get, given which departments have a form saved."""
        if department is not None and department.pk in saved:
            return department_form(self.departments.index(department), department.department)
        return default

    def check_everyone(self, saved, default):
        """
        Everybody's form, read the way the modal reads it (no page load: the modal itself is loaded where the
        departments' forms differ): their department's own if it has one, else the default form.
        """
        for department, person in self.people:
            self.assertEqual(
                asks(sf.form_for(person)["questions"]), asks(self.form_of(department, saved, default)), self.name(department)
            )

    def submit(self, department, person):
        """The person submits an update answering every question of their form; returns it and what each answer is."""
        _page, form = self.modal(person)
        data = {
            "project": self.project.pk, "update_date": timezone.localdate().isoformat(), "billable_hours": "6",
            "non_billable_hours": "1", "status": "on_track",
        }
        typed = {}  # question text -> what was typed
        for question, field_name in zip(form.questions, form.question_names):
            value = TYPED[question.type] if not question.key else f"{self.name(department)}: {question.label}"
            data[field_name] = value
            typed[str(question.label)] = value
        before = StatusUpdate.objects.count()
        response = self.client_of(person).post(reverse("vertex-status-new"), data, **HX)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StatusUpdate.objects.count(), before + 1, f"{self.name(department)}: update refused")
        return StatusUpdate.objects.filter(employee=person).latest("pk"), typed

    def test_the_whole_flow_for_every_department(self):
        hr = self.client_of(self.hr)
        person_of = dict(self.people)
        saved = set()

        # 1. nothing saved yet: everybody gets the built-in form
        with self.subTest(step="built-in form"):
            self.check_everyone(saved, sf.BUILT_IN)
            self.assertEqual(self.asked(person_of[self.departments[0]]), asks(sf.BUILT_IN))

        # 2. HR saves a default form: everybody gets it
        self.assertEqual(hr.post(reverse(URL), editor_post(None, DEFAULT_FORM)).status_code, 302)
        with self.subTest(step="default form"):
            self.check_everyone(saved, DEFAULT_FORM)
            self.assertEqual(self.asked(person_of[None]), asks(DEFAULT_FORM))
            page = self.editor(self.departments[0])  # a department starts from the default form
            self.assertContains(page, "Uses the default form")
            for q in DEFAULT_FORM:
                self.assertContains(page, f'value="{q.label}"')
            self.assertEqual(sorted(picker_groups(page)["Departments using the default form"]), sorted(DEPARTMENTS))

        # 3. department by department, HR gives each its own form; the others are left as they were
        for i, department in enumerate(self.departments):
            name = department.department
            with self.subTest(step="custom form", department=name):
                response = hr.post(reverse(URL), editor_post(department, department_form(i, name)))
                self.assertEqual(response.status_code, 302)
                self.assertIn(f"department={department.pk}", response["Location"])
                saved.add(department.pk)
                page = self.editor(department)
                self.assertContains(page, "Custom form")
                self.assertContains(page, f"{name} check")
                self.assertIn(name, picker_groups(page)["Departments with a custom form"])
                self.check_everyone(saved, DEFAULT_FORM)  # only this department changed
                self.assertEqual(self.asked(person_of[department]), asks(department_form(i, name)))
        self.assertEqual(sorted(picker_groups(page)["Departments with a custom form"]), sorted(DEPARTMENTS))

        # 4. one person of each department (and one without) submits an update with their own form
        submitted = {}
        for department, person in self.people:
            with self.subTest(step="submit", department=self.name(department)):
                questions = self.form_of(department, saved, DEFAULT_FORM)
                update, typed = self.submit(department, person)
                kept = [(a.key, a.label, a.question_type, a.internal, a.value) for a in update.answers.order_by("position")]
                self.assertEqual(kept, [
                    (q.key, str(q.label), q.type, q.internal, KEPT[q.type] if not q.key else typed[str(q.label)])
                    for q in questions
                ])
                for key in sf.BUILT_IN_KEYS:  # the built-in answers are in the update's own columns too
                    asked = [q for q in questions if q.key == key]
                    self.assertEqual(getattr(update, key), typed[str(asked[0].label)] if asked else "", key)
                submitted[department] = (update, kept)

        # 5. the Status tab shows each update with the questions it was asked
        page = self.client_of(self.pm).get(self.project.get_absolute_url(), {"tab": "status"})
        rows = {u.pk: [(r["label"], str(r["value"])) for r in u.rows] for u in page.context["status_updates"]}
        teammate = self.client_of(person_of[None]).get(self.project.get_absolute_url(), {"tab": "status"})
        teammate_rows = {u.pk: [r["label"] for r in u.rows] for u in teammate.context["status_updates"]}
        for department, (update, kept) in submitted.items():
            with self.subTest(step="status tab", department=self.name(department)):
                expected = [
                    (label, SHOWN[kind] if not key else value)
                    for key, label, kind, internal, value in kept if key != sf.CLIENT_SUMMARY
                ]
                self.assertEqual(rows[update.pk], expected)  # the project manager sees internal answers too
                for label, _value in expected:
                    self.assertContains(page, label)
                self.assertEqual(  # a teammate does not
                    teammate_rows[update.pk],
                    [label for key, label, kind, internal, value in kept if key != sf.CLIENT_SUMMARY and not internal],
                )

        # 6. department by department, HR resets the form: its people get the default form again
        for department in self.departments:
            with self.subTest(step="reset", department=department.department):
                self.assertEqual(hr.post(reverse(URL), {"action": "reset", "department": department.pk}).status_code, 302)
                saved.discard(department.pk)
                self.assertFalse(StatusFormTemplate.objects.filter(department=department).exists())
                self.check_everyone(saved, DEFAULT_FORM)  # this department is back on the default, the others as they were
                update, kept = submitted[department]  # what was submitted keeps what it was asked
                self.assertEqual(
                    [(a.key, a.label, a.question_type, a.internal, a.value) for a in update.answers.order_by("position")], kept
                )
        with self.subTest(step="after the resets"):
            page = self.editor(self.departments[-1])
            self.assertContains(page, "Uses the default form")
            self.assertEqual(sorted(picker_groups(page)["Departments using the default form"]), sorted(DEPARTMENTS))
            self.assertNotIn("Departments with a custom form", picker_groups(page))
            self.assertEqual(self.asked(person_of[self.departments[-1]]), asks(DEFAULT_FORM))

        # 7. HR resets the default form too: everybody is back on the built-in form
        self.assertEqual(hr.post(reverse(URL), {"action": "reset", "department": "default"}).status_code, 302)
        with self.subTest(step="back to built-in"):
            self.check_everyone(saved, sf.BUILT_IN)
            self.assertEqual(self.asked(person_of[None]), asks(sf.BUILT_IN))
