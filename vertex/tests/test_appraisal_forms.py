"""
vertex/tests/test_appraisal_forms.py

Role-based appraisal forms (ported from ArielVertex): the built-in and saved forms, the scoring, the blend of the
employee's and the manager's scores, the stage forms that are built from them, and HR's "Appraisal Forms" page.
"""

from decimal import Decimal

from django.urls import reverse

from base.models import Department, JobPosition
from employee.models import EmployeeWorkInformation
from vertex import appraisal_forms as af
from vertex.models import (
    Appraisal,
    AppraisalAreaScore,
    AppraisalFormArea,
    AppraisalFormTemplate,
    AppraisalFormVariant,
    AppraisalStage,
    VertexSetting,
)
from vertex.tests.test_appraisals import AppraisalBase
from vertex.tests.test_projects import HX, grant, make_employee

SELF, MANAGER = AppraisalFormVariant.SELF, AppraisalFormVariant.MANAGER


class ScoringTests(AppraisalBase):
    def test_a_plain_average_is_the_mean_as_a_percentage(self):
        rows = [(5, 0, False), (3, 0, False)]
        self.assertEqual(af.score(rows, False), 80)

    def test_a_weighted_form_counts_each_area_by_its_weight(self):
        rows = [(5, 75, False), (1, 25, False)]
        self.assertEqual(af.score(rows, True), 80)  # 100% * .75 + 20% * .25
        self.assertEqual(af.score(rows, False), 60)

    def test_not_applicable_areas_drop_out_and_their_weight_is_shared(self):
        rows = [(4, 50, False), (None, 50, True)]
        self.assertEqual(af.score(rows, True), 80)

    def test_nothing_rated_gives_no_score(self):
        self.assertIsNone(af.score([], False))
        self.assertIsNone(af.score([(None, 10, True)], True))

    def test_a_weighted_form_with_no_weights_falls_back_to_the_plain_average(self):
        self.assertEqual(af.score([(4, 0, False), (2, 0, False)], True), 60)

    def test_the_blend_uses_the_hr_split_and_survives_a_missing_side(self):
        self.assertEqual(af.blend(100, 60, 30), 72)
        self.assertEqual(af.blend(100, 60, 0), 60)
        self.assertEqual(af.blend(100, 60, 100), 100)
        self.assertEqual(af.blend(None, 60, 30), 60)
        self.assertEqual(af.blend(80, None, 30), 80)
        self.assertIsNone(af.blend(None, None, 30))

    def test_the_split_defaults_to_30_and_is_kept_between_0_and_100(self):
        self.assertEqual(af.self_weight(), 30)
        self.assertEqual(af.set_self_weight(150), 100)
        self.assertEqual(af.self_weight(), 100)
        VertexSetting.objects.filter(key=af.SELF_WEIGHT_KEY).update(value="junk")
        self.assertEqual(af.self_weight(), 30)

    def test_scores_convert_to_the_five_point_scale(self):
        self.assertEqual(af.to_five_point(70), Decimal("3.5"))
        self.assertEqual(af.from_five_point(Decimal("4.5")), 90)


class CatalogTests(AppraisalBase):
    def test_every_known_role_has_a_manager_form_whose_weights_add_up_when_it_is_weighted(self):
        for role in af.catalog_roles():
            weighted, areas = af.default_form(role, MANAGER)
            if weighted:
                self.assertEqual(sum(a.weight for a in areas if a.type == af.RATING), 100, role)

    def test_a_role_the_catalogue_does_not_know_gets_the_generic_forms(self):
        weighted, areas = af.default_form("Chief Dreamer", MANAGER)
        self.assertEqual((weighted, len(areas)), (False, 8))
        self.assertEqual(len(af.default_form("Chief Dreamer", SELF)[1]), 4 + 7)

    def test_the_role_is_matched_without_regard_to_case(self):
        self.assertEqual(af.default_form("qa engineer", MANAGER)[1][0].name, "Test Coverage & Case Design")

    def test_a_saved_form_replaces_the_built_in_one(self):
        template = AppraisalFormTemplate.objects.create(role="QA Engineer", variant=MANAGER, weighted=True)
        AppraisalFormArea.objects.create(template=template, name="Only this", weight=100, position=0)
        form = af.resolve_form("qa engineer", MANAGER)
        self.assertEqual([a.name for a in form["areas"]], ["Only this"])
        self.assertTrue(form["saved"])
        self.assertFalse(af.resolve_form("QA Engineer", SELF)["saved"])

    def test_an_inactive_saved_form_is_ignored(self):
        AppraisalFormTemplate.objects.create(role="QA Engineer", variant=MANAGER, is_active=False)
        self.assertFalse(af.resolve_form("QA Engineer", MANAGER)["saved"])


