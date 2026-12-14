"""
horilla_views/test_history_methods.py

get_diff behind the generic history view (HorillaHistoryView, e.g. a key
result's history): who saved each change. A change saved by a user with
no employee profile used to be a server error; it now names that user.
Run on a candidate's history, which any model with an audit log shares.
"""

from employee.models import Employee
from horilla_audit.methods import Bot, HistoryUser
from horilla_auth.models import HorillaUser
from horilla_views.history_methods import get_diff
from recruitment.models import Candidate
from recruitment.tests.test_ai_scoring import AIScoringTestCase


class GenericHistoryUpdatedByTests(AIScoringTestCase):
    def setUp(self):
        super().setUp()
        self.user = HorillaUser.objects.create_user(
            username="plainuser", password="Pass123!", first_name="Pat", last_name="Lee"
        )

    def tracking(self, candidate):
        # Newest first, with the creation last.
        return get_diff(candidate, "history_set")

    def change_city(self, candidate):
        candidate._history_user = self.user
        candidate.city = "Chandigarh"
        candidate.save()

    def test_change_by_a_user_without_an_employee_profile_names_them(self):
        candidate = self.make_candidate()
        self.change_city(candidate)
        change = self.tracking(candidate)[0]
        self.assertEqual(change["type"], "Changes")
        self.assertIn("city", [c["field_name"] for c in change["changes"]])
        self.assertIsInstance(change["updated_by"], HistoryUser)
        self.assertEqual(change["updated_by"].get_full_name(), "Pat Lee")
        self.assertEqual(str(change["updated_by"]), "Pat Lee")

    def test_record_created_by_a_user_without_an_employee_profile(self):
        candidate = Candidate(
            name="Sam Roe",
            email="sam@example.com",
            recruitment_id=self.recruitment,
            job_position_id=self.job_position,
        )
        candidate._history_user = self.user
        candidate.save()
        created = self.tracking(candidate)[-1]
        self.assertTrue(created["type"].endswith(" created"))
        self.assertIsInstance(created["updated_by"], HistoryUser)
        self.assertEqual(str(created["updated_by"]), "Pat Lee")

    def test_employee_and_no_user(self):
        employee = Employee.objects.create(
            employee_user_id=self.user,
            employee_first_name="Asha",
            employee_last_name="Verma",
            email="asha@example.com",
        )
        candidate = self.make_candidate()  # saved with no user
        self.change_city(candidate)
        tracking = self.tracking(candidate)
        self.assertEqual(tracking[0]["updated_by"], employee)
        self.assertIsInstance(tracking[-1]["updated_by"], Bot)
        self.assertEqual(str(tracking[-1]["updated_by"]), "Ariel Bot")
