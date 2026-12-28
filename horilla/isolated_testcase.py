"""
horilla/isolated_testcase.py

Test base classes for tests that save HorillaModel rows or make requests
through the middleware stack.

CompanyMiddleware stores the current request in a context variable that is
never cleared, so in a full-suite run the *previous* test's request (and its
user, which no longer exists) is still there when the next test saves a
model; HorillaModel.save() then stamps created_by/modified_by with that stale
user and the database rejects the dangling foreign key - tests that pass
alone fail in the full run. This clears it before each test, and again
afterwards so this test's own requests don't poison the next one either.

The "selected company" is another such variable: the company id the last
request selected stays set, so the company-scoped managers of the next test
filter on a company that no longer exists (and add DISTINCT, which PostgreSQL
refuses together with FOR UPDATE). SQLite hid this by reusing the same ids
after every rollback; PostgreSQL does not, so it is reset here too.

Both are also cleared before setUpTestData, which runs once for the class
before the first test's own setup and saves rows the same way.

IsolatedTransactionTestCase does the same for TransactionTestCase. Django
runs those after every TestCase, so with --parallel the worker that picks one
up has just run whichever TestCase class came last, often another app's; and
since each statement commits straight away, the stale user fails setUp itself
rather than the end of the test.
"""

from django.test import TestCase, TransactionTestCase

from horilla.horilla_middlewares import _thread_locals, set_selected_company


def _forget_request():
    _thread_locals.request = None
    set_selected_company(None)


class _ForgetsRequest:
    @classmethod
    def setUpClass(cls):
        _forget_request()
        super().setUpClass()

    @classmethod
    def _pre_setup(cls):
        # a classmethod: TransactionTestCase calls it from setUpClass for the first test
        super()._pre_setup()
        _forget_request()

    def _post_teardown(self):
        _forget_request()
        super()._post_teardown()


class IsolatedTestCase(_ForgetsRequest, TestCase):
    pass


class IsolatedTransactionTestCase(_ForgetsRequest, TransactionTestCase):
    pass
