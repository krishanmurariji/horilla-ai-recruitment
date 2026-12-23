"""
recruitment/tests/test_ai_settings.py

AI Settings has two parts: the Text AI, used for every request, and the
Document AI, used instead for requests that carry pictures (scanned bills).
Covers the routing in ai_client, the page's save, and its Test buttons.
No AI service is contacted: the provider calls are replaced.
"""

from unittest.mock import patch

import requests
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from employee.models import Employee
from horilla.isolated_testcase import IsolatedTestCase
from recruitment import ai_client
from recruitment.models import AISettings

PASSWORD = "123qwe"


def settings_row(**values):
    row = AISettings.get_solo()
    for name, value in values.items():
        setattr(row, name, value)
    row.save()
    return row


class RoutingTests(IsolatedTestCase):
    def test_same_as_text_sends_pictures_to_the_text_ai(self):
        row = settings_row(provider="openai", openai_model="gpt-4o", vision_provider="same")
        self.assertEqual(row.route(for_images=True), ("openai", "gpt-4o"))
        self.assertEqual(row.route(), ("openai", "gpt-4o"))

    def test_a_separate_document_ai_only_takes_pictures(self):
        row = settings_row(provider="ollama", ollama_model="llama3.2:3b", vision_provider="openai", vision_openai_model="gpt-4o-mini")
        self.assertEqual(row.route(), ("ollama", "llama3.2:3b"))
        self.assertEqual(row.route(for_images=True), ("openai", "gpt-4o-mini"))
        row = settings_row(provider="openai", vision_provider="ollama", vision_ollama_model="llava")
        self.assertEqual(row.route(for_images=True), ("ollama", "llava"))
        self.assertTrue(row.uses_openai and row.uses_ollama)

    def test_chat_picks_the_provider_and_model_by_whether_there_are_pictures(self):
        settings_row(provider="ollama", ollama_model="llama3.2:3b", vision_provider="openai",
                     vision_openai_model="gpt-4o-mini", openai_api_key="sk-test")
        with patch.object(ai_client, "_call_ollama", return_value="text reply") as ollama, \
                patch.object(ai_client, "_call_openai", return_value="picture reply") as openai:
            self.assertEqual(ai_client.chat("hello"), "text reply")
            self.assertEqual(ai_client.chat("read this", images=[b"\x89PNG\r\n\x1a\nxx"]), "picture reply")
        self.assertEqual(ollama.call_args.kwargs["model"], "llama3.2:3b")
        self.assertEqual(openai.call_args.kwargs["model"], "gpt-4o-mini")
        self.assertEqual(ai_client.current_model_name(), "llama3.2:3b")
        self.assertEqual(ai_client.current_model_name(for_images=True), "gpt-4o-mini")

    def test_a_document_ai_on_openai_without_a_key_says_so(self):
        settings_row(provider="ollama", vision_provider="openai", openai_api_key="")
        with patch.object(ai_client, "_call_ollama", return_value="fine"):
            self.assertEqual(ai_client.chat("text still works"), "fine")
        with self.assertRaises(ai_client.AIProviderError):
            ai_client.chat("picture", images=[b"x"])


