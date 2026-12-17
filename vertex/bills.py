"""
vertex/bills.py

The rules of Bills & Invoices: storing a bill's document, reading it with the configured AI (Settings >
AI Settings: the local model or OpenAI) to fill the form in, the checks shown on the form (the same bill
entered twice, totals that do not add up), marking a bill paid, and the due-date alerts (switched on or off
and timed in Settings > Vertex > Bill Alerts).

Reading runs in a background thread, as the recruitment AI features do: a local model can take longer
than the web server allows one request. The bill stays a draft until its details are saved, and a read
is never trusted on its own: only empty fields are filled, each one is checked here, and the form
highlights what was filled so a person confirms it.
"""

import hashlib
import io
import json
import logging
import os
import re
import threading
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _t

from horilla.background_utils import with_db_cleanup
from vertex.models import Bill, BillReading, BillStatus, ExpenseCategory, VertexSetting
from vertex.notify import notify_employees

logger = logging.getLogger(__name__)

DOCUMENT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}
DOCUMENT_MAX_BYTES = 10 * 1000 * 1000
TEXT_LIMIT = 12000  # characters of PDF text given to the AI
MIN_TEXT = 40  # fewer readable characters than this: a scanned PDF, read as pictures
PAGES_AS_IMAGES = 2
IMAGE_MAX_SIDE = 2000
GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
AMOUNT_LIMIT = Decimal("9999999999.99")

ALERTS_ON_KEY = "bills.alertsOn"
ALERT_DAYS_KEY = "bills.alertDaysBefore"
OVERDUE_EVERY_KEY = "bills.overdueEveryDays"
ALSO_TO_KEY = "bills.alertAlsoTo"
ALERT_TIME_KEY = "bills.alertTime"
DEFAULT_ALERT_DAYS = "7,3,1"
DEFAULT_OVERDUE_EVERY = 3
DEFAULT_ALERT_TIME = time(9, 0)

READ_FIELDS = [
    "vendor_name", "vendor_gstin", "bill_number", "bill_date", "due_date",
    "subtotal", "tax_amount", "total_amount", "category", "description",
]
TEXT_LIMITS = {"vendor_name": 150, "bill_number": 60, "description": 300}

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {name: {"type": "string"} for name in READ_FIELDS},
    "required": READ_FIELDS,
}


class BillError(Exception):
    """A step that cannot be done, in words for the person who tried it."""


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------


def document_kind(data: bytes):
    """"pdf", "png" or "jpeg" from the file's first bytes (its name can say anything), else None."""
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    return None


def check_document(upload):
    """Raise BillError unless the upload is a real PDF, PNG or JPG of at most 10 MB."""
    if upload is None:
        return
    if upload.size == 0:
        raise BillError(_t("The file is empty."))
    if upload.size > DOCUMENT_MAX_BYTES:
        raise BillError(_t("The file is larger than 10 MB."))
    if os.path.splitext(upload.name)[1].lower() not in DOCUMENT_EXTENSIONS:
        raise BillError(_t("Upload a PDF, PNG or JPG file."))
    upload.seek(0)
    head = upload.read(8)
    upload.seek(0)
    if document_kind(head) is None:
        raise BillError(_t("This file is not a real PDF, PNG or JPG."))


def attach_document(bill, upload):
    """Store the document (replacing an earlier one) with its name, size and fingerprint."""
    upload.seek(0)
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    old = bill.document.name if bill.document else None
    bill.document.save(upload.name, upload, save=False)
    bill.document_name = os.path.basename(upload.name)[:255]
    bill.document_size = upload.size
    bill.document_sha256 = digest.hexdigest()
    if old and old != bill.document.name:
        bill.document.storage.delete(old)


@transaction.atomic
def upload_bill(upload, actor):
    """A new draft bill from an uploaded document; its reading starts once the draft is saved."""
    check_document(upload)
    bill = Bill(status=BillStatus.DRAFT, created_by=actor)
    attach_document(bill, upload)
    bill.save()
    start_reading(bill)
    return bill


# ---------------------------------------------------------------------------
# Reading the document with the configured AI
# ---------------------------------------------------------------------------


