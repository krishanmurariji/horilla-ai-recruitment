"""
vertex/tests/test_bills.py

Bills & Invoices: the bills the company has to pay. Entering one by hand or from an uploaded document
read by the configured AI (never contacted here: ai_client.chat is replaced), who sees and changes which
bill, marking one paid with its date, mode and reference, the checks shown on the form, and the due-date
alerts in the bell and by e-mail.
"""

import io
import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from notifications.models import Notification

from recruitment import ai_client
from vertex import access, bills, jobs
from vertex.models import Bill, BillReading, BillStatus
from vertex.tests.test_expenses import ExpenseBase
from vertex.tests.test_projects import HX

DENIED = "You Dont Have Permission"
PDF_TEXT = "TAX INVOICE  Sharma Office Supplies  GSTIN 27ABCDE1234F1Z5  Invoice No SOS/2026/118  " * 2
MAIL = override_settings(
    VERTEX_EMAIL_NOTIFICATIONS=True,
    VERTEX_EMAIL_BACKGROUND=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)


def pdf_bytes(text=PDF_TEXT):
    import fitz

    with fitz.open() as pdf:
        page = pdf.new_page()
        if text:
            page.insert_text((40, 60), text[:90])
            page.insert_text((40, 80), text[90:180])
        return pdf.tobytes()


def png_bytes():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(out, format="PNG")
    return out.getvalue()


AI_ANSWER = {
    "vendor_name": "Sharma Office Supplies",
    "vendor_gstin": "27ABCDE1234F1Z5",
    "bill_number": "SOS/2026/118",
    "bill_date": "2026-11-20",
    "due_date": "05/12/2026",
    "subtotal": "10,000.00",
    "tax_amount": "1800",
    "total_amount": "Rs. 11,800.00",
    "category": "office_supplies",
    "description": "Printer paper and toner",
}


# one permission per action (see the switches under Bill in vertex/models.py). The desk users here also
# hold pay and cancel, which the Front Desk role leaves out, so those are tried on bills they entered.
DESK = ("view_bill", "add_bill", "change_bill", "delete_bill", "change_billpayment", "change_billcancellation")
ACCOUNTANT = (*DESK, "view_allbills", "change_billalertsetting", "change_billalertsend")