class ConnectionTestTests(IsolatedTestCase):
    def test_text_test_reports_the_model(self):
        row = settings_row(provider="ollama", ollama_model="llama3.2:3b")
        with patch.object(ai_client, "_call_ollama", return_value="OK") as call:
            self.assertEqual(ai_client.test_connection(row), (True, "llama3.2:3b answered."))
        self.assertEqual(call.call_args.kwargs["timeout"], ai_client.TEST_TIMEOUT)

    def test_picture_test_needs_the_number_read_back(self):
        row = settings_row(provider="ollama", vision_provider="ollama", vision_ollama_model="llava")
        with patch.object(ai_client, "_call_ollama", return_value="47") as call:
            ok, _message = ai_client.test_connection(row, for_images=True)
        self.assertTrue(ok)
        self.assertEqual(len(call.call_args.kwargs["images"]), 1)
        with patch.object(ai_client, "_call_ollama", return_value="I see a white box"):
            ok, message = ai_client.test_connection(row, for_images=True)
        self.assertFalse(ok)
        self.assertIn("could not read the picture", message)

    def test_a_model_that_refuses_pictures_is_named(self):
        row = settings_row(provider="openai", openai_model="gpt-3.5-turbo", openai_api_key="sk-test")
        response = requests.Response()
        response.status_code = 400
        error = ai_client.AIProviderError("bad request")
        error.__cause__ = requests.HTTPError(response=response)
        with patch.object(ai_client, "_call_openai", side_effect=error):
            ok, message = ai_client.test_connection(row, for_images=True)
        self.assertFalse(ok)
        self.assertIn("gpt-3.5-turbo could not take the picture", message)

    def test_openai_without_a_key_is_not_called(self):
        row = settings_row(provider="openai", openai_api_key="")
        with patch.object(ai_client, "_call_openai") as call:
            self.assertEqual(ai_client.test_connection(row), (False, "Add the OpenAI API key first."))
        call.assert_not_called()


class PageTests(IsolatedTestCase):
    def setUp(self):
        employee = Employee.objects.create(employee_first_name="Admin", email="ai-admin@gmail.com", phone="9999999999")
        self.user = employee.employee_user_id
        self.user.is_new_employee = False  # else every page sends them to change their password
        self.user.set_password(PASSWORD)
        self.user.save()
        self.client = Client()
        self.client.login(username=self.user.username, password=PASSWORD)

    def grant(self):
        self.user.user_permissions.add(Permission.objects.get(codename="change_aisettings"))

    def post_data(self, **values):
        data = {
            "provider": "ollama", "openai_api_key": "", "openai_model": "gpt-4o-mini",
            "ollama_base_url": "http://localhost:11434", "ollama_model": "llama3.2:3b",
            "vision_provider": "openai", "vision_openai_model": "gpt-4o", "vision_ollama_model": "llama3.2-vision",
        }
        data.update(values)
        return data

    def test_saving_keeps_the_key_and_stores_the_document_ai(self):
        self.grant()
        settings_row(openai_api_key="sk-saved")
        response = self.client.post(reverse("ai-settings"), self.post_data())
        self.assertEqual(response.status_code, 200)
        row = AISettings.get_solo()
        self.assertEqual((row.provider, row.vision_provider, row.vision_openai_model, row.openai_api_key),
                         ("ollama", "openai", "gpt-4o", "sk-saved"))
        self.assertContains(response, "Document AI")

    def test_the_test_button_tries_the_typed_settings_without_saving(self):
        self.grant()
        settings_row(provider="openai", openai_api_key="sk-saved")
        with patch.object(ai_client, "test_connection", return_value=(True, "gpt-4o answered.")) as tested:
            response = self.client.post(reverse("ai-settings-test"), self.post_data(which="document"))
        self.assertContains(response, "gpt-4o answered.")
        tried, = tested.call_args.args
        self.assertEqual((tried.vision_provider, tried.openai_api_key), ("openai", "sk-saved"))
        self.assertTrue(tested.call_args.kwargs["for_images"])
        self.assertEqual(AISettings.get_solo().provider, "openai")  # nothing saved

    def test_both_need_the_permission(self):
        with patch.object(ai_client, "test_connection") as tested:
            self.client.post(reverse("ai-settings-test"), self.post_data())
        tested.assert_not_called()
        self.client.post(reverse("ai-settings"), self.post_data(provider="openai"))
        self.assertNotEqual(AISettings.get_solo().provider, "openai")


class ShortTestMessageTests(IsolatedTestCase):
    def test_an_unreachable_server_gets_a_short_message(self):
        row = settings_row(provider="ollama")
        error = ai_client.AIProviderError("refused")
        error.__cause__ = requests.ConnectionError("refused")
        with patch.object(ai_client, "_call_ollama", side_effect=error):
            self.assertEqual(ai_client.test_connection(row), (False, "Could not reach the Ollama server."))
