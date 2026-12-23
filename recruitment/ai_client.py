"""
recruitment/ai_client.py

Single point where every AI feature (email intake, resume autofill, AI
scoring, job description/skill generation, history summaries) sends a chat
prompt to whichever LLM provider is configured via Settings > Integrations
> AI Settings (recruitment.models.AISettings). Nothing outside this module
should branch on provider - callers only ever call chat() and get back the
model's raw text reply, exactly as before this module existed.

There are two settings: the Text AI, used for every request, and the
Document AI, used instead for requests that carry pictures (a scanned or
photographed bill). By default the Document AI is "same as Text AI".
"""

import base64

import requests
from django.conf import settings
from django.utils.translation import gettext as _

from recruitment.models import AISettings

OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
TEST_TIMEOUT = 60  # seconds; the Test buttons wait for this at most


class AIProviderError(Exception):
    """Raised when the configured AI provider is unreachable, misconfigured,
    or returns a response that can't be read."""


def plain_error(exc: BaseException) -> str:
    """
    Why an AI request failed, in words for the people using the app, to
    show in place of the technical error (which can carry the AI server's
    address and belongs in the log). Looks through the chain of causes, so
    a feature's own error raised `from` the provider's error works too.
    """
    chain, seen = [], set()
    err = exc
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        chain.append(err)
        err = err.__cause__ or err.__context__
    for err in chain:
        if isinstance(err, requests.Timeout):
            return _(
                "The AI service took too long to answer. Please try again in a "
                "few minutes."
            )
        if isinstance(err, requests.ConnectionError):
            return _(
                "The AI service could not be reached. Please try again in a few "
                "minutes."
            )
        if isinstance(err, requests.HTTPError):
            status = getattr(err.response, "status_code", None)
            if status in (401, 403):
                return _(
                    "The AI service turned the request down. Check the API key "
                    "in AI Models."
                )
            if status == 429:
                return _(
                    "The AI service is busy or over its usage limit. Please try "
                    "again later."
                )
            return _(
                "The AI service ran into a problem. Please try again in a few "
                "minutes."
            )
    for err in chain:
        # Raised here on purpose, already in plain words (no API key set).
        if isinstance(err, AIProviderError) and err.__cause__ is None:
            return str(err)
    return _(
        "The AI service sent back an answer that could not be used. Please try "
        "again."
    )


def _active_settings():
    # Deliberately .first() not get_solo() - a fresh install with no one
    # having ever opened the AI Settings page yet should keep working off
    # the OLLAMA_* Django settings below, not silently create a DB row as
    # a side effect of every AI call.
    return AISettings.objects.first()


def _route(ai_settings, for_images=False):
    """(provider, model) for one request; Django settings when nobody has saved AI Settings yet."""
    if ai_settings is None:
        return "ollama", settings.OLLAMA_INTAKE_MODEL
    provider, model = ai_settings.route(for_images)
    if provider == "ollama" and not model:
        model = settings.OLLAMA_INTAKE_MODEL
    return provider, model


def current_model_name(for_images: bool = False) -> str:
    """
    The model name currently in effect, for display/audit purposes only
    (e.g. CandidateAIScore.model_used, CandidateHistorySummary.model_used)
    - never used to decide how to call the provider, that's chat()'s job.
    """
    return _route(_active_settings(), for_images)[1]


def run_time_limit(ai_calls: int = 1) -> int:
    """
    The longest, in seconds, a background job that makes `ai_calls` chat()
    calls one after another can run: each call gives up after OLLAMA_TIMEOUT
    (both providers), plus a minute for the work around them.

    A candidate's AI job claims its "running" lock (recruitment.run_lock) for
    this long. The job frees the lock itself when it ends, but a job killed by
    a restart or redeploy never does, and the lock (in the database, so it
    outlives the process) would otherwise mark the candidate as busy for
    good: the panel stuck on "Analyzing...", polling, refusing a new run.
    """
    return ai_calls * settings.OLLAMA_TIMEOUT + 60


def _strict_json_schema(schema):
    """
    OpenAI's structured-output mode ("strict" json_schema) requires every
    object node to set additionalProperties: false. Ollama's schema-
    constrained decoding has no such requirement, so the schemas callers
    already define (e.g. resume_ai_fill._RESPONSE_SCHEMA) don't set it.
    Recursively add it here rather than making every caller's schema
    provider-aware.
    """
    if isinstance(schema, dict):
        schema = dict(schema)
        if schema.get("type") == "object":
            schema.setdefault("additionalProperties", False)
            if "properties" in schema:
                schema["properties"] = {
                    key: _strict_json_schema(value)
                    for key, value in schema["properties"].items()
                }
        if "items" in schema:
            schema["items"] = _strict_json_schema(schema["items"])
        return schema
    return schema


