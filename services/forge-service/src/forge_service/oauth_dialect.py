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
from ai_council_shared.forge_providers import forge_provider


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
    #: Where the person finds the application's current secret when the token endpoint
    #: refuses the client (``invalid_client``) — said in the forge's own menu words.
    client_refused_hint: str = ""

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


async def post_token_request(
    http: httpx.AsyncClient,
    dialect: OAuthDialect,
    app: AppCredentials,
    form: dict[str, str],
) -> httpx.Response:
    """POST ``form`` (``grant_type`` and its fields) to the token endpoint, as ``dialect`` says.

    ``QUERY`` puts every field in the query string, the shape of every example Atlassian
    gives for Data Center; whether it also accepts them in the body was not measured.
    """
    url = dialect.token_url(app.instance_url)
    pair = {"client_id": app.client_id, "client_secret": app.client_secret}
    if dialect.client_auth is ClientAuth.FORM:
        return await http.post(url, data={**form, **pair})
    if dialect.client_auth is ClientAuth.BASIC:
        return await http.post(url, data=dict(form), auth=(app.client_id, app.client_secret))
    return await http.post(url, params={**pair, **form})


@dataclass(frozen=True, slots=True)
class TokenExchange:
    """A token endpoint's answer, parsed: the pair, its expiry and the scopes granted."""

    access_token: str
    refresh_token: str
    expires_at: datetime
    scopes: list[str]


def parse_token_response(payload: object) -> TokenExchange:
    """Validate and extract the fields of an OAuth token response.

    ``object``, not ``Any``: the payload is external JSON of unknown shape. The scopes
    arrive as one space-separated string — GitLab's ``scope``, Bitbucket's ``scope`` (it
    was ``scopes`` before 2026-05) — and a comma is read as a separator too.
    """
    if not isinstance(payload, dict):
        msg = f"malformed token response (not a dict): {payload!r}"
        raise RuntimeError(msg)
    try:
        access = str(payload["access_token"])
        refresh = str(payload["refresh_token"])
        expires_in = int(payload["expires_in"])
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"malformed token response: {payload!r}"
        raise RuntimeError(msg) from exc
    scope_raw = str(payload.get("scope") or payload.get("scopes") or "")
    return TokenExchange(
        access_token=access,
        refresh_token=refresh,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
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