def start_reading(bill):
    """Mark the bill as being read and read it in the background once the current transaction commits."""
    if not bill.document:
        raise BillError(_t("There is no document to read."))
    bill.reading = BillReading.READING
    bill.reading_started_at = timezone.now()
    bill.reading_error = ""
    bill.save(update_fields=["reading", "reading_started_at", "reading_error"])
    transaction.on_commit(lambda: threading.Thread(target=_read_in_background, args=(bill.pk,), daemon=True).start())


@with_db_cleanup
def _read_in_background(pk):
    try:
        read_bill(pk)
    except Exception:
        logger.exception("Reading bill %s failed", pk)


def reading_is_stuck(bill):
    """A read the server never finished (restart, deploy) is shown as failed, so the page stops waiting."""
    from recruitment import ai_client

    if bill.reading != BillReading.READING or bill.reading_started_at is None:
        return False
    return timezone.now() - bill.reading_started_at > timedelta(seconds=ai_client.run_time_limit())


def document_content(bill):
    """(text, images): the PDF's own text, or pictures of the pages when it is a scan or a photo."""
    with bill.document.open("rb") as handle:
        data = handle.read()
    kind = document_kind(data[:8])
    if kind == "pdf":
        import fitz

        with fitz.open(stream=data, filetype="pdf") as pdf:
            text = "\n".join(page.get_text() for page in pdf)
            if len(re.sub(r"\s", "", text)) >= MIN_TEXT:
                return text[:TEXT_LIMIT], []
            images = [pdf[i].get_pixmap(dpi=150).tobytes("png") for i in range(min(PAGES_AS_IMAGES, len(pdf)))]
            return "", images
    if kind in ("png", "jpeg"):
        return "", [_shrink(data)]
    raise BillError(_t("This file is not a real PDF, PNG or JPG."))


def _shrink(data):
    """A phone photo can be several megabytes: turn it upright and cap its longest side."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)
            if max(image.size) <= IMAGE_MAX_SIDE and image.format in ("PNG", "JPEG"):
                return data
            image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
            out = io.BytesIO()
            image.convert("RGB").save(out, format="JPEG", quality=85)
            return out.getvalue()
    except Exception:
        return data


def _prompt(text):
    categories = ", ".join(value for value, _label in ExpenseCategory.choices)
    source = (
        f"The text of the document:\n{text}"
        if text
        else "The document is in the attached picture(s)."
    )
    return (
        "You read a bill or invoice that a company received from a vendor and has to pay. "
        "Reply with ONLY a JSON object with these keys, every value a string, and \"\" when the "
        "document does not show it:\n"
        "vendor_name: the business that issued the bill (not the company it is addressed to);\n"
        "vendor_gstin: the vendor's 15-character GSTIN;\n"
        "bill_number: the bill / invoice number;\n"
        "bill_date and due_date: as YYYY-MM-DD;\n"
        "subtotal: the amount before tax; tax_amount: all GST / tax lines added together "
        "(CGST + SGST + IGST + cess); total_amount: the final amount to pay. Amounts as plain "
        "numbers like 12500.50, without currency signs or commas;\n"
        f"category: the best match among {categories};\n"
        "description: one short line saying what the bill is for.\n\n"
        f"{source}"
    )


def read_bill(pk):
    """Read one bill's document and fill in its empty fields. Never raises: a failure is kept on the bill."""
    from recruitment import ai_client

    bill = Bill.objects.filter(pk=pk).first()
    if bill is None or not bill.document:
        return None
    images = []
    try:
        text, images = document_content(bill)
        reply = ai_client.chat(_prompt(text), json_schema=RESPONSE_SCHEMA, temperature=0, images=images or None)
        values = clean_reading(json.loads(reply))
    except BillError as error:
        return _reading_failed(bill, str(error))
    except ai_client.AIProviderError as error:
        if images and _picture_refused(error):
            # the AI answered but refused the pictures: a text-only model
            return _reading_failed(bill, _t(
                "The configured AI could not read this picture. Use a PDF with text, an AI model that reads "
                "pictures, or enter the details by hand."
            ))
        return _reading_failed(bill, ai_client.plain_error(error))
    except (ValueError, TypeError):
        return _reading_failed(bill, _t("The AI's answer could not be used. Enter the details by hand or try again."))
    except Exception:
        logger.exception("Reading bill %s failed", pk)
        return _reading_failed(bill, _t("The document could not be read. Enter the details by hand or try again."))
    if not values:
        return _reading_failed(bill, _t("Nothing could be read from this document. Enter the details by hand."))
    return apply_reading(bill, values)


