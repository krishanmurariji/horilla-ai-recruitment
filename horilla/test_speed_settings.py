"""
horilla/test_speed_settings.py

The settings in horilla/settings/base.py that make pages and tests faster:
template files are parsed once and kept in memory, while a template edited in
the database is still used at once; and the test run alone uses a quick
password hasher and does not list the static files.
"""

import ast
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.template.loader import get_template, render_to_string
from django.test import SimpleTestCase

from horilla.isolated_testcase import IsolatedTestCase
from horilla_dbtemplate.models import Template

BASE_DIR = Path(settings.BASE_DIR)

PAGE = "vertex/mail/letterhead.html"  # {% extends %} PARENT
PARENT = "mail/letterhead_base.html"
OPTION = "horilla_widgets/select_option.html"  # {% include %}s PART
PART = "horilla_widgets/attr.html"


class DatabaseTemplateTests(IsolatedTestCase):
    """A database template wins over a file that is already in memory."""

    def save_in_database(self, name, content):
        template = Template.objects.filter(name=name).first() or Template(name=name)
        template.content = content
        with self.captureOnCommitCallbacks(execute=True):
            # there is no request here to take the editor's name from
            template.save(skip_validation=True)
        return template

    def assert_edits_show_at_once(self, page, edited):
        from_files = render_to_string(page)
        self.save_in_database(edited, "first text")
        self.assertIn("first text", render_to_string(page))
        template = self.save_in_database(edited, "second text")
        self.assertIn("second text", render_to_string(page))
        template.delete()
        self.assertEqual(render_to_string(page), from_files)

    def test_the_page_itself(self):
        self.assert_edits_show_at_once(PAGE, edited=PAGE)

    def test_a_page_that_extends_it(self):
        self.assert_edits_show_at_once(PAGE, edited=PARENT)

    def test_a_page_that_includes_it(self):
        self.assert_edits_show_at_once(OPTION, edited=PART)

    def test_a_database_template_can_extend_the_file_it_replaces(self):
        render_to_string(PAGE)
        self.save_in_database(
            PARENT,
            f'{{% extends "{PARENT}" %}}{{% block title %}}New title{{% endblock %}}',
        )
        page = render_to_string(PAGE, {"content": "Hello"})
        self.assertIn("<title>New title</title>", page)
        self.assertIn("Hello", page)


class TemplateFileTests(IsolatedTestCase):
    def test_a_file_is_parsed_once(self):
        self.assertIs(get_template(PAGE).template, get_template(PAGE).template)

    def test_no_template_tag_keeps_state_on_its_node(self):
        """
        A parsed template is shared by every request, so what a tag's render()
        stores on self would show up in somebody else's page.
        """
        found = [
            f"{path.relative_to(BASE_DIR)}:{node.lineno}"
            for path in BASE_DIR.glob("*/templatetags/*.py")
            for method in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(method, ast.FunctionDef) and method.name == "render"
            for node in ast.walk(method)
            if isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store)
            and getattr(node.value, "id", None) == "self"
        ]
        self.assertEqual(found, [])


class SettingsPerCommandTests(SimpleTestCase):
    """base.py run again, as each command would load it."""

    def settings_for(self, *argv):
        with patch.object(sys, "argv", list(argv)), patch.dict(os.environ):
            return runpy.run_path(str(BASE_DIR / "horilla" / "settings" / "base.py"))

    def test_only_a_test_run_changes_password_hashing(self):
        self.assertEqual(
            self.settings_for("manage.py", "test", "vertex")["PASSWORD_HASHERS"],
            ["django.contrib.auth.hashers.MD5PasswordHasher"],
        )
        for argv in (
            ["gunicorn", "horilla.asgi:application"],
            ["manage.py", "runserver"],
            ["manage.py", "changepassword", "test"],
            ["manage.py", "createhorillauser", "--username", "test"],
        ):
            with self.subTest(" ".join(argv)):
                values = self.settings_for(*argv)
                self.assertNotIn("PASSWORD_HASHERS", values)
                self.assertNotIn("WHITENOISE_AUTOREFRESH", values)

    def test_only_runserver_reads_template_files_for_every_page(self):
        def loaders(*argv):
            return self.settings_for(*argv)["TEMPLATES"][0]["OPTIONS"]["loaders"]

        database, *files = loaders("manage.py", "runserver")
        self.assertEqual(database, "horilla_dbtemplate.loaders.Loader")
        self.assertEqual(len(files), 3)
        cached = [database, ("django.template.loaders.cached.Loader", files)]
        self.assertEqual(loaders("gunicorn", "horilla.asgi:application"), cached)
        self.assertEqual(loaders("manage.py", "test"), cached)
