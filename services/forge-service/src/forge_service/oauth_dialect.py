"""How one forge spells the OAuth 2.0 authorization-code flow (ADR-024, ADR-213).

GitLab, Bitbucket Cloud and Bitbucket Data Center all run the same flow — authorize,
exchange a code, refresh a rotating token — and differ in exactly four places, each a
field of :class:`OAuthDialect`:

* where the endpoints are, relative to the instance (``/oauth/token`` vs
  ``/site/oauth2/access_token`` vs ``/rest/oauth2/latest/token``);
* how the client proves itself at the token endpoint (:class:`ClientAuth`);
* whether PKCE is sent;
* whether a ``scope`` parameter is sent at all — Bitbucket Cloud fixes the scopes on the
  consumer and fails a request that names one it lacks.

What this does NOT do: decide whether a token response means "reconnect" — that is the
caller's, because the same HTTP 400 is a dead refresh token on one road and a bad code on
the other. Nor does it own an HTTP client; the caller passes one in.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import httpx
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.forge_providers import forge_provider

from forge_service.connection_diagnostics import ForgeConnectionError, connection_reason, private_forge_request
from forge_service.forge_http import Endpoint, ForgeHTTP, connection_client


class ClientAuth(StrEnum):
    """Where ``client_id`` / ``client_secret`` go on a token-endpoint request."""

    #: In the form body (RFC 6749 §2.3.1's second option) — GitLab.
    FORM = "form"
    #: HTTP Basic — Bitbucket Cloud.
    BASIC = "basic"
    #: In the query string — Bitbucket Data Center, as Atlassian documents it.
    QUERY = "query"


@dataclass(frozen=True, slots=True)
class OAuthDialect:
    """One forge's endpoints and choices for the authorization-code flow."""

    provider: str
    authorize_path: str
    token_path: str
    client_auth: ClientAuth
    pkce: bool
    #: The scopes requested on the authorize redirect; ``""`` sends no ``scope`` at all.
    scope: str
    #: ``""`` when the forge offers no revocation endpoint.
    revoke_path: str = ""

    @property
    def display_name(self) -> str:
        return forge_provider(self.provider).display_name

    def authorize_url(self, instance_url: str) -> str:
        return _join(instance_url, self.authorize_path)

    def token_url(self, instance_url: str) -> str:
        return _join(instance_url, self.token_path)

    def revoke_url(self, instance_url: str) -> str:
        return _join(instance_url, self.revoke_path) if self.revoke_path else ""


@dataclass(frozen=True, slots=True)
class AppCredentials:
    """An OAuth application as one user registered it: the pair and the instance that issued it."""

    client_id: str
    client_secret: str
    instance_url: str
    revision: str = ""


async def post_token_request(
    http: ForgeHTTP | httpx.AsyncClient,
    dialect: OAuthDialect,
    app: AppCredentials,
    form: dict[str, str],
) -> httpx.Response:
    """POST ``form`` (``grant_type`` and its fields) to the token endpoint, as ``dialect`` says.

    ``QUERY`` puts every field in the query string, the shape of every example Atlassian
    gives for Data Center; whether it also accepts them in the body was not measured.
    """
    url = dialect.token_url(app.instance_url)
    target = Endpoint(app.instance_url, "POST", (dialect.token_path,))
    try:
        with private_forge_request():
            async with connection_client(http, target) as client:
                pair = {"client_id": app.client_id, "client_secret": app.client_secret}
                if dialect.client_auth is ClientAuth.FORM:
                    return await client.post(url, data={**form, **pair})
                if dialect.client_auth is ClientAuth.BASIC:
                    return await client.post(url, data=dict(form), auth=(app.client_id, app.client_secret))
                return await client.post(url, params={**pair, **form})
    except httpx.HTTPError as error:
        raise ForgeConnectionError(connection_reason(error)) from None


@dataclass(frozen=True, slots=True)
class TokenExchange:
    """A token endpoint's answer, parsed: the pair, its expiry and the scopes granted."""

    access_token: str
    refresh_token: str
    expires_at: datetime
    scopes: list[str]


def token_exchange(response: httpx.Response) -> TokenExchange:
    try:
        payload: object = response.json()
    except ValueError:
        raise ForgeConnectionError(ForgeFailure.TOKEN_RESPONSE, status_code=response.status_code) from None
    return parse_token_response(payload)


def parse_token_response(payload: object) -> TokenExchange:
    """Validate and extract the fields of an OAuth token response.

    ``object``, not ``Any``: the payload is external JSON of unknown shape. The scopes
    arrive as one space-separated string — GitLab's ``scope``, Bitbucket's ``scope`` (it
    was ``scopes`` before 2026-05) — and a comma is read as a separator too.
    """
    try:
        if not isinstance(payload, dict):
            raise TypeError
        access, refresh = payload["access_token"], payload["refresh_token"]
        if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
            raise TypeError
        expires_at = datetime.now(UTC) + timedelta(seconds=int(payload["expires_in"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ForgeConnectionError(ForgeFailure.TOKEN_RESPONSE) from None
    scope_raw = str(payload.get("scope") or payload.get("scopes") or "")
    return TokenExchange(
        access_token=access,
        refresh_token=refresh,
        expires_at=expires_at,
        scopes=[s for s in scope_raw.replace(",", " ").split(" ") if s],
    )


def _join(instance_url: str, path: str) -> str:
    return f"{instance_url.rstrip('/')}{path}"


__all__ = [
    "AppCredentials",
    "ClientAuth",
    "OAuthDialect",
    "TokenExchange",
    "parse_token_response",
    "post_token_request",
]
