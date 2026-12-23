"""
recruitment/views/ai_settings.py

Settings > Integrations > AI Settings: lets an admin pick which LLM
provider recruitment's AI features use (Ollama, local, or OpenAI, cloud)
and enter the credentials for it. Read by recruitment/ai_client.py at
call time - nothing else should read AISettings directly.
"""

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.html import format_html
from django.views.decorators.http import require_POST
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required, permission_required
from recruitment.forms import AISettingsForm
from recruitment.models import AISettings


# Offered in the Model dropdown; "Other model..." lets an admin type any other name.
OPENAI_MODELS = [
    ("gpt-4o-mini", "gpt-4o-mini (recommended)"),
    ("gpt-4o", "gpt-4o"),
    ("gpt-4.1-mini", "gpt-4.1-mini"),
    ("gpt-4.1", "gpt-4.1"),
]


@login_required
@permission_required("recruitment.change_aisettings")
def ai_settings_view(request):
    """
    Single-row settings form (see AISettings.get_solo) - always edits the
    same instance rather than being a create/list/update trio.
    """
    ai_settings = AISettings.get_solo()
    # Captured before the form ever touches ai_settings - form.save() below
    # mutates ai_settings in place (it's bound as instance=ai_settings), so
    # reading ai_settings.openai_api_key after that point would just be
    # reading back whatever the form already overwrote it with.
    previous_api_key = ai_settings.openai_api_key

    if request.method == "POST":
        form = AISettingsForm(request.POST, instance=ai_settings)
        if form.is_valid():
            instance = form.save(commit=False)
            if not form.cleaned_data.get("openai_api_key") and previous_api_key:
                # Blank submission means "leave it as-is" - the field is a
                # PasswordInput that never echoes the stored key back into
                # the page, so an empty value here is never a deliberate
                # clear, always just an untouched field.
                instance.openai_api_key = previous_api_key
            instance.save()
            messages.success(request, _("AI settings updated successfully."))
            ai_settings = instance
            form = AISettingsForm(instance=ai_settings)
    else:
        form = AISettingsForm(instance=ai_settings)

    return render(
        request,
        "recruitment/ai_settings.html",
        {
            "form": form,
            "has_openai_key": bool(ai_settings.openai_api_key),
            "openai_models": OPENAI_MODELS,
            "openai_model_values": [value for value, _label in OPENAI_MODELS],
        },
    )


@login_required
@permission_required("recruitment.change_aisettings")
@require_POST
def ai_settings_test(request):
    """
    Test button: tries the Text AI or the Document AI with what is typed in the
    form right now (not saved), so a model can be checked before saving.
    """
    from recruitment import ai_client

    for_images = request.POST.get("which") == "document"
    saved = AISettings.get_solo()
    form = AISettingsForm(request.POST, instance=AISettings.objects.get(pk=saved.pk))
    if not form.is_valid():
        ok, message = False, _("Fix the highlighted fields first.")
    else:
        candidate = form.save(commit=False)  # not saved: only tried
        if not candidate.openai_api_key:
            candidate.openai_api_key = saved.openai_api_key
        ok, message = ai_client.test_connection(candidate, for_images=for_images)
    return HttpResponse(format_html(
        '<span class="ez-test ez-test--{}"><ion-icon name="{}"></ion-icon>{}</span>',
        "ok" if ok else "bad",
        "checkmark-circle-outline" if ok else "alert-circle-outline",
        message,
    ))
