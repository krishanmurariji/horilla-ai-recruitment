"""
A notification with no page to open (no redirect) is sent like any other.

The WhatsApp receiver of the notify signal required a redirect, so a
notification without one raised in the receiver and failed the request that
sent it: rejecting a helpdesk claim request from an assigned employee answered
500, after the employee had already been taken off the ticket.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model

import whatsapp.views  # noqa: F401  (connects the receiver, as the URL conf does)
from base.models import IntegrationApps
from horilla.isolated_testcase import IsolatedTestCase
from notifications.signals import notify


class NotificationWithoutLinkTests(IsolatedTestCase):
    def setUp(self):
        User = get_user_model()
        self.sender = User.objects.create(username="wa_sender")
        self.recipient = User.objects.create(username="wa_recipient")

    def send(self):
        notify.send(
            self.sender, recipient=self.recipient, verb="Your claim request is rejected"
        )

    def test_it_is_sent(self):
        self.send()
        self.assertEqual(self.recipient.notifications.count(), 1)

    def test_whatsapp_sends_it_without_a_link(self):
        IntegrationApps.objects.create(app_label="whatsapp", is_enabled=True)
        with patch("whatsapp.views.threading.Thread") as thread_cls:
            self.send()
        request, recipient, verb, redirect, icon = thread_cls.call_args.kwargs["args"]
        self.assertEqual(verb, "Your claim request is rejected")
        self.assertIsNone(redirect)
        thread_cls.return_value.start.assert_called_once()
