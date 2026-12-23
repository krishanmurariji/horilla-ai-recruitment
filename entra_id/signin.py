"""
entra_id/signin.py

Sign in with Microsoft: the standard web sign-in (OpenID Connect authorization code flow with PKCE).

HRMS sends the browser to Microsoft with a one-time state, nonce and PKCE challenge kept in the session;
Microsoft sends it back with a code; HRMS swaps the code for an ID token and checks the token's signature
(Microsoft's published keys), issuer (this tenant), audience (this application), expiry and nonce before
trusting anything in it. The person is then found by their Microsoft user ID (linked by the sync) or,
failing that, by a Work Email equal to their Microsoft sign-in name. No account is ever created here.
"""

import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import urlencode

import jwt
import requests
from django.utils.translation import gettext as _

from entra_id import graph
from entra_id.models import EntraUserLink

logger = logging.getLogger(__name__)

SESSION_KEY = "entra_signin"
MAX_AGE = 600  # seconds a started sign-in stays valid
SCOPE = "openid profile email"
_jwks_clients = {}


class SignInError(Exception):
    """Why a Microsoft sign-in was refused, as a sentence for the login page."""


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def authorize_url(config, request, redirect_uri, next_url="/"):
    """Start a sign-in: remember state, nonce and PKCE verifier in the session; return Microsoft's URL."""
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    request.session[SESSION_KEY] = {
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "next": next_url,
        "started": int(time.time()),
    }
    query = urlencode(
        {
            "client_id": config.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    return f"{graph.LOGIN}/{config.tenant_id}/oauth2/v2.0/authorize?{query}"


def _pending(request, state):
    pending = request.session.pop(SESSION_KEY, None)
    if not pending or not state or not secrets.compare_digest(str(pending.get("state", "")), str(state)):
        raise SignInError(_("This Microsoft sign-in has expired or was not started here. Please try again."))
    if int(time.time()) - int(pending.get("started", 0)) > MAX_AGE:
        raise SignInError(_("This Microsoft sign-in took too long. Please try again."))
    return pending


def _jwks(tenant_id):
    client = _jwks_clients.get(tenant_id)
    if client is None:
        client = jwt.PyJWKClient(
            f"{graph.LOGIN}/{tenant_id}/discovery/v2.0/keys", cache_keys=True, lifespan=86400, timeout=10
        )
        _jwks_clients[tenant_id] = client
    return client


def validate_id_token(config, id_token, nonce):
    try:
        key = _jwks(config.tenant_id).get_signing_key_from_jwt(id_token).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=config.client_id,
            issuer=f"{graph.LOGIN}/{config.tenant_id}/v2.0",
            options={"require": ["exp", "iat", "aud", "iss"]},
            leeway=120,
        )
    except jwt.PyJWTError as error:
        logger.warning("Microsoft ID token rejected: %s", error)
        raise SignInError(_("Microsoft's answer could not be verified. Please try again.")) from error
    if not secrets.compare_digest(str(claims.get("nonce", "")), str(nonce)):
        raise SignInError(_("Microsoft's answer could not be verified. Please try again."))
    if (claims.get("tid") or "").lower() != config.tenant_id.lower():
        raise SignInError(_("This Microsoft account belongs to another organisation."))
    return claims


def complete(config, request, redirect_uri):
    """Finish a sign-in from Microsoft's redirect; returns (employee, next_url) or raises SignInError."""
    params = request.GET
    if params.get("error"):
        request.session.pop(SESSION_KEY, None)
        if params.get("error") == "access_denied":
            raise SignInError(_("Microsoft sign-in was cancelled."))
        raise SignInError(graph.describe_login_error({"error": params.get("error"), "error_description": params.get("error_description")}))
    pending = _pending(request, params.get("state"))
    code = params.get("code")
    if not code:
        raise SignInError(_("Microsoft did not send a sign-in code. Please try again."))

    try:
        response = graph.request(
            requests.Session(),
            "POST",
            f"{graph.LOGIN}/{config.tenant_id}/oauth2/v2.0/token",
            data={
                "grant_type": "authorization_code",
                "client_id": config.client_id,
                "client_secret": config.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": pending["verifier"],
                "scope": SCOPE,
            },
        )
    except graph.EntraError as error:
        raise SignInError(str(error)) from error
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200 or not payload.get("id_token"):
        raise SignInError(graph.describe_login_error(payload))

    claims = validate_id_token(config, payload["id_token"], pending["nonce"])
    return find_employee(claims), pending.get("next") or "/"


def find_employee(claims):
    """The employee of a verified Microsoft identity: by the sync's link, else by a unique equal Work Email."""
    from employee.models import Employee

    object_id = (claims.get("oid") or "").strip()
    sign_in_name = (claims.get("preferred_username") or claims.get("email") or claims.get("upn") or "").strip().lower()

    link = EntraUserLink.objects.select_related("employee").filter(object_id=object_id).first() if object_id else None
    if link is not None:
        return link.employee

    if sign_in_name:
        matches = list(Employee.objects.entire().filter(employee_work_info__email__iexact=sign_in_name)[:2])
        if len(matches) == 1:
            employee = matches[0]
            if not object_id:
                return employee
            if not EntraUserLink.objects.filter(employee=employee).exists():
                EntraUserLink.objects.create(
                    employee=employee, object_id=object_id, user_principal_name=sign_in_name, mail=sign_in_name
                )
                return employee
            # the employee is linked to a different Microsoft account: do not hand it to this one
    raise SignInError(
        _(
            "Your Microsoft account (%(name)s) is not linked to an employee in HRMS yet. "
            "Please ask HR to run the Microsoft Entra ID sync."
        )
        % {"name": sign_in_name or _("unknown")}
    )
