"""
recruitment/ai_client.py

Single point where every AI feature (email intake, resume autofill, AI
scoring, job description/skill generation, history summaries) sends a chat
prompt to whichever LLM provider is configured via Settings > Integrations
> AI Settings (recruitment.models.AISettings). Nothing outside this module
should branch on provider - callers only ever call chat() and get back the
model's raw text reply, exactly as before this module existed.
"""

import base64

import requests
from django.conf import settings
from django.utils.translation import gettext as _

from recruitment.models import AISettings

OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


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
                    "in AI Settings."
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


def current_model_name() -> str:
    """
    The model name currently in effect, for display/audit purposes only
    (e.g. CandidateAIScore.model_used, CandidateHistorySummary.model_used)
    - never used to decide how to call the provider, that's chat()'s job.
    """
    ai_settings = _active_settings()
    if ai_settings and ai_settings.provider == "openai":
        return ai_settings.openai_model or DEFAULT_OPENAI_MODEL
    if ai_settings and ai_settings.ollama_model:
        return ai_settings.ollama_model
    return settings.OLLAMA_INTAKE_MODEL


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
    scanned PDF page). A text-only model either ignores them or refuses: the
    provider's answer decides, the caller only sees AIProviderError.
    """
    ai_settings = _active_settings()
    provider = ai_settings.provider if ai_settings else "ollama"

    if provider == "openai":
        if not ai_settings or not ai_settings.openai_api_key:
            raise AIProviderError(
                "OpenAI is selected in AI Settings but no API key is configured."
            )
        return _call_openai(
            prompt,
            ai_settings,
            json_mode=json_mode,
            json_schema=json_schema,
            temperature=temperature,
            images=images,
        )
    return _call_ollama(
        prompt,
        ai_settings,
        json_mode=json_mode,
        json_schema=json_schema,
        temperature=temperature,
        images=images,
    )


def _image_type(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


def _call_ollama(prompt, ai_settings, *, json_mode, json_schema, temperature, images=None):
    base_url = (ai_settings.ollama_base_url if ai_settings else "") or settings.OLLAMA_BASE_URL
    model = (ai_settings.ollama_model if ai_settings else "") or settings.OLLAMA_INTAKE_MODEL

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
            timeout=settings.OLLAMA_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()["message"]["content"]
    except (requests.RequestException, KeyError, ValueError) as exc:
        raise AIProviderError(str(exc)) from exc


def _call_openai(prompt, ai_settings, *, json_mode, json_schema, temperature, images=None):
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
        "model": ai_settings.openai_model or DEFAULT_OPENAI_MODEL,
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
            timeout=settings.OLLAMA_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    except (requests.RequestException, KeyError, IndexError, ValueError) as exc:
        raise AIProviderError(str(exc)) from exc
