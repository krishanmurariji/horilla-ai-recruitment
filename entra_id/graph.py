"""
entra_id/graph.py

The few Microsoft calls HRMS makes: an app-only token (client credentials) and the list of users from
Microsoft Graph. Every call has a timeout; "too many requests" / "busy" answers are retried a few times,
waiting as long as Microsoft asks; Microsoft's error codes become a sentence an admin can act on.
"""

import hashlib
import logging
import time

import requests
from django.core.cache import cache
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
TIMEOUT = (10, 60)  # connect, read (seconds)
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRIES = 3
MAX_WAIT = 30  # never sleep longer than this for one retry
MAX_PAGES = 500  # 999 users a page: far beyond any company, only a guard against an endless nextLink loop
USER_FIELDS = "id,displayName,mail,userPrincipalName,otherMails,accountEnabled"

# Microsoft sign-in error codes (AADSTS...) an admin is likely to meet, and what to do about each
AADSTS_HINTS = {
    "7000215": "The client secret is wrong. Copy the secret's Value (not its Secret ID) from Azure.",
    "7000222": "The client secret has expired. Create a new one in Azure and save it here.",
    "700016": "No application with this client ID was found in this directory. Check the client ID and tenant ID.",
    "90002": "No directory with this tenant ID was found. Check the tenant ID.",
    "900023": "The tenant ID is not valid. Copy the Directory (tenant) ID from Azure.",
    "50034": "This Microsoft account does not exist in the directory.",
    "50057": "This Microsoft account is disabled.",
    "50126": "The Microsoft user name or password is wrong.",
    "65001": "Admin consent has not been given for this application.",
    "70011": "The requested permission (scope) is not valid for this application.",
    "50011": "The redirect URI is not registered on the Azure application. Add the one shown in Settings > Microsoft Entra ID.",
    "500113": "No redirect URI is registered on the Azure application. Add the one shown in Settings > Microsoft Entra ID.",
}


class EntraError(Exception):
    """A failure worth showing to an admin as it is (already a readable sentence)."""


def describe_login_error(payload):
    description = (payload or {}).get("error_description") or ""
    for code, hint in AADSTS_HINTS.items():
        if f"AADSTS{code}:" in description or f"AADSTS{code} " in description:
            return f"{_(hint)} (AADSTS{code})"
    first_line = description.split("\r\n")[0].split("\n")[0].strip()
    return first_line or (payload or {}).get("error") or _("Microsoft refused the request.")


def _wait_seconds(response, attempt):
    try:
        return min(MAX_WAIT, max(1, int(response.headers.get("Retry-After", ""))))
    except ValueError:
        return min(MAX_WAIT, 2 ** attempt)


def request(session, method, url, **kwargs):
    """One HTTP call with a timeout, retrying Microsoft's 'too many requests' and 'busy' answers."""
    kwargs.setdefault("timeout", TIMEOUT)
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = session.request(method, url, **kwargs)
        except requests.Timeout as error:
            if attempt == MAX_RETRIES:
                raise EntraError(_("Microsoft did not answer in time. Try again later.")) from error
            time.sleep(min(MAX_WAIT, 2 ** attempt))
            continue
        except requests.RequestException as error:
            raise EntraError(_("Could not reach Microsoft: %(error)s") % {"error": error.__class__.__name__}) from error
        if response.status_code in RETRY_STATUSES and attempt < MAX_RETRIES:
            wait = _wait_seconds(response, attempt)
            logger.warning("Microsoft answered %s for %s; retrying in %ss", response.status_code, url.split("?")[0], wait)
            time.sleep(wait)
            continue
        return response
    return response  # pragma: no cover  (the loop always returns or raises)


def _json(response):
    try:
        return response.json()
    except ValueError:
        return {}


def _token_cache_key(config):
    secret_hash = hashlib.sha256(config.client_secret.encode()).hexdigest()[:16]
    return f"entra_id:app_token:{config.tenant_id}:{config.client_id}:{secret_hash}"


def app_token(config, session=None):
    """An app-only Graph token, cached (shared by every web worker) until shortly before it expires."""
    if not config.is_configured:
        raise EntraError(_("Microsoft Entra ID is not set up: enter the tenant ID, client ID and client secret."))
    key = _token_cache_key(config)
    token = cache.get(key)
    if token:
        return token
    response = request(
        session or requests.Session(),
        "POST",
        f"{LOGIN}/{config.tenant_id}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "scope": "https://graph.microsoft.com/.default",
        },
    )
    payload = _json(response)
    if response.status_code != 200 or "access_token" not in payload:
        raise EntraError(describe_login_error(payload))
    lifetime = int(payload.get("expires_in") or 3600)
    cache.set(key, payload["access_token"], max(60, lifetime - 300))
    return payload["access_token"]


def forget_token(config):
    cache.delete(_token_cache_key(config))


def _graph_error(response):
    error = _json(response).get("error") or {}
    code = error.get("code") or ""
    if response.status_code == 403 or code == "Authorization_RequestDenied":
        return _(
            "The Azure application may not read users. In Azure, add the Microsoft Graph application "
            "permission User.Read.All and click Grant admin consent."
        )
    if response.status_code == 401:
        return _("Microsoft did not accept the token. Check the tenant ID, client ID and secret.")
    message = error.get("message") or response.reason or ""
    return _("Microsoft Graph answered %(status)s: %(message)s") % {"status": response.status_code, "message": message}


def iter_users(config, session=None):
    """Every user of the directory, page by page (999 a page), with only the fields the sync needs."""
    session = session or requests.Session()
    token = app_token(config, session)
    url = f"{GRAPH}/users?$select={USER_FIELDS}&$top=999"
    for _page in range(MAX_PAGES):
        response = request(session, "GET", url, headers={"Authorization": f"Bearer {token}"})
        if response.status_code == 401:
            forget_token(config)  # a cached token Microsoft no longer takes: the next run fetches a new one
        if response.status_code != 200:
            raise EntraError(_graph_error(response))
        payload = _json(response)
        yield from payload.get("value") or []
        url = payload.get("@odata.nextLink")
        if not url:
            return
    raise EntraError(_("Microsoft kept sending more pages of users; the sync was stopped to be safe."))


def test_connection(config):
    """Get a token and read one user; returns how many users the directory has (None if Microsoft won't say)."""
    session = requests.Session()
    forget_token(config)
    token = app_token(config, session)
    headers = {"Authorization": f"Bearer {token}"}
    response = request(session, "GET", f"{GRAPH}/users?$select=id&$top=1", headers=headers)
    if response.status_code != 200:
        raise EntraError(_graph_error(response))
    count = request(session, "GET", f"{GRAPH}/users/$count", headers={**headers, "ConsistencyLevel": "eventual"})
    if count.status_code == 200:
        try:
            return int(count.text.strip().lstrip("\ufeff"))
        except ValueError:
            return None
    return None