def _picture_refused(error):
    """
    True when the AI answered but would not take the pictures (a model that reads text only), as opposed to
    being down, too slow, turning the key down or rate limiting, which plain_error already explains.
    """
    import requests

    chain, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append(error)
        error = error.__cause__ or error.__context__
    for err in chain:
        if isinstance(err, (requests.Timeout, requests.ConnectionError)):
            return False
        if isinstance(err, requests.HTTPError):
            return getattr(err.response, "status_code", None) not in (401, 403, 429)
    return True


def _reading_failed(bill, message):
    bill.reading = BillReading.FAILED
    bill.reading_error = str(message)[:255]
    bill.save(update_fields=["reading", "reading_error", "updated_at"])
    return bill


def apply_reading(bill, values):
    """Fill only the fields that are still empty, and remember which ones, for the form to highlight."""
    filled = []
    for name, value in values.items():
        current = getattr(bill, name)
        empty = current in (None, "") or (name == "category" and current == ExpenseCategory.OTHER)
        if empty and value not in (None, ""):
            setattr(bill, name, value)
            filled.append(name)
    bill.reading = BillReading.DONE
    bill.reading_error = ""
    bill.filled_fields = filled
    bill.save()
    return bill


def clean_reading(data):
    """The AI's answer, checked field by field; anything doubtful is left out rather than filled in wrong."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    values = {}
    for name in ("vendor_name", "bill_number", "description"):
        text = _text(data.get(name))
        if text:
            values[name] = text[: TEXT_LIMITS[name]]
    gstin = re.sub(r"\s", "", _text(data.get("vendor_gstin"))).upper()
    if GSTIN.match(gstin):
        values["vendor_gstin"] = gstin
    for name in ("bill_date", "due_date"):
        day = parse_date(data.get(name))
        if day is not None:
            values[name] = day
    if values.get("bill_date") and values.get("due_date") and values["due_date"] < values["bill_date"]:
        values.pop("due_date")
    for name in ("subtotal", "tax_amount", "total_amount"):
        amount = parse_amount(data.get(name))
        if amount is not None:
            values[name] = amount
    if "total_amount" not in values and "subtotal" in values:
        values["total_amount"] = values["subtotal"] + values.get("tax_amount", Decimal("0"))
    category = _text(data.get("category")).lower()
    if category in dict(ExpenseCategory.choices):
        values["category"] = category
    return values


def _text(value):
    return value.strip() if isinstance(value, str) else ""


DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y",
                "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d-%b-%y")


def parse_date(value):
    """A date as an Indian bill writes it (day first), or None; years outside 2000-2100 are refused."""
    text = _text(value).replace(",", ", ").replace("  ", " ")
    for pattern in DATE_FORMATS:
        try:
            day = datetime.strptime(text, pattern).date()
        except ValueError:
            continue
        return day if 2000 <= day.year <= 2100 else None
    return None


def parse_amount(value):
    """An amount such as "1,25,000.50" or "Rs. 1250", or None; zero, negative and absurd values are refused."""
    text = _text(value)
    text = re.sub(r"(?i)(inr|rs\.?|₹|\s|,)", "", text)
    try:
        amount = Decimal(text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return amount if Decimal("0") < amount <= AMOUNT_LIMIT else None


# ---------------------------------------------------------------------------
# Checks shown on the form and the bill's page
# ---------------------------------------------------------------------------


def duplicates_of(bill):
    """Other bills (not cancelled) that look like the same bill: the same file, or the same number from the same vendor."""
    others = Bill.objects.exclude(pk=bill.pk).exclude(status=BillStatus.CANCELLED)
    match = Q(pk__in=[])
    if bill.document_sha256:
        match |= Q(document_sha256=bill.document_sha256)
    if bill.bill_number:
        same_vendor = Q()
        if bill.vendor_gstin:
            same_vendor = Q(vendor_gstin__iexact=bill.vendor_gstin)
        elif bill.vendor_name:
            same_vendor = Q(vendor_name__iexact=bill.vendor_name)
        if same_vendor:
            match |= Q(bill_number__iexact=bill.bill_number) & same_vendor
    return others.filter(match)


def warnings_for(bill):
    notes = []
    if duplicates_of(bill).exists():
        notes.append(_t("This bill may already be entered: the same file, or the same bill number from this vendor."))
    if bill.subtotal is not None and bill.total_amount is not None:
        expected = bill.subtotal + (bill.tax_amount or Decimal("0"))
        if abs(expected - bill.total_amount) > Decimal("1"):
            notes.append(_t("Amount before tax plus GST does not add up to the total. Check the amounts."))
    return notes


# ---------------------------------------------------------------------------
# Saving, paying, cancelling
# ---------------------------------------------------------------------------


def save_details(bill):
    """
    A draft becomes a bill to pay once a person saves its details, and the highlights of the reading go.
    A new due date starts its alerts afresh.
    """
    if bill.status == BillStatus.DRAFT:
        bill.status = BillStatus.UNPAID
    bill.filled_fields = []
    saved_due = Bill.objects.filter(pk=bill.pk).values_list("due_date", flat=True).first() if bill.pk else None
    if bill.due_date != saved_due:
        bill.last_alert = ""
    bill.save()
    return bill


def mark_paid(bill, paid_on, payment_mode, payment_reference="", payment_note=""):
    if bill.status != BillStatus.UNPAID:
        raise BillError(_t("Only an unpaid bill can be marked paid."))
    if paid_on > timezone.localdate():
        raise BillError(_t("The payment date cannot be in the future."))
    bill.status = BillStatus.PAID
    bill.paid_on = paid_on
    bill.payment_mode = payment_mode
    bill.payment_reference = payment_reference
    bill.payment_note = payment_note
    bill.save()
    return bill


def cancel(bill):
    if bill.status != BillStatus.UNPAID:
        raise BillError(_t("Only an unpaid bill can be cancelled."))
    bill.status = BillStatus.CANCELLED
    bill.save(update_fields=["status", "updated_at"])
    return bill


def discard(bill):
    """Delete a draft and its file."""
    if bill.status != BillStatus.DRAFT:
        raise BillError(_t("Only a draft can be discarded."))
    if bill.document:
        bill.document.delete(save=False)
    bill.delete()


# ---------------------------------------------------------------------------
# Due-date alerts
# ---------------------------------------------------------------------------


def alerts_on():
    """Whether the due-date alerts go out at all. On until someone switches them off."""
    raw = VertexSetting.objects.filter(key=ALERTS_ON_KEY).values_list("value", flat=True).first()
    return raw != "0"


def alert_settings():
    """(days before the due date that get an alert, every how many days an overdue bill is reminded)."""
    raw = VertexSetting.objects.filter(key=ALERT_DAYS_KEY).values_list("value", flat=True).first()
    days = parse_alert_days(DEFAULT_ALERT_DAYS if raw is None else raw)
    raw_every = VertexSetting.objects.filter(key=OVERDUE_EVERY_KEY).values_list("value", flat=True).first()
    try:
        every = max(1, min(30, int(raw_every))) if raw_every is not None else DEFAULT_OVERDUE_EVERY
    except (TypeError, ValueError):
        every = DEFAULT_OVERDUE_EVERY
    return days, every


def parse_alert_days(text):
    days = set()
    for part in str(text).split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 60:
            days.add(int(part))
    return sorted(days, reverse=True)


def alert_time():
    """The time of day the daily alerts go out from (the scheduler looks every 15 minutes). 09:00 unless set."""
    raw = VertexSetting.objects.filter(key=ALERT_TIME_KEY).values_list("value", flat=True).first()
    try:
        return datetime.strptime(raw, "%H:%M").time() if raw else DEFAULT_ALERT_TIME
    except ValueError:
        return DEFAULT_ALERT_TIME


def alert_also_to():
    """
    The people picked in Settings > Vertex > Bill Alerts to get the alerts too (say, the accounts team), on top
    of whoever entered each bill. Someone who left (no longer active) drops out on their own.
    """
    from employee.models import Employee

    raw = VertexSetting.objects.filter(key=ALSO_TO_KEY).values_list("value", flat=True).first() or ""
    ids = [int(part) for part in raw.split(",") if part.strip().isdigit()]
    return Employee.objects.filter(pk__in=ids, is_active=True).order_by("employee_first_name", "employee_last_name")


def save_alert_settings(on, days, every, also_to, at=DEFAULT_ALERT_TIME):
    VertexSetting.objects.update_or_create(key=ALERT_TIME_KEY, defaults={"value": at.strftime("%H:%M")})
    VertexSetting.objects.update_or_create(
        key=ALSO_TO_KEY, defaults={"value": ",".join(str(person.pk) for person in also_to)}
    )
    VertexSetting.objects.update_or_create(key=ALERTS_ON_KEY, defaults={"value": "1" if on else "0"})
    VertexSetting.objects.update_or_create(key=ALERT_DAYS_KEY, defaults={"value": ",".join(str(d) for d in days)})
    VertexSetting.objects.update_or_create(key=OVERDUE_EVERY_KEY, defaults={"value": str(every)})


def alert_key(due_date, today, days_before, every):
    """
    Which alert a bill is due for today, "" for none. Before the due date the alert of the window it is in
    ("before-3" from three days out until the next window), so a day the job missed is caught up once, not
    skipped; on the day "due"; afterwards one alert every ``every`` days ("overdue-0", "overdue-1", ...).
    """
    days = (due_date - today).days
    if days > 0:
        windows = [n for n in days_before if n >= days]
        return f"before-{min(windows)}" if windows else ""
    if days == 0:
        return "due"
    return f"overdue-{(-days - 1) // every}"


def alert_recipients(bill, also_to=()):
    """
    Whoever entered the bill and the people picked in the settings (``also_to``), each only while they can
    open the bill: the alert names the vendor and the amount and links to the bill.
    """
    from vertex import access

    people = ([bill.created_by] if bill.created_by_id else []) + list(also_to)
    seen, recipients = set(), []
    for person in people:
        if person.pk in seen or person.employee_user_id is None:
            continue
        seen.add(person.pk)
        if access.visible_bills(person.employee_user_id).filter(pk=bill.pk).exists():
            recipients.append(person)
    return recipients


def _alert_text(bill, today):
    days = (bill.due_date - today).days
    what = {
        "vendor": bill.vendor_name or _t("A bill"),
        "number": f" {bill.bill_number}" if bill.bill_number else "",
        "amount": bill.get_total_display(),
        "date": bill.due_date.strftime("%d %b %Y"),
    }
    if days > 0:
        return _t("Bill due in %(n)s day(s): %(vendor)s%(number)s, %(amount)s, due %(date)s.") % {"n": days, **what}
    if days == 0:
        return _t("Bill due today: %(vendor)s%(number)s, %(amount)s.") % what
    return _t("Bill overdue by %(n)s day(s): %(vendor)s%(number)s, %(amount)s, was due %(date)s.") % {"n": -days, **what}


def send_due_alerts(today=None):
    """
    Bell and e-mail to whoever entered each unpaid bill that reached a new alert, and to the people picked in
    the settings; returns how many bills were alerted. Nothing goes out while the alerts are switched off.

    The daily job (vertex/jobs.py) and "Send alerts now" both come here. Each bill's alert is claimed in the
    database before it is sent, so two runs at once (the button and the job, or two server processes)
    never send the same reminder twice, and the daily run after "Send alerts now" skips what already went.
    """
    if not alerts_on():
        return 0
    today = today or timezone.localdate()
    days_before, every = alert_settings()
    horizon = today + timedelta(days=max(days_before, default=0))
    also_to = list(alert_also_to().select_related("employee_user_id"))
    sent = 0
    bills = Bill.objects.filter(status=BillStatus.UNPAID, due_date__isnull=False, due_date__lte=horizon)
    for bill in bills.select_related("created_by__employee_user_id"):
        key = alert_key(bill.due_date, today, days_before, every)
        if not key or key == bill.last_alert:
            continue
        # claim it: only the run that moves last_alert on from what it read sends this alert
        if not Bill.objects.filter(pk=bill.pk, last_alert=bill.last_alert).update(last_alert=key):
            continue
        recipients = alert_recipients(bill, also_to)
        if recipients:
            notify_employees(None, recipients, _alert_text(bill, today), bill.get_absolute_url(), icon="receipt-outline")
        sent += 1
    return sent