def chat(
    prompt: str,
    *,
    json_mode: bool = False,
    json_schema: dict | None = None,
    temperature: float | None = None,
    images: list | None = None,
) -> str:
    """
    Sends one prompt to the configured provider and returns the raw text of
    the reply. Callers own parsing/validating that text (usually
    json.loads + their own shape checks) - this only handles transport.

    json_schema, if given, constrains the reply to that exact JSON shape
    (used where malformed nested JSON has been observed from small local
    models - see resume_ai_fill._RESPONSE_SCHEMA). json_mode alone just
    asks for "valid JSON, any shape". temperature=None leaves whichever
    provider's own default sampling behavior in place.

    images, if given, is a list of PNG / JPEG file contents (bytes) sent with
    the prompt, for a model that can read pictures (a photographed bill, a
    scanned PDF page). Such a request goes to the Document AI. A text-only
    model either ignores them or refuses: the provider's answer decides, the
    caller only sees AIProviderError.
    """
    ai_settings = _active_settings()
    provider, model = _route(ai_settings, for_images=bool(images))

    if provider == "openai":
        if not ai_settings or not ai_settings.openai_api_key:
            raise AIProviderError(
                "OpenAI is selected in AI Models but no API key is configured."
            )
        return _call_openai(
            prompt,
            ai_settings,
            model=model,
            json_mode=json_mode,
            json_schema=json_schema,
            temperature=temperature,
            images=images,
        )
    return _call_ollama(
        prompt,
        ai_settings,
        model=model,
        json_mode=json_mode,
        json_schema=json_schema,
        temperature=temperature,
        images=images,
    )


def _image_type(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


def _call_ollama(prompt, ai_settings, *, model, json_mode, json_schema, temperature, images=None, timeout=None):
    base_url = (ai_settings.ollama_base_url if ai_settings else "") or settings.OLLAMA_BASE_URL

    message = {"role": "user", "content": prompt}
    if images:
        message["images"] = [base64.b64encode(image).decode("ascii") for image in images]
    payload = {
        "model": model,
        "messages": [message],
        "stream": False,
    }
    if json_schema is not None:
        payload["format"] = json_schema
    elif json_mode:
        payload["format"] = "json"
    if temperature is not None:
        payload["options"] = {"temperature": temperature}

    try:
        response = requests.post(
            f"{base_url}/api/chat",
            json=payload,
            timeout=timeout or settings.OLLAMA_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()["message"]["content"]
    except (requests.RequestException, KeyError, ValueError) as exc:
        raise AIProviderError(str(exc)) from exc


def _call_openai(prompt, ai_settings, *, model, json_mode, json_schema, temperature, images=None, timeout=None):
    content = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{_image_type(image)};base64,{base64.b64encode(image).decode('ascii')}"
                },
            }
            for image in images
        ]
    payload = {
        "model": model or DEFAULT_OPENAI_MODEL,
        "messages": [{"role": "user", "content": content}],
    }
    if json_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "strict": True,
                "schema": _strict_json_schema(json_schema),
            },
        }
    elif json_mode:
        payload["response_format"] = {"type": "json_object"}
    if temperature is not None:
        payload["temperature"] = temperature

    try:
        response = requests.post(
            OPENAI_CHAT_URL,
            headers={
                "Authorization": f"Bearer {ai_settings.openai_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout or settings.OLLAMA_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    except (requests.RequestException, KeyError, IndexError, ValueError) as exc:
        raise AIProviderError(str(exc)) from exc


def _test_picture() -> bytes:
    """A small PNG with the number 47 written on it, for the Document AI test."""
    import io

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (320, 160), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=96)
    except TypeError:  # Pillow before 10.1 has no sized default font
        font = ImageFont.load_default()
    draw.text((90, 20), "47", fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_connection(ai_settings, for_images: bool = False) -> tuple[bool, str]:
    """
    Tries the Text AI (or, with for_images, the Document AI) of the given,
    possibly unsaved, settings with one tiny request. Returns (worked, message
    in plain words). Used by the Test buttons on the AI Settings page.
    """
    provider, model = _route(ai_settings, for_images)
    if provider == "openai" and not ai_settings.openai_api_key:
        return False, _("Add the OpenAI API key first.")
    call = _call_openai if provider == "openai" else _call_ollama
    try:
        if for_images:
            reply = call(
                "What number is written in this picture? Reply with the digits only.",
                ai_settings, model=model, json_mode=False, json_schema=None, temperature=0,
                images=[_test_picture()], timeout=TEST_TIMEOUT,
            )
        else:
            reply = call(
                "Reply with the single word OK.",
                ai_settings, model=model, json_mode=False, json_schema=None, temperature=0,
                timeout=TEST_TIMEOUT,
            )
    except AIProviderError as error:
        cause = error.__cause__
        if isinstance(cause, requests.Timeout):
            return False, _("No answer within %(seconds)s seconds.") % {"seconds": TEST_TIMEOUT}
        if isinstance(cause, requests.ConnectionError):
            return False, _("Could not reach OpenAI.") if provider == "openai" else _("Could not reach the Ollama server.")
        status = getattr(getattr(cause, "response", None), "status_code", None)
        if for_images and status in (400, 404, 422, 500):
            return False, _("%(model)s could not take the picture. Pick a model that can read images.") % {"model": model}
        if status == 404 and provider == "ollama":
            return False, _("%(model)s is not on the Ollama server. Pull it there first.") % {"model": model}
        return False, plain_error(error)
    if for_images and "47" not in (reply or ""):
        return False, _("%(model)s answered but could not read the picture. Pick a model that can read images.") % {"model": model}
    return True, _("%(model)s answered.") % {"model": model}
