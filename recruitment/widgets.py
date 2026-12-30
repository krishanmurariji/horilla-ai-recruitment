"""
widgets.py

This page is used to write custom form widget or override some functionalities.

"""

from django import forms
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from horilla import settings

# your your widgets


class RecruitmentAjaxWidget(forms.Widget):
    """
    This widget class is used to load the ajax script for the recruitment,
    the job position and to the stage.
    """

    def render(self, name, value, attrs=None, renderer=None):
        # Exclude the label from the rendered HTML
        rendered_script = f'<link href="/{settings.STATIC_URL}recruitment/widget/recruitment_widget_style.css">\
            </link><script src="/{settings.STATIC_URL}recruitment/widget/recruitmentAjax.js"></script>'

        additional_script = f"""
        <script id="{name}Script">
            $(document).ready(function () {{
                $("[for='id_{name}']").remove()
                $("#{name}Script").remove()
            }});
        </script>
        """
        attrs = attrs or {}
        attrs["required"] = False
        # Both strings are built entirely from settings.STATIC_URL and the
        # widget's own field name (a Python identifier chosen in the
        # form's own source, never user input) - no request-supplied data
        # flows into this markup.
        return mark_safe(rendered_script + additional_script)  # nosec B703 B308


class LinkedInPostWidget(forms.Textarea):
    """
    The LinkedIn post of a job opening, next to a preview of how it will look on LinkedIn, with a button
    that drafts it from what is typed in the form (views/linkedin.py: linkedin_post_draft).
    """

    def render(self, name, value, attrs=None, renderer=None):
        from horilla.horilla_middlewares import _thread_locals

        request = getattr(_thread_locals, "request", None)
        return render_to_string(
            "recruitment/linkedin_post_widget.html",
            {
                "textarea": super().render(name, value, attrs, renderer),
                "host": request.get_host() if request else "",
            },
        )

    def value_from_datadict(self, data, files, name):
        value = super().value_from_datadict(data, files, name)
        # browsers send line breaks as two characters, which would count twice towards the limit
        return value.replace("\r\n", "\n") if isinstance(value, str) else value
