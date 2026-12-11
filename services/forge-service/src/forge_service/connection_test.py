"""Dry-run connection tests for forge provider credentials (T1.11.c.iii).

Pure, HTTP-only probes behind the admin "Test connection" button.  Kept
separate from the OAuth flow + token providers because a connection test
is *app-level*: it has no per-user token and no installation, and answers
only "are the configured operator credentials valid / is the instance
reachable?".

GitHub: sign a short-lived App JWT (RS256, ``iss=app_id`` — the same claim
shape :class:`~forge_service.github.provider.GitHubInstallationTokenProvider`
uses) and call ``GET /app``.  A 2xx proves the ``app_id`` + private key are
a valid matching pair with **no installation required**, so the test works
the moment the App is registered — before any org installs it.  This
sidesteps the "no installation yet" edge case that kept T1.11.c.iii
deferred.

A forge a person connects with a credential of their own brings its probe in its
edition (``ForgeEdition.probe``); this module holds the result type they share.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import jwt
from ai_council_shared.outbound_url import Resolver, check_outbound_url

# GitHub caps App JWTs at 10 minutes; 9 leaves room for clock skew — mirrors
# GitHubInstallationTokenProvider._APP_JWT_TTL.
_APP_JWT_TTL = timedelta(minutes=9)


@dataclass(frozen=True, slots=True)
class ConnectionTestResult:
    """Outcome of a provider connection dry-run.

    ``error_message`` is empty when ``ok`` is True; otherwise it carries a
    short operator-readable reason the admin UI renders inline.
    """

    ok: bool
    error_message: str = ""


@dataclass(frozen=True, slots=True)
class GitHubApp:
    """What GitHub says the configured App is — ``GET /app`` (2026-09-28).

    Nobody types these. The App ID and private key a person has are enough for
    GitHub to name the App's slug and the page it lives on, and the install link
    is that page plus ``/installations/new`` — ``https://github.com/apps/<slug>``
    on github.com, ``https://<host>/github-apps/<slug>`` on Enterprise Server.
    Settings → Git Forges used to ask for the slug, a word GitHub's App page does
    not show; the field received the App's client secret, and the install link
    built from it pointed nowhere.
    """

    slug: str
    html_url: str


class GitHubAppRefusedError(RuntimeError):
    """The App could not be read for a reason a person fixes in Settings → Git Forges.

    A ``RuntimeError`` on purpose: the servicer's flow mapping answers it
    FAILED_PRECONDITION with this sentence. A transport failure is NOT this —
    ``httpx.HTTPError`` propagates, so a caller answers it as "GitHub is
    unreachable, try again" rather than "fix your App".
    """


#: GitHub's largest page for ``GET /app/installations``.
INSTALLATION_PAGE_SIZE = 100
#: Pages one read of the installations takes — 1 000 installations, where a deployment's App has a
#: handful. A read that fills every page reports ``complete=False`` rather than stopping silently.
MAX_INSTALLATION_PAGES = 10


@dataclass(frozen=True, slots=True)
class GitHubAppInstallation:
    """One installation of the App, in GitHub's words (``GET /app/installations``, ADR-172)."""

    installation_id: str
    #: The account's login — or, for an enterprise account, which has none, its slug.
    account_login: str
    #: GitHub's word for the account: "User", "Organization" or "Enterprise".
    account_type: str
    #: "all" or "selected".
    repository_selection: str
    #: The installation's settings page on GitHub.
    html_url: str
    #: Epoch seconds; 0 when GitHub named no time.
    installed_at: int
    #: ``suspended_at`` is set: no token can be minted until the account unsuspends the App.
    suspended: bool


@dataclass(frozen=True, slots=True)
class GitHubAppInstallations:
    """What one read found, and whether it is all of it."""

    installations: list[GitHubAppInstallation]
    #: False when every page the read may take came back full — there may be more.
    complete: bool