class StageFormTests(AppraisalBase):
    def setUp(self):
        super().setUp()
        self.cycle = self.open_cycle()
        self.appraisal = self.appraisal_of(self.dev)

    def give_role(self, employee, name):
        position, _ = JobPosition.objects.get_or_create(
            job_position=name, department_id=Department.objects.get_or_create(department="Eng")[0]
        )
        info = EmployeeWorkInformation.objects.get(employee_id=employee)
        info.job_position_id = position
        info.save()

    def test_the_form_is_built_from_the_role_of_the_employee(self):
        self.give_role(self.dev, "QA Engineer")
        page = self.login(self.dev).get(self.appraisal.get_self_url(), **HX)
        self.assertContains(page, "Test Coverage")
        self.assertContains(page, "Key achievements this cycle")
        self.assertNotContains(page, "Technical Knowledge")

    def test_a_form_for_someone_with_no_designation_is_the_generic_one(self):
        page = self.login(self.dev).get(self.appraisal.get_self_url(), **HX)
        self.assertContains(page, "Quality of My Work")

    def test_rated_answers_are_stored_with_the_appraisal_and_become_its_rating(self):
        data = {"rating_0": "5", "rating_1": "4", "rating_2": "3", "rating_3": "4", "text_4": "Shipped it", "overall_comments": "Good"}
        self.login(self.dev).post(self.appraisal.get_self_url(), data, **HX)
        appraisal = Appraisal.objects.get(pk=self.appraisal.pk)
        self.assertEqual(appraisal.stage, AppraisalStage.SELF_SUBMITTED)
        self.assertEqual(appraisal.self_rating, Decimal("4.0"))  # mean 4 -> 80
        rows = list(appraisal.area_scores.filter(variant=SELF))
        self.assertEqual(len(rows), 4 + 7)
        self.assertEqual(rows[4].text, "Shipped it")
        self.assertEqual([r.rating for r in rows[:4]], [5, 4, 3, 4])

    def test_a_missing_rating_blocks_the_submission(self):
        data = {"rating_0": "5", "rating_1": "4", "rating_3": "4", "overall_comments": "Good"}
        self.login(self.dev).post(self.appraisal.get_self_url(), data, **HX)
        self.assertEqual(Appraisal.objects.get(pk=self.appraisal.pk).stage, AppraisalStage.SELF_PENDING)
        self.assertFalse(AppraisalAreaScore.objects.exists())

    def test_not_applicable_is_only_for_areas_that_allow_it(self):
        self.give_role(self.dev, "Software Engineer")
        self.login(self.dev).post(self.appraisal.get_self_url(), {"rating_0": "4", "overall_comments": "x", "na_0": "on"}, **HX)
        self.assertEqual(Appraisal.objects.get(pk=self.appraisal.pk).stage, AppraisalStage.SELF_PENDING)

    def test_not_applicable_leaves_the_area_out_of_the_score(self):
        self.give_role(self.manager, "Chief Dreamer")
        self.login(self.dev).post(self.appraisal.get_self_url(), {**{f"rating_{i}": "4" for i in range(4)}, "overall_comments": "x"}, **HX)
        manager_form = {
            **{f"rating_{i}": "5" for i in range(8)}, "overall_comments": "x",
        }
        self.login(self.manager).post(self.appraisal.get_manager_url(), manager_form, **HX)
        self.assertEqual(Appraisal.objects.get(pk=self.appraisal.pk).manager_rating, Decimal("5.0"))
        # a role form that allows N/A: mark one area not applicable and score only the rest
        template = AppraisalFormTemplate.objects.create(role="Chief Dreamer", variant=MANAGER, weighted=False)
        AppraisalFormArea.objects.create(template=template, name="A", position=0)
        AppraisalFormArea.objects.create(template=template, name="B", position=1, allow_na=True)
        self.give_role(self.dev, "Chief Dreamer")
        self.login(self.manager).post(
            self.appraisal.get_manager_url(), {"rating_0": "3", "na_1": "on", "overall_comments": "ok"}, **HX
        )
        self.assertEqual(Appraisal.objects.get(pk=self.appraisal.pk).manager_rating, Decimal("3.0"))
        self.assertTrue(AppraisalAreaScore.objects.filter(variant=MANAGER, not_applicable=True).exists())

    def test_editing_the_form_later_does_not_change_a_submitted_appraisal(self):
        self.login(self.dev).post(
            self.appraisal.get_self_url(), {**{f"rating_{i}": "4" for i in range(4)}, "overall_comments": "x"}, **HX
        )
        template = AppraisalFormTemplate.objects.create(role="", variant=SELF)
        AppraisalFormArea.objects.create(template=template, name="Brand new", position=0)
        names = list(self.appraisal.area_scores.values_list("name", flat=True))
        self.assertIn("Quality of My Work", names)
        self.assertNotIn("Brand new", names)

    def test_resubmitting_the_manager_evaluation_replaces_the_stored_answers(self):
        self.login(self.dev).post(
            self.appraisal.get_self_url(), {**{f"rating_{i}": "4" for i in range(4)}, "overall_comments": "x"}, **HX
        )
        client = self.login(self.manager)
        client.post(self.appraisal.get_manager_url(), {**{f"rating_{i}": "3" for i in range(8)}, "overall_comments": "a"}, **HX)
        client.post(self.appraisal.get_manager_url(), {**{f"rating_{i}": "5" for i in range(8)}, "overall_comments": "b"}, **HX)
        self.assertEqual(self.appraisal.area_scores.filter(variant=MANAGER).count(), 8)
        self.assertEqual(Appraisal.objects.get(pk=self.appraisal.pk).manager_rating, Decimal("5.0"))

    def test_the_release_form_starts_from_the_blend_of_both_scores(self):
        self.login(self.dev).post(
            self.appraisal.get_self_url(), {**{f"rating_{i}": "5" for i in range(4)}, "overall_comments": "x"}, **HX
        )
        self.login(self.manager).post(
            self.appraisal.get_manager_url(), {**{f"rating_{i}": "3" for i in range(8)}, "overall_comments": "y"}, **HX
        )
        # 100 * 30% + 60 * 70% = 72 -> 3.6 -> 3.5 in half steps
        self.assertEqual(af.suggested_final(Appraisal.objects.get(pk=self.appraisal.pk)), Decimal("3.5"))
        page = self.login(self.hr).get(self.appraisal.get_release_url(), **HX)
        self.assertContains(page, 'value="3.5"')
        af.set_self_weight(100)
        self.assertEqual(af.suggested_final(Appraisal.objects.get(pk=self.appraisal.pk)), Decimal("5.0"))

    def test_the_detail_page_lists_the_answers_and_hides_the_manager_side_until_release(self):
        self.login(self.dev).post(
            self.appraisal.get_self_url(),
            {**{f"rating_{i}": "4" for i in range(4)}, "text_4": "My big win", "overall_comments": "x"}, **HX,
        )
        self.login(self.manager).post(
            self.appraisal.get_manager_url(),
            {**{f"rating_{i}": "3" for i in range(8)}, "overall_comments": "y"}, **HX,
        )
        page = self.login(self.dev).get(self.appraisal.get_absolute_url())
        self.assertContains(page, "My big win")
        self.assertNotContains(page, "Team Collaboration")
        self.assertContains(self.login(self.manager).get(self.appraisal.get_absolute_url()), "Team Collaboration")