class BillBase(ExpenseBase):
    """desk / desk2 enter bills (front desk), acct looks after all of them, hr and boss only read them."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from vertex.tests.test_projects import grant

        for desk in (cls.desk, cls.desk2):
            grant(desk, *DESK)
        grant(cls.acct, *ACCOUNTANT)
        grant(cls.hr, "view_bill", "view_allbills")
        grant(cls.boss, "view_bill", "view_allbills")

    def bill(self, who=None, **extra):
        values = {
            "vendor_name": "Paper House", "bill_number": "PH-1", "total_amount": Decimal("1180.00"),
            "status": BillStatus.UNPAID, "created_by": who or self.desk,
        }
        values.update(extra)
        return Bill.objects.create(**values)

    def assertDenied(self, response):
        """A page answers someone without the right by sending them back; a pop-up says so in place."""
        if response.status_code == 200:
            self.assertContains(response, DENIED)
        else:
            self.assertEqual(response.status_code, 302)

    def form_data(self, **extra):
        data = {
            "vendor_name": "Paper House", "vendor_gstin": "", "bill_number": "PH-9",
            "bill_date": timezone.localdate().isoformat(),
            "due_date": (timezone.localdate() + timedelta(days=15)).isoformat(),
            "category": "office_supplies", "subtotal": "1000", "tax_amount": "180", "total_amount": "1180",
            "description": "Paper",
        }
        data.update(extra)
        return data


class EnteringBillsTests(BillBase):
    def test_a_bill_typed_in_by_hand_is_saved_as_unpaid_for_whoever_entered_it(self):
        response = self.login(self.desk).post(reverse("vertex-bill-new"), self.form_data())
        bill = Bill.objects.get()
        self.assertRedirects(response, bill.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(bill.status, BillStatus.UNPAID)
        self.assertEqual(bill.created_by, self.desk)
        self.assertEqual(bill.total_amount, Decimal("1180"))
        self.assertFalse(bill.document)

    def test_the_form_checks_the_gstin_the_dates_and_the_required_fields(self):
        client = self.login(self.desk)
        page = client.post(reverse("vertex-bill-new"), self.form_data(vendor_gstin="12345"))
        self.assertContains(page, "A GSTIN has 15 characters")
        page = client.post(reverse("vertex-bill-new"), self.form_data(
            bill_date=timezone.localdate().isoformat(),
            due_date=(timezone.localdate() - timedelta(days=1)).isoformat(),
        ))
        self.assertContains(page, "The due date cannot be before the bill date.")
        page = client.post(reverse("vertex-bill-new"), self.form_data(vendor_name="", total_amount=""))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(Bill.objects.exists())
        page = client.post(reverse("vertex-bill-new"), self.form_data(vendor_gstin="27abcde1234f1z5"))
        self.assertEqual(Bill.objects.get().vendor_gstin, "27ABCDE1234F1Z5")

    def test_a_bill_can_carry_its_document_from_the_form(self):
        self.login(self.desk).post(
            reverse("vertex-bill-new"),
            {**self.form_data(), "document_file": SimpleUploadedFile("bill.pdf", pdf_bytes())},
        )
        bill = Bill.objects.get()
        self.assertTrue(bill.document)
        self.assertEqual(bill.document_name, "bill.pdf")
        self.assertEqual(len(bill.document_sha256), 64)

    def test_an_upload_becomes_a_draft_and_its_reading_starts_after_saving(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.login(self.desk).post(
                reverse("vertex-bill-upload"), {"document": SimpleUploadedFile("scan.pdf", pdf_bytes())}
            )
        bill = Bill.objects.get()
        self.assertRedirects(response, bill.get_edit_url(), fetch_redirect_response=False)
        self.assertEqual(bill.status, BillStatus.DRAFT)
        self.assertEqual(bill.reading, BillReading.READING)
        self.assertEqual(len(callbacks), 1)  # the background reading, started once the draft is stored
        page = self.login(self.desk).get(bill.get_edit_url())
        self.assertContains(page, "Reading the document")
        self.assertContains(page, reverse("vertex-bill-reading", args=[bill.pk]))

    def test_only_real_pdf_png_or_jpg_files_are_taken(self):
        # programs and files that are not what their name says are already refused for every upload
        # (horilla/upload_handler.py); these get past that check and are still not a bill
        client = self.login(self.desk)
        for name, content in (("bill.jpg", b"GIF89a" + b"\0" * 40), ("bill.pdf", b"hello!"), ("bill.png", b"")):
            response = client.post(reverse("vertex-bill-upload"), {"document": SimpleUploadedFile(name, content)})
            self.assertRedirects(response, reverse("vertex-bill-new"), fetch_redirect_response=False)
        self.assertFalse(Bill.objects.exists())

    def test_a_draft_is_finished_on_its_form_and_can_be_discarded_with_its_file(self):
        bill = bills.upload_bill(SimpleUploadedFile("bill.pdf", pdf_bytes()), self.desk)
        client = self.login(self.desk)
        self.assertRedirects(client.get(bill.get_absolute_url()), bill.get_edit_url(), fetch_redirect_response=False)
        storage, name = bill.document.storage, bill.document.name
        self.assertTrue(storage.exists(name))
        client.post(reverse("vertex-bill-discard", args=[bill.pk]))
        self.assertFalse(Bill.objects.exists())
        self.assertFalse(storage.exists(name))

    def test_discard_draft_sends_its_own_form_not_the_bill_form(self):
        # the app's confirm dialog (static/index/index.js) re-submits the nearest <form> itself, so a
        # formaction on a button inside the bill form was dropped and the draft got saved instead
        bill = bills.upload_bill(SimpleUploadedFile("bill.pdf", pdf_bytes()), self.desk)
        Bill.objects.filter(pk=bill.pk).update(reading=BillReading.DONE)
        page = self.login(self.desk).get(bill.get_edit_url()).content.decode()
        discard_url = reverse("vertex-bill-discard", args=[bill.pk])
        self.assertNotIn("formaction=", page)
        self.assertIn(f'<form id="bill-discard-form" method="post" action="{discard_url}"', page)
        self.assertIn("getElementById('bill-discard-form').requestSubmit()", page)

    def test_saving_a_draft_makes_it_a_bill_to_pay(self):
        bill = bills.upload_bill(SimpleUploadedFile("bill.pdf", pdf_bytes()), self.desk)
        Bill.objects.filter(pk=bill.pk).update(reading=BillReading.DONE, filled_fields=["vendor_name"])
        self.login(self.desk).post(bill.get_edit_url(), self.form_data())
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.UNPAID)
        self.assertEqual(bill.filled_fields, [])
        self.assertTrue(bill.document)  # the upload is kept when no new file is given


@patch("recruitment.ai_client.chat")
class ReadingTests(BillBase):
    def upload(self, name="bill.pdf", content=None):
        return bills.upload_bill(SimpleUploadedFile(name, content if content is not None else pdf_bytes()), self.desk)

    def test_the_answer_fills_the_empty_fields_checked_one_by_one(self, chat):
        chat.return_value = json.dumps(AI_ANSWER)
        bill = bills.read_bill(self.upload().pk)
        self.assertEqual(bill.reading, BillReading.DONE)
        self.assertEqual(bill.vendor_name, "Sharma Office Supplies")
        self.assertEqual(bill.vendor_gstin, "27ABCDE1234F1Z5")
        self.assertEqual(bill.bill_number, "SOS/2026/118")
        self.assertEqual(bill.bill_date, date(2026, 11, 20))
        self.assertEqual(bill.due_date, date(2026, 12, 5))  # day first, as Indian bills write it
        self.assertEqual(bill.subtotal, Decimal("10000.00"))
        self.assertEqual(bill.tax_amount, Decimal("1800.00"))
        self.assertEqual(bill.total_amount, Decimal("11800.00"))
        self.assertEqual(bill.category, "office_supplies")
        self.assertIn("vendor_name", bill.filled_fields)
        self.assertEqual(bill.status, BillStatus.DRAFT)  # a person still checks and saves it
        prompt = chat.call_args.args[0]
        self.assertIn("SOS/2026/118", prompt)  # the PDF's own text is sent
        self.assertIsNone(chat.call_args.kwargs["images"])
        self.assertEqual(set(chat.call_args.kwargs["json_schema"]["required"]), set(bills.READ_FIELDS))

    def test_what_a_person_already_typed_is_never_overwritten(self, chat):
        chat.return_value = json.dumps(AI_ANSWER)
        bill = self.upload()
        Bill.objects.filter(pk=bill.pk).update(vendor_name="Sharma & Sons", total_amount=Decimal("100"))
        bill = bills.read_bill(bill.pk)
        self.assertEqual(bill.vendor_name, "Sharma & Sons")
        self.assertEqual(bill.total_amount, Decimal("100"))
        self.assertNotIn("vendor_name", bill.filled_fields)
        self.assertIn("bill_number", bill.filled_fields)

    def test_doubtful_values_are_left_out_rather_than_filled_in_wrong(self, chat):
        chat.return_value = json.dumps({
            **AI_ANSWER, "vendor_gstin": "not a gstin", "bill_date": "sometime", "due_date": "2026-01-01",
            "subtotal": "-5", "tax_amount": "", "total_amount": "free", "category": "snacks",
        })
        bill = bills.read_bill(self.upload().pk)
        self.assertEqual(bill.vendor_gstin, "")
        self.assertIsNone(bill.bill_date)
        self.assertEqual(bill.due_date, date(2026, 1, 1))
        self.assertIsNone(bill.subtotal)
        self.assertIsNone(bill.total_amount)
        self.assertEqual(bill.category, Bill._meta.get_field("category").default)

    def test_a_missing_total_is_worked_out_from_the_amount_and_the_tax(self, chat):
        chat.return_value = json.dumps({**AI_ANSWER, "total_amount": ""})
        self.assertEqual(bills.read_bill(self.upload().pk).total_amount, Decimal("11800.00"))

    def test_a_photo_or_a_scan_is_sent_as_a_picture(self, chat):
        chat.return_value = json.dumps(AI_ANSWER)
        bills.read_bill(self.upload("photo.png", png_bytes()).pk)
        self.assertEqual(len(chat.call_args.kwargs["images"]), 1)
        bills.read_bill(self.upload("scan.pdf", pdf_bytes(text="")).pk)
        images = chat.call_args.kwargs["images"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0][:8], b"\x89PNG\r\n\x1a\n")  # the page, drawn

    def test_a_failure_is_kept_in_plain_words_and_the_form_offers_to_read_again(self, chat):
        import requests

        try:
            raise requests.ConnectionError("http://10.0.0.5:11434 refused")
        except requests.ConnectionError as cause:
            error = ai_client.AIProviderError("down")
            error.__cause__ = cause
        chat.side_effect = error
        bill = bills.read_bill(self.upload().pk)
        self.assertEqual(bill.reading, BillReading.FAILED)
        self.assertNotIn("10.0.0.5", bill.reading_error)
        self.assertIn("could not be reached", bill.reading_error)
        page = self.login(self.desk).get(bill.get_edit_url())
        self.assertContains(page, bill.reading_error)
        self.assertContains(page, reverse("vertex-bill-read-again", args=[bill.pk]))

    def test_a_model_that_cannot_read_pictures_is_named_as_the_reason(self, chat):
        chat.side_effect = ai_client.AIProviderError("model does not support images")
        bill = bills.read_bill(self.upload("photo.png", png_bytes()).pk)
        self.assertIn("could not read this picture", bill.reading_error)

    def test_an_answer_that_is_not_json_or_says_nothing_fails_the_reading(self, chat):
        chat.return_value = "Sorry, I cannot help."
        self.assertEqual(bills.read_bill(self.upload().pk).reading, BillReading.FAILED)
        chat.return_value = json.dumps({name: "" for name in bills.READ_FIELDS})
        self.assertIn("Nothing could be read", bills.read_bill(self.upload().pk).reading_error)

    def test_the_page_stops_waiting_once_the_reading_is_over_or_stuck(self, chat):
        bill = self.upload()
        client = self.login(self.desk)
        url = reverse("vertex-bill-reading", args=[bill.pk])
        self.assertEqual(client.get(url, **HX).content, b"")
        Bill.objects.filter(pk=bill.pk).update(reading_started_at=timezone.now() - timedelta(hours=2))
        self.assertNotEqual(client.get(url, **HX).content, b"")  # reloads: the reading never finished
        page = client.get(bill.get_edit_url())
        self.assertContains(page, "The reading did not finish")

    def test_read_again_starts_a_new_reading(self, chat):
        bill = self.upload()
        Bill.objects.filter(pk=bill.pk).update(reading=BillReading.FAILED, reading_error="x")
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.login(self.desk).post(reverse("vertex-bill-read-again", args=[bill.pk]))
        bill.refresh_from_db()
        self.assertEqual(bill.reading, BillReading.READING)
        self.assertEqual(len(callbacks), 1)


class WhoSeesWhatTests(BillBase):
    def test_the_front_desk_sees_its_own_bills_and_finance_sees_all(self):
        mine = self.bill(vendor_name="Desk vendor")
        theirs = self.bill(self.desk2, vendor_name="Desk2 vendor")
        ids = lambda who: set(access.visible_bills(who.employee_user_id).values_list("pk", flat=True))
        self.assertEqual(ids(self.desk), {mine.pk})
        for who in (self.acct, self.hr, self.boss):
            self.assertEqual(ids(who), {mine.pk, theirs.pk}, who)
        self.assertEqual(ids(self.nobody), set())
        listing = self.login(self.desk).get(reverse("vertex-bill-list"), **HX).content.decode()
        self.assertIn("Desk vendor", listing)
        self.assertNotIn("Desk2 vendor", listing)
        self.assertEqual(self.login(self.desk).get(theirs.get_absolute_url()).status_code, 404)

    def test_hr_and_leadership_read_bills_but_change_nothing(self):
        bill = self.bill()
        client = self.login(self.hr)
        page = client.get(bill.get_absolute_url())
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["can_pay"])
        self.assertFalse(page.context["can_edit"])
        self.assertContains(client.get(bill.get_pay_url(), **HX), DENIED)
        self.assertDenied(client.get(bill.get_edit_url()))
        self.assertDenied(client.get(reverse("vertex-bill-new")))

    def test_people_without_bills_cannot_open_the_page(self):
        self.assertDenied(self.login(self.nobody).get(reverse("vertex-bills")))
        self.assertContains(self.login(self.nobody).get(reverse("vertex-bill-list"), **HX), DENIED)

    def test_the_vendor_is_shown_as_text(self):
        self.bill(vendor_name="<img src=x onerror=alert(1)>", bill_number="<b>7</b>")
        listing = self.login(self.acct).get(reverse("vertex-bill-list"), **HX).content.decode()
        self.assertNotIn("<img src=x", listing)
        self.assertNotIn("<b>7</b>", listing)

    def test_the_document_opens_only_for_those_who_see_the_bill(self):
        from horilla.media_access import may_open

        bill = self.bill()
        bills.attach_document(bill, SimpleUploadedFile("bill.pdf", pdf_bytes()))
        bill.save()
        response = self.login(self.desk).get(bill.get_document_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", self.login(self.acct).get(bill.get_document_url() + "?download=1")["Content-Disposition"])
        self.assertEqual(self.login(self.desk2).get(bill.get_document_url()).status_code, 404)
        self.assertTrue(may_open(self.acct.employee_user_id, bill.document.name))
        self.assertFalse(may_open(self.desk2.employee_user_id, bill.document.name))
        self.assertFalse(may_open(self.nobody.employee_user_id, bill.document.name))

    def test_the_summary_counts_what_is_due_overdue_unpaid_and_paid_this_month(self):
        today = timezone.localdate()
        self.bill(due_date=today + timedelta(days=3), total_amount=Decimal("100"))
        self.bill(due_date=today - timedelta(days=2), total_amount=Decimal("200"))
        self.bill(due_date=today + timedelta(days=30), total_amount=Decimal("400"))
        self.bill(status=BillStatus.PAID, paid_on=today, payment_mode="upi", total_amount=Decimal("800"))
        self.bill(status=BillStatus.CANCELLED, due_date=today - timedelta(days=9))
        summary = self.login(self.acct).get(reverse("vertex-bills")).context["summary"]
        self.assertEqual((summary["due_soon_count"], summary["due_soon_amount"]), (1, Decimal("100")))
        self.assertEqual((summary["overdue_count"], summary["overdue_amount"]), (1, Decimal("200")))
        self.assertEqual((summary["unpaid_count"], summary["unpaid_amount"]), (3, Decimal("700")))
        self.assertEqual((summary["paid_month_count"], summary["paid_month_amount"]), (1, Decimal("800")))

    def test_overdue_can_be_filtered_on(self):
        today = timezone.localdate()
        self.bill(vendor_name="Late vendor", due_date=today - timedelta(days=1))
        self.bill(vendor_name="Early vendor", due_date=today + timedelta(days=5))
        listing = self.login(self.acct).get(reverse("vertex-bill-list") + "?status=overdue", **HX).content.decode()
        self.assertIn("Late vendor", listing)
        self.assertNotIn("Early vendor", listing)


class PayingTests(BillBase):
    def test_marking_paid_keeps_the_date_mode_and_reference(self):
        bill = self.bill()
        today = timezone.localdate()
        self.login(self.desk).post(bill.get_pay_url(), {
            "paid_on": today.isoformat(), "payment_mode": "bank_transfer", "payment_reference": " UTR123 ",
            "payment_note": "NEFT",
        }, **HX)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.PAID)
        self.assertEqual(bill.paid_on, today)
        self.assertEqual(bill.payment_mode, "bank_transfer")
        self.assertEqual(bill.payment_reference, "UTR123")
        page = self.login(self.desk).get(bill.get_absolute_url())
        self.assertContains(page, "UTR123")
        self.assertFalse(page.context["can_pay"])
        self.assertFalse(page.context["can_edit"])

    def test_a_payment_cannot_be_dated_in_the_future_or_paid_twice(self):
        bill = self.bill()
        tomorrow = timezone.localdate() + timedelta(days=1)
        self.login(self.desk).post(bill.get_pay_url(), {"paid_on": tomorrow.isoformat(), "payment_mode": "upi"}, **HX)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.UNPAID)
        bills.mark_paid(bill, timezone.localdate(), "upi")
        with self.assertRaises(bills.BillError):
            bills.mark_paid(bill, timezone.localdate(), "cash")
        self.assertContains(self.login(self.desk).get(bill.get_pay_url(), **HX), DENIED)

    def test_the_front_desk_cannot_pay_a_bill_it_cannot_see(self):
        bill = self.bill(self.desk2)
        self.assertContains(self.login(self.desk).get(bill.get_pay_url(), **HX), DENIED)
        self.login(self.acct).post(bill.get_pay_url(), {
            "paid_on": timezone.localdate().isoformat(), "payment_mode": "cheque",
        }, **HX)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.PAID)

    def test_a_cancelled_bill_stays_on_record(self):
        from vertex.models import BillCancellation

        bill = self.bill()
        page = self.login(self.desk).get(bill.get_absolute_url())
        # worded as a status change, so nobody takes it for a delete
        self.assertContains(page, "Mark as cancelled")
        self.assertContains(page, "It is not deleted")
        self.assertEqual(str(BillCancellation._meta.verbose_name), "Mark bills as cancelled")
        response = self.login(self.desk).post(reverse("vertex-bill-cancel", args=[bill.pk]), follow=True)
        self.assertContains(response, "Bill marked as cancelled. It stays in the list and gets no more alerts.")
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.CANCELLED)
        self.assertFalse(access.can_edit_bill(self.desk.employee_user_id, bill))


class OnePermissionPerActionTests(BillBase):
    """Each action on a bill has a permission of its own: given alone it allows that action and no other,
    and taken away it stops that action only. The roles are starting sets, nothing more."""

    def give(self, who, *codenames):
        from vertex.tests.test_projects import grant

        grant(who, *codenames)

    def only(self, who, *codenames):
        """who, with exactly these bill permissions."""
        who.employee_user_id.groups.clear()
        who.employee_user_id.user_permissions.clear()
        self.give(who, *codenames)

    def allowed(self, who, bill):
        from horilla_auth.models import HorillaUser

        user = HorillaUser.objects.get(pk=who.employee_user_id.pk)  # fresh, without cached permissions
        can = {
            "edit": access.can_edit_bill(user, bill),
            "pay": access.can_pay_bill(user, bill),
            "cancel": access.can_cancel_bill(user, bill),
            "discard": access.can_discard_bill(user, bill),
            "alert settings": access.can_set_bill_alerts(user),
            "send alerts now": access.can_send_bill_alerts(user),
        }
        return {action for action, yes in can.items() if yes}

    def test_each_permission_alone_allows_its_own_action_and_no_other(self):
        unpaid = self.bill()
        draft = self.bill(status=BillStatus.DRAFT)
        for codename, bill, action in [
            ("change_bill", unpaid, "edit"),
            ("change_billpayment", unpaid, "pay"),
            ("change_billcancellation", unpaid, "cancel"),
            ("delete_bill", draft, "discard"),
            ("change_billalertsetting", unpaid, "alert settings"),
            ("change_billalertsend", unpaid, "send alerts now"),
        ]:
            with self.subTest(codename):
                self.only(self.nobody, "view_bill", "view_allbills", codename)
                self.assertEqual(self.allowed(self.nobody, bill), {action})
        self.only(self.nobody, "view_bill", "view_allbills")
        self.assertEqual(self.allowed(self.nobody, unpaid) | self.allowed(self.nobody, draft), set())

    def test_taking_away_the_right_to_pay_stops_paying_only(self):
        bill = self.bill()
        self.only(self.desk, *(code for code in DESK if code != "change_billpayment"))
        client = self.login(self.desk)
        page = client.get(bill.get_absolute_url())
        self.assertEqual((page.context["can_pay"], page.context["can_edit"], page.context["can_cancel"]), (False, True, True))
        self.assertNotContains(page, bill.get_pay_url())
        self.assertNotIn(bill.get_pay_url(), client.get(reverse("vertex-bill-list"), **HX).content.decode())
        self.assertContains(client.get(bill.get_pay_url(), **HX), DENIED)
        client.post(bill.get_pay_url(), {"paid_on": timezone.localdate().isoformat(), "payment_mode": "upi"}, **HX)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.UNPAID)

    def test_the_right_to_pay_given_to_someone_who_only_reads_bills(self):
        bill = self.bill()
        self.give(self.hr, "change_billpayment")
        client = self.login(self.hr)
        page = client.get(bill.get_absolute_url())
        self.assertEqual((page.context["can_pay"], page.context["can_edit"], page.context["can_cancel"]), (True, False, False))
        self.assertIn(bill.get_pay_url(), client.get(reverse("vertex-bill-list"), **HX).content.decode())
        client.post(bill.get_pay_url(), {"paid_on": timezone.localdate().isoformat(), "payment_mode": "cheque"}, **HX)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.PAID)

    def test_cancelling_needs_its_own_permission(self):
        bill = self.bill()
        self.only(self.desk, *(code for code in DESK if code != "change_billcancellation"))
        page = self.login(self.desk).get(bill.get_absolute_url())
        self.assertFalse(page.context["can_cancel"])
        self.assertNotContains(page, reverse("vertex-bill-cancel", args=[bill.pk]))
        self.assertDenied(self.login(self.desk).post(reverse("vertex-bill-cancel", args=[bill.pk])))
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatus.UNPAID)

    def test_discarding_a_draft_needs_its_own_permission(self):
        self.only(self.desk, *(code for code in DESK if code != "delete_bill"))
        draft = bills.upload_bill(SimpleUploadedFile("bill.pdf", pdf_bytes()), self.desk)
        Bill.objects.filter(pk=draft.pk).update(reading=BillReading.DONE)
        page = self.login(self.desk).get(draft.get_edit_url())
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "bill-discard-form")
        self.assertDenied(self.login(self.desk).post(reverse("vertex-bill-discard", args=[draft.pk])))
        self.assertTrue(Bill.objects.filter(pk=draft.pk).exists())

    def test_whoever_may_add_bills_finishes_their_own_upload_without_the_right_to_edit(self):
        self.only(self.desk, "view_bill", "add_bill")
        draft = bills.upload_bill(SimpleUploadedFile("bill.pdf", pdf_bytes()), self.desk)
        Bill.objects.filter(pk=draft.pk).update(reading=BillReading.DONE)
        others = bills.upload_bill(SimpleUploadedFile("other.pdf", pdf_bytes("Another vendor " * 9)), self.desk2)
        client = self.login(self.desk)
        self.assertEqual(client.get(draft.get_edit_url()).status_code, 200)
        client.post(draft.get_edit_url(), self.form_data())
        draft.refresh_from_db()
        self.assertEqual(draft.status, BillStatus.UNPAID)
        self.assertEqual(self.allowed(self.desk, draft), set())  # saved: changing it now needs change_bill
        self.assertEqual(self.login(self.desk).get(others.get_edit_url()).status_code, 404)

    def test_the_alert_settings_follow_their_own_permission(self):
        from types import SimpleNamespace

        from horilla_auth.models import HorillaUser
        from vertex.sidebar import bill_alert_settings_accessibility

        def listed(who):  # in Settings > Vertex; a fresh user, without cached permissions
            user = HorillaUser.objects.get(pk=who.employee_user_id.pk)
            return bill_alert_settings_accessibility(SimpleNamespace(user=user), None, None)

        page = reverse("vertex-bill-alert-settings")
        self.assertTrue(listed(self.acct))
        self.assertContains(self.login(self.acct).get(page), reverse("vertex-bill-alerts"))
        # in Settings > Vertex now, not on the Bills page
        self.assertNotIn(reverse("vertex-bill-alerts"), self.login(self.acct).get(reverse("vertex-bill-nav"), **HX).content.decode())
        alert_perms = {"change_billalertsetting", "change_billalertsend"}
        self.only(self.acct, *(code for code in ACCOUNTANT if code not in alert_perms))
        self.assertFalse(listed(self.acct))
        self.assertDenied(self.login(self.acct).get(page))
        self.assertContains(self.login(self.acct).get(reverse("vertex-bill-alerts"), **HX), DENIED)
        self.give(self.desk, "change_billalertsetting")  # without seeing anyone else's bills
        self.assertTrue(listed(self.desk))
        self.assertEqual(self.login(self.desk).get(page).status_code, 200)
        self.login(self.desk).post(
            reverse("vertex-bill-alerts"), {"alerts_on": "on", "alert_time": "09:00", "days_before": "5", "overdue_every": "1"}, **HX
        )
        self.assertEqual((bills.alerts_on(), bills.alert_settings()), (True, ([5], 1)))


    def test_sending_now_and_changing_the_settings_are_separate_permissions(self):
        page = reverse("vertex-bill-alert-settings")
        send = reverse("vertex-bill-alerts-send-now")
        edit = reverse("vertex-bill-alerts")
        self.give(self.desk, "change_billalertsend")  # may send now, may not change anything
        shown = self.login(self.desk).get(page)
        self.assertContains(shown, send)
        self.assertNotContains(shown, edit)
        self.assertContains(self.login(self.desk).get(edit, **HX), DENIED)
        self.give(self.desk2, "change_billalertsetting")  # may change the settings, may not send now
        shown = self.login(self.desk2).get(page)
        self.assertContains(shown, edit)
        self.assertNotContains(shown, send)
        self.assertDenied(self.login(self.desk2).post(send))


class PermissionHandOverTests(BillBase):
    BILL_CODES = {"view_bill", "add_bill", "change_bill", "delete_bill", "view_allbills", "change_billpayment",
                  "change_billcancellation", "change_billalertsetting"}

    def test_whoever_could_do_an_action_before_keeps_it_after_the_upgrade(self):
        import importlib

        from django.apps import apps
        from django.contrib.auth.models import Group, Permission

        step = importlib.import_module("vertex.migrations.0021_bill_action_permissions").keep_what_everyone_could_do
        perms = lambda *codes: Permission.objects.filter(content_type__app_label="vertex", codename__in=codes)
        held = lambda queryset: set(queryset.filter(codename__in=self.BILL_CODES).values_list("codename", flat=True))
        finance = Group.objects.create(name="Old finance")
        finance.permissions.set(perms("view_bill", "change_bill", "view_allbills"))
        desk = Group.objects.create(name="Old desk")
        desk.permissions.set(perms("view_bill", "change_bill"))
        readers = Group.objects.create(name="Readers")
        readers.permissions.set(perms("view_bill", "view_allbills"))
        split = self.nobody.employee_user_id  # change_bill of their own, every bill through a group
        split.user_permissions.set(perms("change_bill"))
        split.groups.add(readers)

        step(apps, None)

        moved = {"change_billpayment", "change_billcancellation", "delete_bill"}
        alerts = {"change_billalertsetting"}  # view_billalert, handed out here too, went in 0022
        self.assertEqual(held(finance.permissions.all()), {"view_bill", "change_bill", "view_allbills", *moved, *alerts})
        self.assertEqual(held(desk.permissions.all()), {"view_bill", "change_bill", *moved})
        self.assertEqual(held(readers.permissions.all()), {"view_bill", "view_allbills"})
        self.assertEqual(held(split.user_permissions.all()), {"change_bill", *moved, *alerts})

    def test_the_old_alerts_permission_is_taken_from_everyone_who_held_it(self):
        import importlib

        from django.apps import apps
        from django.contrib.auth.models import Group, Permission
        from django.contrib.contenttypes.models import ContentType

        step = importlib.import_module("vertex.migrations.0022_bill_alerts_one_permission").drop_the_alerts_permission
        old_type, _ = ContentType.objects.get_or_create(app_label="vertex", model="billalert")
        old = Permission.objects.create(content_type=old_type, codename="view_billalert", name="Can view bill due-date alerts")
        settings_perm = Permission.objects.get(content_type__app_label="vertex", codename="change_billalertsetting")
        finance = Group.objects.create(name="Old finance")
        finance.permissions.set([old, settings_perm])
        self.desk.employee_user_id.user_permissions.add(old)

        step(apps, None)

        self.assertFalse(Permission.objects.filter(codename="view_billalert").exists())
        self.assertEqual(list(finance.permissions.all()), [settings_perm])
        self.assertFalse(self.desk.employee_user_id.user_permissions.filter(codename="view_billalert").exists())


class ChecksTests(BillBase):
    def test_the_same_file_or_the_same_number_from_the_vendor_is_flagged(self):
        data = pdf_bytes()  # each new PDF carries its own id and time, so the same file is the same bytes
        first = bills.upload_bill(SimpleUploadedFile("a.pdf", data), self.desk)
        second = bills.upload_bill(SimpleUploadedFile("b.pdf", data), self.desk)
        self.assertIn(first, bills.duplicates_of(second))
        one = self.bill(vendor_name="Paper House", bill_number="PH-77")
        two = self.bill(vendor_name="paper house", bill_number="ph-77")
        three = self.bill(vendor_name="Other", bill_number="PH-77")
        self.assertIn(one, bills.duplicates_of(two))
        self.assertNotIn(three, bills.duplicates_of(two))
        page = self.login(self.desk).get(two.get_edit_url())
        self.assertContains(page, "This bill may already be entered")

    def test_amounts_that_do_not_add_up_are_flagged(self):
        bill = self.bill(subtotal=Decimal("1000"), tax_amount=Decimal("180"), total_amount=Decimal("1500"))
        self.assertTrue(any("does not add up" in note for note in bills.warnings_for(bill)))
        bill.total_amount = Decimal("1180.40")
        self.assertEqual(bills.warnings_for(bill), [])


@MAIL
class AlertTests(BillBase):
    def setUp(self):
        super().setUp()
        mail.outbox.clear()

    def test_which_alert_is_due_on_which_day(self):
        due = date(2026, 12, 20)
        key = lambda today: bills.alert_key(due, today, [7, 3, 1], 3)
        self.assertEqual(key(date(2026, 12, 10)), "")
        self.assertEqual(key(date(2026, 12, 13)), "before-7")
        self.assertEqual(key(date(2026, 12, 16)), "before-7")
        self.assertEqual(key(date(2026, 12, 17)), "before-3")
        self.assertEqual(key(date(2026, 12, 19)), "before-1")
        self.assertEqual(key(date(2026, 12, 20)), "due")
        self.assertEqual(key(date(2026, 12, 21)), "overdue-0")
        self.assertEqual(key(date(2026, 12, 23)), "overdue-0")
        self.assertEqual(key(date(2026, 12, 24)), "overdue-1")

    def test_the_daily_job_tells_whoever_entered_it_once_per_alert(self):
        today = timezone.localdate()
        bill = self.bill(vendor_name="Power Co", due_date=today + timedelta(days=3))
        self.assertEqual(jobs.run_now("bill_alerts", today), 1)
        told = set(Notification.objects.values_list("recipient__username", flat=True))
        self.assertEqual(told, {self.desk.employee_user_id.username})
        note = Notification.objects.first()
        self.assertIn("Power Co", note.verb)
        self.assertEqual(note.data["redirect"], bill.get_absolute_url())
        self.assertEqual([m.to[0] for m in mail.outbox], ["desk@e.example"])
        self.assertEqual(jobs.run_now("bill_alerts", today), 0)  # the same alert is not sent twice
        self.assertEqual(jobs.run_now("bill_alerts", today + timedelta(days=2)), 1)  # the next window
        self.assertEqual(jobs.run_now("bill_alerts", today + timedelta(days=3)), 1)  # due today
        self.assertEqual(jobs.run_now("bill_alerts", today + timedelta(days=4)), 1)  # overdue
        self.assertEqual(jobs.run_now("bill_alerts", today + timedelta(days=5)), 0)
        self.assertEqual(jobs.run_now("bill_alerts", today + timedelta(days=7)), 1)  # every 3 days while overdue

    def test_alerts_go_only_to_whoever_entered_the_bill(self):
        today = timezone.localdate()
        mine = self.bill(vendor_name="Desk vendor", due_date=today + timedelta(days=1))
        theirs = self.bill(self.desk2, vendor_name="Desk2 vendor", due_date=today + timedelta(days=1))
        # acct (with the alert settings) and hr see every bill: seeing a bill brings no alerts
        self.assertEqual(bills.send_due_alerts(today), 2)
        told = {}
        for note in Notification.objects.all():
            told.setdefault(note.data["redirect"], set()).add(note.recipient.username)
        name = lambda who: who.employee_user_id.username
        self.assertEqual(told, {mine.get_absolute_url(): {name(self.desk)}, theirs.get_absolute_url(): {name(self.desk2)}})

    def test_no_alert_for_someone_who_can_no_longer_see_the_bill(self):
        today = timezone.localdate()
        bill = self.bill(due_date=today + timedelta(days=1))
        self.desk.employee_user_id.groups.clear()  # say, left the job: no bill permissions any more
        self.assertEqual(bills.send_due_alerts(today), 1)
        self.assertFalse(Notification.objects.exists())
        bill.refresh_from_db()
        self.assertEqual(bill.last_alert, "before-1")  # counted as sent: not retried every day

    def test_the_people_picked_in_the_settings_get_the_alerts_of_the_bills_they_can_open(self):
        today = timezone.localdate()
        mine = self.bill(vendor_name="Desk vendor", due_date=today + timedelta(days=1))
        theirs = self.bill(self.desk2, vendor_name="Desk2 vendor", due_date=today + timedelta(days=1))
        client = self.login(self.acct)
        # a chip picker whose search also matches each person's e-mail
        modal = client.get(reverse("vertex-bill-alerts"), **HX)
        self.assertContains(modal, "data-vm-people")
        self.assertContains(modal, 'data-email="acct@e.example"')
        # acct sees every bill; desk2 only the ones it entered; hr sees every bill but is not picked
        client.post(reverse("vertex-bill-alerts"), {
            "alerts_on": "on", "alert_time": "09:00", "days_before": "7,3,1", "overdue_every": "3", "also_to": [self.acct.pk, self.desk2.pk],
        }, **HX)
        self.assertEqual(set(bills.alert_also_to()), {self.acct, self.desk2})
        page = client.get(reverse("vertex-bill-alert-settings"))
        self.assertContains(page, self.acct.get_full_name())
        self.assertContains(page, "only the bills they entered")  # desk2 lacks Bills (all)
        self.assertEqual(bills.send_due_alerts(today), 2)
        told = {}
        for note in Notification.objects.all():
            told.setdefault(note.data["redirect"], set()).add(note.recipient.username)
        name = lambda who: who.employee_user_id.username
        self.assertEqual(told[mine.get_absolute_url()], {name(self.desk), name(self.acct)})
        self.assertEqual(told[theirs.get_absolute_url()], {name(self.desk2), name(self.acct)})  # once, not twice
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["acct@e.example", "acct@e.example", "desk2@e.example", "desk@e.example"])

    def test_someone_picked_who_left_gets_no_more_alerts(self):
        bills.save_alert_settings(True, [7, 3, 1], 3, [self.acct])
        type(self.acct).objects.filter(pk=self.acct.pk).update(is_active=False)
        self.assertEqual(list(bills.alert_also_to()), [])
        today = timezone.localdate()
        self.bill(due_date=today + timedelta(days=1))
        bills.send_due_alerts(today)
        self.assertEqual(set(Notification.objects.values_list("recipient__username", flat=True)), {self.desk.employee_user_id.username})

    def test_switched_off_no_alert_goes_out_and_switched_on_they_start_again(self):
        today = timezone.localdate()
        self.bill(due_date=today + timedelta(days=1))
        client = self.login(self.acct)
        client.post(reverse("vertex-bill-alerts"), {"alert_time": "09:00", "days_before": "7,3,1", "overdue_every": "3"}, **HX)  # box unticked
        self.assertFalse(bills.alerts_on())
        self.assertContains(client.get(reverse("vertex-bill-alert-settings")), "No bill alerts are sent")
        self.assertEqual(jobs.run_now("bill_alerts", today), 0)
        self.assertFalse(Notification.objects.exists())
        client.post(reverse("vertex-bill-alerts"), {"alerts_on": "on", "alert_time": "09:00", "days_before": "7,3,1", "overdue_every": "3"}, **HX)
        self.assertTrue(bills.alerts_on())
        self.assertEqual(bills.send_due_alerts(today), 1)
        self.assertEqual(Notification.objects.count(), 1)

    def test_paid_cancelled_draft_and_far_off_bills_get_no_alert(self):
        today = timezone.localdate()
        soon = today + timedelta(days=1)
        self.bill(status=BillStatus.PAID, paid_on=today, payment_mode="upi", due_date=soon)
        self.bill(status=BillStatus.CANCELLED, due_date=soon)
        self.bill(status=BillStatus.DRAFT, due_date=soon)
        self.bill(due_date=today + timedelta(days=40))
        self.bill(due_date=None)
        self.assertEqual(bills.send_due_alerts(today), 0)
        self.assertFalse(Notification.objects.exists())

    def test_a_new_due_date_starts_the_alerts_afresh(self):
        today = timezone.localdate()
        bill = self.bill(due_date=today + timedelta(days=1))
        bills.send_due_alerts(today)
        bill.refresh_from_db()
        self.assertEqual(bill.last_alert, "before-1")
        self.login(self.desk).post(bill.get_edit_url(), self.form_data(
            bill_date=today.isoformat(), due_date=(today + timedelta(days=1)).isoformat(), vendor_name="Same day",
        ))
        bill.refresh_from_db()
        self.assertEqual(bill.last_alert, "before-1")  # unchanged date: no repeat
        self.login(self.desk).post(bill.get_edit_url(), self.form_data(
            bill_date=today.isoformat(), due_date=(today + timedelta(days=2)).isoformat(),
        ))
        bill.refresh_from_db()
        self.assertEqual(bill.last_alert, "")

    def test_alerts_go_out_from_the_time_set(self):
        from datetime import datetime, time

        day = date(2026, 12, 15)  # a Tuesday, outside every other job's window before 16:00
        at = lambda hour, minute: timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))
        self.bill(due_date=day + timedelta(days=1))
        self.assertEqual(bills.alert_time(), time(9, 0))  # until someone sets it
        client = self.login(self.acct)
        client.post(reverse("vertex-bill-alerts"), {
            "alerts_on": "on", "alert_time": "15:30", "days_before": "7,3,1", "overdue_every": "3",
        }, **HX)
        self.assertEqual(bills.alert_time(), time(15, 30))
        self.assertContains(client.get(reverse("vertex-bill-alert-settings")), "<b>15:30</b>")
        self.assertNotIn("bill_alerts", jobs.run_due(at(15, 0)))
        self.assertEqual(jobs.run_due(at(15, 45)).get("bill_alerts"), 1)
        self.assertNotIn("bill_alerts", jobs.run_due(at(15, 59)))  # once a day

    def test_send_alerts_now(self):
        today = timezone.localdate()
        self.bill(vendor_name="Power Co", due_date=today + timedelta(days=1))
        send = reverse("vertex-bill-alerts-send-now")
        self.assertDenied(self.login(self.desk).post(send))  # entered the bill, may not send now
        self.assertFalse(Notification.objects.exists())
        client = self.login(self.acct)
        self.assertContains(client.post(send, follow=True), "Alerts sent for 1 bill(s).")
        self.assertEqual(Notification.objects.count(), 1)  # to whoever entered it
        self.assertEqual(jobs.run_now("bill_alerts", today), 0)  # the daily run skips what went now
        self.assertContains(client.post(send, follow=True), "every alert due today has already gone out")
        self.assertEqual(Notification.objects.count(), 1)
        bills.save_alert_settings(False, [7, 3, 1], 3, [])
        self.assertContains(client.post(send, follow=True), "Bill alerts are switched off")

    def test_two_runs_at_once_send_each_alert_once(self):
        today = timezone.localdate()
        bill = self.bill(due_date=today + timedelta(days=1))
        real_key = bills.alert_key

        def another_run_got_there_first(*args):
            key = real_key(*args)
            Bill.objects.filter(pk=bill.pk).update(last_alert=key)  # say, another server process a moment earlier
            return key

        with patch.object(bills, "alert_key", side_effect=another_run_got_there_first):
            self.assertEqual(bills.send_due_alerts(today), 0)
        self.assertFalse(Notification.objects.exists())

    def test_finance_sets_when_alerts_go_out(self):
        self.assertContains(self.login(self.desk).get(reverse("vertex-bill-alerts"), **HX), DENIED)
        self.assertContains(self.login(self.hr).get(reverse("vertex-bill-alerts"), **HX), DENIED)
        client = self.login(self.acct)
        page = client.post(
            reverse("vertex-bill-alerts"), {"alerts_on": "on", "alert_time": "09:00", "days_before": "10, 2,x", "overdue_every": "2"}, **HX
        )
        self.assertContains(page, "Use whole numbers")
        client.post(reverse("vertex-bill-alerts"), {"alerts_on": "on", "alert_time": "09:00", "days_before": "10, 2", "overdue_every": "2"}, **HX)
        self.assertEqual(bills.alert_settings(), ([10, 2], 2))
        today = timezone.localdate()
        self.bill(due_date=today + timedelta(days=9))
        self.assertEqual(bills.send_due_alerts(today), 1)