def _sign_app_jwt(app_id: str, private_key_pem: str) -> str:
    """Sign an RS256 GitHub App JWT (``iss=app_id``).

    Mirrors ``GitHubInstallationTokenProvider._generate_app_jwt`` so the
    test exercises the exact credential pair the runtime uses.
    """
    now = datetime.now(UTC)
    payload = {
        "iat": int((now - timedelta(seconds=10)).timestamp()),
        "exp": int((now + _APP_JWT_TTL).timestamp()),
        "iss": app_id,
    }
    return jwt.encode(payload, private_key_pem, algorithm="RS256")


def _app_jwt_or_refuse(app_id: str, private_key_pem: str) -> str:
    """The App's JWT, or the refusal a person fixes: any signing failure is a bad key."""
    try:
        return _sign_app_jwt(app_id, private_key_pem)
    except Exception as exc:  # noqa: BLE001 — any signing failure means a bad key
        raise GitHubAppRefusedError(
            f"Invalid GitHub App private key ({type(exc).__name__}).",
        ) from exc


def _app_headers(app_jwt: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _judge_app_response(resp: httpx.Response) -> None:
    """One judgement for every answer GitHub gives the App itself.

    401/403 is the App ID and key — a person fixes them. A 5xx is GitHub not answering, raised
    as ``httpx.HTTPStatusError`` so every caller treats it as it treats a dropped connection
    ("try again"), never as "fix your App". Any other non-2xx is named by its status.
    """
    if resp.status_code in (401, 403):
        raise GitHubAppRefusedError(
            f"GitHub rejected the App credentials (HTTP {resp.status_code}). "
            "Check that app_id matches the private key.",
        )
    if resp.status_code >= 500:
        resp.raise_for_status()
    if not resp.is_success:
        raise GitHubAppRefusedError(f"Unexpected GitHub response (HTTP {resp.status_code}).")


def _refuse_internal(
    url: str,
    allowed_internal: frozenset[str] | None,
    resolver: Resolver | None,
) -> tuple[bool, str]:
    """Guard a user-supplied forge URL (SSRF, roadmap tier E item 116).

    The reason is passed through verbatim: it names what the host resolved to and
    which env var opens it, because the person who trips this is usually an
    administrator with a genuine on-prem forge rather than an attacker.
    """
    return check_outbound_url(url, allowed_internal=allowed_internal, resolver=resolver)


async def fetch_github_app(
    *,
    app_id: str,
    private_key_pem: str,
    api_base_url: str,
    http: httpx.AsyncClient,
    allowed_internal: frozenset[str] | None = None,
    resolver: Resolver | None = None,
) -> GitHubApp:
    """Read the App the ``app_id`` + private key belong to, via ``GET /app``.

    Raises :class:`GitHubAppRefusedError` with a sentence for everything a person
    fixes — a refused address, a key that does not sign, credentials GitHub
    rejects, an answer that does not name the App — and lets ``httpx.HTTPError``
    through for a transport failure. Needs no installation: it works the moment
    the App is registered.
    """
    # Checked before the key is even signed: a refused address must not cause a
    # credential to be minted for it.
    address_ok, reason = _refuse_internal(api_base_url, allowed_internal, resolver)
    if not address_ok:
        raise GitHubAppRefusedError(reason)
    app_jwt = _app_jwt_or_refuse(app_id, private_key_pem)
    url = f"{api_base_url.rstrip('/')}/app"
    resp = await http.get(url, headers=_app_headers(app_jwt))
    _judge_app_response(resp)
    try:
        body = resp.json()
    except ValueError:
        body = None
    slug = body.get("slug") if isinstance(body, dict) else None
    html_url = body.get("html_url") if isinstance(body, dict) else None
    if not isinstance(slug, str) or not slug or not isinstance(html_url, str) or not html_url:
        raise GitHubAppRefusedError(
            f"GitHub answered {url} but did not name the App's slug and page.",
        )
    return GitHubApp(slug=slug, html_url=html_url)


async def list_github_app_installations(
    *,
    app_id: str,
    private_key_pem: str,
    api_base_url: str,
    http: httpx.AsyncClient,
    allowed_internal: frozenset[str] | None = None,
    resolver: Resolver | None = None,
) -> GitHubAppInstallations:
    """Every installation of the App, as GitHub lists them (``GET /app/installations``, ADR-172).

    What it does NOT do: say whether Council recorded any of them — that is state-service's
    ledger, joined by the caller. GitHub knows an installation the moment someone installs the
    App; Council knows it only if GitHub brought the person back to the Setup URL. The gap
    between the two is what this read exists to show.

    Paged by GitHub's ``page``/``per_page`` and bounded by :data:`MAX_INSTALLATION_PAGES`; a read
    that fills every page answers ``complete=False``. Raises :class:`GitHubAppRefusedError` for
    what a person fixes (address, key, credentials, an answer that is not a list) and
    ``httpx.HTTPError`` when GitHub does not answer — including a 5xx.
    """
    # Checked before the key is signed, as in `fetch_github_app`: a refused address must not
    # cause a credential to be minted for it.
    address_ok, reason = _refuse_internal(api_base_url, allowed_internal, resolver)
    if not address_ok:
        raise GitHubAppRefusedError(reason)
    app_jwt = _app_jwt_or_refuse(app_id, private_key_pem)
    url = f"{api_base_url.rstrip('/')}/app/installations"
    installations: list[GitHubAppInstallation] = []
    for page in range(1, MAX_INSTALLATION_PAGES + 1):
        resp = await http.get(
            url,
            params={"per_page": INSTALLATION_PAGE_SIZE, "page": page},
            headers=_app_headers(app_jwt),
        )
        _judge_app_response(resp)
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, list):
            raise GitHubAppRefusedError(
                f"GitHub answered {url} but not with a list of installations.",
            )
        installations.extend(_installation_of(entry) for entry in body if isinstance(entry, dict))
        if len(body) < INSTALLATION_PAGE_SIZE:
            return GitHubAppInstallations(installations=installations, complete=True)
    return GitHubAppInstallations(installations=installations, complete=False)