class FormsPageTests(AppraisalBase):
    URL = "vertex-appraisal-forms"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        grant(cls.hr, "view_appraisalformtemplate", "add_appraisalformtemplate", "change_appraisalformtemplate",
              "delete_appraisalformtemplate")
        grant(cls.boss, "view_appraisalformtemplate")

    def rows(self, *areas):
        data = {"action": "save", "role": "QA Engineer", "variant": "manager"}
        for i, (name, kind, weight, na) in enumerate(areas):
            data[f"name_{i}"], data[f"type_{i}"], data[f"weight_{i}"] = name, kind, str(weight)
            if na:
                data[f"na_{i}"] = "on"
        return data

    def save(self, areas, weighted=False, who=None):
        data = self.rows(*areas)
        if weighted:
            data["weighted"] = "on"
        return (who or self.login(self.hr)).post(reverse(self.URL), data)

    def test_the_page_needs_the_permission(self):
        self.assertEqual(self.login(self.dev).get(reverse(self.URL)).status_code, 302)  # sent away, no page
        self.assertContains(self.login(self.hr).get(reverse(self.URL)), "Weights total")

    def test_the_page_opens_inside_the_settings_page(self):
        """Clicked from Settings, only #settingsContainer is swapped in, so the page must carry it."""
        page = self.login(self.hr).get(reverse(self.URL))
        self.assertContains(page, 'id="settingsContainer"')
        self.assertContains(page, "Each role has a self form")
        self.assertContains(page, 'id="appraisal-forms"')  # listed in the Settings menu
        self.assertContains(page, 'class="sb-group-title"')  # the Vertex submenu shows its group headings
        # inside Settings a plain POST would be sent through ajax and lose the chosen role: these must post natively
        self.assertEqual(page.content.decode().count('data-settings-native="true"'), 2)

    def test_hr_saves_a_form_for_a_role(self):
        response = self.save([("Craft", "rating", 60, False), ("Care", "rating", 40, True), ("Notes", "text", 0, False)], weighted=True)
        self.assertEqual(response.status_code, 302)
        template = AppraisalFormTemplate.objects.get(role="QA Engineer", variant=MANAGER)
        self.assertTrue(template.weighted)
        self.assertEqual(list(template.areas.values_list("name", "area_type", "weight", "allow_na")),
                         [("Craft", "rating", 60, False), ("Care", "rating", 40, True), ("Notes", "text", 0, False)])

    def test_a_nul_character_in_a_role_or_area_name_never_crashes_the_page(self):
        nul = chr(0)
        client = self.login(self.hr)
        url = reverse(self.URL)
        for params in ({"role": "QA" + nul + "Engineer"}, {"variant": "x" + nul}):
            self.assertLess(client.get(url, params).status_code, 500)
        data = self.rows(("Cra" + nul + "ft", "rating", 100, False))
        data["role"] = "Ro" + nul + "le"
        self.assertLess(client.post(url, data).status_code, 500)
        self.assertTrue(AppraisalFormTemplate.objects.filter(role="Role").exists())  # saved without the NUL
        self.assertLess(client.post(url, {"action": "reset", "role": "A" + nul}).status_code, 500)
        self.assertLess(client.post(url, {"action": "split", "self_weight": "5" + nul}).status_code, 500)

    def test_a_role_with_special_characters_is_redirected_back_safely(self):
        response = self.save_as_role("R&D #1")
        self.assertEqual(response.status_code, 302)
        self.assertIn("role=R%26D+%231", response["Location"])

    def save_as_role(self, role):
        data = self.rows(("Craft", "rating", 100, False))
        data["role"] = role
        return self.login(self.hr).post(reverse(self.URL), data)

    def test_a_weighted_form_must_add_up_to_100(self):
        response = self.save([("A", "rating", 60, False), ("B", "rating", 30, False)], weighted=True)
        self.assertContains(response, "must add up to 100")
        self.assertFalse(AppraisalFormTemplate.objects.exists())

    def test_the_weights_are_not_checked_when_the_form_is_not_weighted(self):
        self.save([("A", "rating", 0, False), ("B", "rating", 0, False)])
        self.assertTrue(AppraisalFormTemplate.objects.exists())

    def test_a_form_needs_a_rated_area_and_unique_short_names(self):
        for areas, message in (
            ([("Only text", "text", 0, False)], "at least one rated area"),
            ([("Same", "rating", 0, False), ("same", "rating", 0, False)], "appears twice"),
            ([("x" * 201, "rating", 0, False)], "at most 200"),
            ([("Bad weight", "rating", 150, False)], "between 0 and 100"),
        ):
            self.assertContains(self.save(areas), message)
        self.assertFalse(AppraisalFormTemplate.objects.exists())

    def test_saving_again_replaces_the_areas_and_reset_goes_back_to_the_built_in_form(self):
        self.save([("One", "rating", 0, False)])
        self.save([("Two", "rating", 0, False)])
        self.assertEqual(list(AppraisalFormArea.objects.values_list("name", flat=True)), ["Two"])
        self.login(self.hr).post(reverse(self.URL), {"action": "reset", "role": "QA Engineer", "variant": "manager"})
        self.assertFalse(AppraisalFormTemplate.objects.exists())
        self.assertFalse(af.resolve_form("QA Engineer", MANAGER)["saved"])

    def test_a_viewer_without_the_change_permission_cannot_save(self):
        response = self.save([("One", "rating", 0, False)], who=self.login(self.boss))
        self.assertFalse(AppraisalFormTemplate.objects.exists())

    def test_hr_sets_the_split(self):
        self.login(self.hr).post(reverse(self.URL), {"action": "split", "self_weight": "40", "role": "QA Engineer", "variant": "self"})
        self.assertEqual(af.self_weight(), 40)
        self.login(self.hr).post(reverse(self.URL), {"action": "split", "self_weight": "140", "role": "QA Engineer", "variant": "self"})
        self.assertEqual(af.self_weight(), 40)
        self.login(self.boss).post(reverse(self.URL), {"action": "split", "self_weight": "10"})
        self.assertEqual(af.self_weight(), 40)

    def test_the_page_lists_the_roles_and_the_built_in_areas(self):
        page = self.login(self.hr).get(reverse(self.URL), {"role": "QA Engineer", "variant": "manager"})
        self.assertContains(page, "Test Coverage &amp; Case Design")
        self.assertContains(page, "Built-in form")