def _installation_of(entry: dict[str, object]) -> GitHubAppInstallation:
    account = entry.get("account")
    account = account if isinstance(account, dict) else {}
    return GitHubAppInstallation(
        installation_id=str(entry.get("id") or ""),
        account_login=str(account.get("login") or account.get("slug") or ""),
        account_type=str(account.get("type") or entry.get("target_type") or ""),
        repository_selection=str(entry.get("repository_selection") or ""),
        html_url=str(entry.get("html_url") or ""),
        installed_at=_epoch_seconds(entry.get("created_at")),
        suspended=entry.get("suspended_at") is not None,
    )


def _epoch_seconds(value: object) -> int:
    """GitHub's ISO-8601 time as epoch seconds; 0 when absent or unreadable."""
    if not isinstance(value, str) or not value:
        return 0
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except ValueError:
        return 0


async def probe_github(
    *,
    app_id: str,
    private_key_pem: str,
    api_base_url: str,
    http: httpx.AsyncClient,
    allowed_internal: frozenset[str] | None = None,
    resolver: Resolver | None = None,
) -> ConnectionTestResult:
    """Validate GitHub App credentials the way an install uses them.

    The test button reads the App exactly as the install road does
    (:func:`fetch_github_app`), so "connection ok" means the install link can be
    built — not only that the key signs. Never raises: every outcome is a
    :class:`ConnectionTestResult`.
    """
    try:
        await fetch_github_app(
            app_id=app_id,
            private_key_pem=private_key_pem,
            api_base_url=api_base_url,
            http=http,
            allowed_internal=allowed_internal,
            resolver=resolver,
        )
    except GitHubAppRefusedError as exc:
        return ConnectionTestResult(ok=False, error_message=str(exc))
    except httpx.HTTPError as exc:
        return ConnectionTestResult(
            ok=False,
            error_message=(
                f"Could not reach GitHub at {api_base_url.rstrip('/')}/app ({exc})."
            ),
        )
    return ConnectionTestResult(ok=True)
