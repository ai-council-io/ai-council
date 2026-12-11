"""FactoryAdapterResolver — concrete :class:`AdapterResolver` (T1.5.e.vi.a).

Composes :class:`ForgeProviderFactory` + state-service
``ListForgeInstallations`` into a single call site that yields a ready-
to-use :class:`ForgeAdapter` for a ``(user_id, provider)`` pair.

**Caching**: authed ``httpx.AsyncClient`` + adapter are cached per
scope key — a user-scoped forge (GitLab, Bitbucket) keys on
``(provider, user_id)``, GitHub on ``installation_id``.  Repeat resolves
within one process share the same adapter, which means they share the
token-refresh lock (user-scoped) or IAT cache (GitHub) via the factory.
Which forge is which family is :mod:`forge_service.provider_table`'s.

**User-scoped client lifetime**: the *adapter* is rebuilt every
``_USER_ADAPTER_TTL_SECONDS`` so a credential rotation propagates,
but its ``httpx.AsyncClient`` is REUSED across rebuilds as long as the
origin (``base_url``) is unchanged — the client owns the connection
pool, and building a new one per TTL both leaked its file descriptors
and threw away a warm TLS session.  A client is only displaced when
the origin changes (or on :meth:`invalidate_user`); it is then
retired with a grace window and aclosed by a later :meth:`resolve`
(or at :meth:`close`), never under a concurrent caller.

**GitHub installation lookup**: ``ListForgeInstallations`` returns
every installation the user has authorised.  A named ``installation_id``
wins (the repo picker lists one installation's repositories); with exactly
one installation we use it unconditionally; with multiple we match
``provider_repo_id`` against each installation's ``repos_json`` (GitHub slug
``owner/repo``).  A repository none of them holds depends on what the call
DOES (ADR-172): a READ goes through the first installation, because GitHub
serves a public repository to any installation token — how keycloak/keycloak,
which nobody here can install the App on, is read at all — while a WRITE is
refused with the remedy.  Refusals surface as ``RuntimeError``, which the
servicer translates to ``FAILED_PRECONDITION``.

What this does NOT know: whether an uncovered repository is public.  It does
not ask — GitHub answers a private one with 404 on the read itself, which is
the true answer and reaches the caller as such.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

import httpx
from ai_council_proto.ai_council.state.v1 import (
    ForgeInstallation,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
)
from ai_council_shared.forge import github_web_host
from ai_council_shared.forge_providers import forge_provider

from forge_service.adapter import ForgeAccess, ForgeAdapter
from forge_service.factory import ForgeProviderFactory
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.user_scoped import UserScopedForge

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _UserForgeEntry:
    """One cached user-scoped adapter plus the transport it rides on.

    ``base_url`` is the instance the user's credential was issued by, recorded so a TTL
    rebuild can tell a pure credential rotation (same origin — reuse the transport) from a
    re-registration against another instance (different origin — the client must be
    rebuilt and the old one retired).
    """

    adapter: ForgeAdapter
    client: httpx.AsyncClient
    base_url: str
    expires_at: float
    #: The credential generation the adapter was built at (ADR-213): a connect bumps it, and
    #: a pasted token in place of an OAuth application needs another token provider.
    generation: int = 0


class _StateInstallsClient(Protocol):
    """Narrow subset of ``StateServiceStub`` used for installation lookup."""

    async def list_forge_installations(
        self,
        list_forge_installations_request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        ...


class FactoryAdapterResolver:
    """Per-process cache of authenticated adapters keyed by scope."""

    # Adapter cache TTL for user-scoped entries.  Kept equal to the
    # ``ForgeCredentialResolver`` TTL (60s) so a per-user ``client_id`` /
    # ``client_secret`` rotation propagates end-to-end within one bounded
    # window: the credential resolver serves fresh creds after 60s, and
    # this cache rebuilds the authed adapter (and its token provider) at
    # the same cadence instead of pinning a stale one forever.
    _USER_ADAPTER_TTL_SECONDS = 60.0

    # Grace window before a displaced user-scoped client is actually aclosed.
    # A client is only displaced when its origin changed (base_url rotation)
    # or on an explicit ``invalidate_user`` — but a concurrent same-user RPC
    # may still hold the old adapter across awaits, and aclosing under it would
    # abort that request (UNAVAILABLE). 300s is comfortably past any single
    # forge RPC (30s httpx timeout, 120s default gRPC deadline), so a swept
    # client can have no live caller left.
    _RETIRED_CLIENT_GRACE_SECONDS = 300.0

    def __init__(
        self,
        *,
        factory: ForgeProviderFactory,
        state_client: _StateInstallsClient,
        github_api_base_url: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # T1.11.b.b: no instance URL in the constructor — a user-scoped
        # forge's instance travels through its token provider's ``base_url``,
        # read from the user's own credential row, so a re-registration
        # propagates through the factory rebuild instead of needing a
        # resolver re-init.  ``github_api_base_url`` stays in Settings
        # because it isn't in the system_config allowlist (the GitHub
        # API endpoint is a deployment-level URL, not an operator
        # credential).
        self._factory = factory
        self._state = state_client
        self._github_api_base_url = github_api_base_url
        self._clock = clock
        self._user_cache: dict[tuple[str, str], _UserForgeEntry] = {}
        # User-scoped clients displaced by an origin change or an explicit
        # invalidate, each paired with the monotonic deadline after which it is
        # safe to aclose (see ``_RETIRED_CLIENT_GRACE_SECONDS``). We do not
        # aclose eagerly on the read path: a concurrent same-user RPC may still
        # hold the old adapter across awaits, and closing its httpx client under
        # it would abort that request (UNAVAILABLE). The list is swept on every
        # ``resolve`` — deferring every close to shutdown leaked one fd set per
        # displaced client (2026-07-23 incident: 1013 CLOSE_WAIT sockets, EMFILE,
        # every forge RPC down for 17h). httpx does NOT reap idle pooled
        # connections in the background — a pool is only swept when a request
        # goes through it, which a displaced client never gets again.
        self._retired: list[tuple[httpx.AsyncClient, float]] = []
        # installation_id → (adapter, its http client)
        self._github_cache: dict[str, tuple[GitHubAdapter, httpx.AsyncClient]] = {}
        self._closed = False

    async def resolve(
        self,
        *,
        user_id: str,
        provider: str,
        provider_repo_id: str | None = None,
        expected_host: str = "",
        access: ForgeAccess = "write",
        installation_id: str = "",
    ) -> ForgeAdapter:
        """An authenticated adapter for the caller.

        ``access`` defaults to ``write`` — the stricter answer — for a caller that
        did not say; the servicer states it on every RPC. ``installation_id``
        (GitHub) names the installation outright.
        """
        self._ensure_open()
        await self._sweep_retired()
        if forge := self._factory.forges.user_scoped.get(provider):
            return await self._resolve_user_scoped(forge, user_id, expected_host)
        if provider in self._factory.forges.installation:
            self._assert_github_host(expected_host)
            return await self._resolve_github(
                user_id, provider_repo_id, access=access, installation_id=installation_id,
            )
        raise RuntimeError(f"unsupported provider {provider!r}")

    def _assert_github_host(self, expected_host: str) -> None:
        """Refuse a repository on another host than the GitHub this Council talks to.

        The user-scoped twin (:meth:`_assert_same_instance`) guards a per-user instance;
        GitHub's instance is the deployment's, and the host a repository link or
        canonical URL carries is its WEB host (``github.com``), not the API's.
        Decided before any installation lookup: nothing on the wrong host needs one.
        """
        if not expected_host:
            return
        web_host = github_web_host(self._github_api_base_url)
        if expected_host.lower() != web_host:
            # Which forge serves that host is not known here — a user-scoped forge lives
            # in the user's own credential — so the sentence gives both readings of the link.
            others = " or ".join(forge_provider(p).display_name for p in sorted(self._factory.forges.user_scoped))
            raise RuntimeError(
                f"repository is on {expected_host!r}, not on the GitHub this Council "
                f"talks to ({web_host!r}) — if it is a {others} repository, choose {others}; "
                f"a repository on another GitHub needs a Council configured for it",
            )

    def _assert_same_instance(
        self, forge: UserScopedForge, base_url: str, expected_host: str,
    ) -> None:
        """Refuse to serve an adapter bound to a different forge instance.

        Since a user-scoped forge's application is per-user, so is its instance:
        two users of one Council can sit on different GitLabs. Analysis runs
        under the project owner with a fallback to the requester, so without
        this the fallback could mint a perfectly VALID token for the WRONG
        instance — git would then fail with an auth error that reads like
        broken credentials rather than a mismatched forge.

        The remedy differs by what the host is. Another host may be another GitLab,
        opened by an application registered on it. The host of the GitHub this Council
        talks to is no GitLab at all — only a pasted link reaches this check with it
        (a stored GitLab repository never carries it), and its remedy is the other road.

        Empty ``expected_host`` skips the check (callers that have no
        repository in hand, and local-provider repos).
        """
        if not expected_host:
            return
        actual = urlparse(base_url).hostname or ""
        if actual.lower() == expected_host.lower():
            return
        name = forge_provider(forge.provider).display_name
        if expected_host.lower() == github_web_host(self._github_api_base_url):
            raise RuntimeError(
                f"repository is on GitHub ({expected_host!r}), not on your {name} "
                f"({actual!r}) — choose GitHub to use it",
            )
        raise RuntimeError(
            f"repository is on {expected_host!r} but your {name} "
            f"application is registered on {actual!r} — register an "
            f"application on {expected_host!r} under Settings > Git Forges",
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for entry in self._user_cache.values():
            await self._aclose_quietly(entry.client)
        # Drain whatever is still inside its grace window — at shutdown there
        # is no in-flight caller left to protect.
        for retired, _deadline in self._retired:
            await self._aclose_quietly(retired)
        for _, client in self._github_cache.values():
            await self._aclose_quietly(client)
        self._user_cache.clear()
        self._retired.clear()
        self._github_cache.clear()

    async def invalidate_user(self, provider: str, user_id: str) -> None:
        """Retire the cached adapter of ``user_id`` on the user-scoped forge ``provider``.

        Forces the next :meth:`resolve` to rebuild the adapter (and its
        token provider) with freshly-resolved per-user credentials.  Safe
        for un-cached users — no-op.  Used by tests and future rotation
        callers that want to propagate a credential change immediately
        rather than waiting out the TTL.

        The displaced client is retired, not aclosed here: a concurrent
        same-user caller may still hold it across awaits, and closing it under
        them would abort their in-flight request. It is aclosed by the next
        :meth:`resolve` that runs after its grace window elapses (or at
        :meth:`close`, whichever comes first).
        """
        cached = self._user_cache.pop((provider, user_id), None)
        if cached is not None:
            self._retire_client(cached.client)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("FactoryAdapterResolver is closed")

    async def _resolve_user_scoped(
        self, forge: UserScopedForge, user_id: str, expected_host: str = "",
    ) -> ForgeAdapter:
        now = self._clock()
        key = (forge.provider, user_id)
        cached = self._user_cache.get(key)
        generation = self._factory.connection_generation(forge.provider, user_id)
        if cached is not None and cached.expires_at > now and cached.generation == generation:
            # Check the CACHED origin too — a warm adapter must not slip past the instance
            # check just because it was resolved recently.
            self._assert_same_instance(forge, cached.base_url, expected_host)
            return cached.adapter
        # Expired, or the user connected since: a rotation or another way of connecting may
        # have landed, so the token provider (and the adapter) is rebuilt. The instance
        # travels through the provider, read from the user's own credential row.
        token_provider = await self._factory.user_token_provider(forge.provider, user_id)
        base_url = token_provider.base_url
        self._assert_same_instance(forge, base_url, expected_host)
        instance = self._factory.user_forge_at(forge.provider, base_url)
        client = self._reusable_client(cached, base_url, instance.edition.auth(token_provider), user_id)
        if client is None:
            client = instance.edition.client(instance.api_base_url, token_provider)
        adapter = instance.edition.adapter(client, token_provider)
        self._user_cache[key] = _UserForgeEntry(
            adapter=adapter, client=client, base_url=base_url,
            expires_at=now + self._USER_ADAPTER_TTL_SECONDS, generation=generation,
        )
        return adapter

    def _reusable_client(
        self,
        cached: _UserForgeEntry | None,
        base_url: str,
        auth: httpx.Auth,
        user_id: str,
    ) -> httpx.AsyncClient | None:
        """The expired entry's transport, re-pointed at the fresh provider's ``auth`` — or ``None``.

        Same origin: REUSE it. The client is the expensive, fd-owning part: rebuilding it
        every 60s is what leaked the connection pool (2026-07-23 EMFILE incident), and it
        throws away a warm TLS session (~18s on a cold connect to a slow self-hosted forge).
        Safe under a concurrent holder: httpx resolves ``auth`` when a request starts, so an
        in-flight request keeps the flow it picked up. The per-user refresh lock is the
        factory's, so both providers serialise together.

        Origin changed: the pooled connections point at the old host. Retire it — never
        aclose here, a concurrent same-user RPC may still hold this adapter across awaits.
        """
        if cached is None:
            return None
        if cached.base_url == base_url:
            cached.client.auth = auth
            return cached.client
        logger.info(
            "instance URL changed for user %s (%s → %s) — rebuilding client",
            user_id, cached.base_url, base_url,
        )
        self._retire_client(cached.client)
        return None

    def _retire_client(self, client: httpx.AsyncClient) -> None:
        """Queue a displaced client for closing once its grace window elapses."""
        deadline = self._clock() + self._RETIRED_CLIENT_GRACE_SECONDS
        self._retired.append((client, deadline))

    async def _sweep_retired(self) -> None:
        """Close retired clients whose grace window has elapsed.

        Runs on the resolve path so the sweep is driven by the same traffic
        that produces retirements — no background task to own, and the list
        cannot outgrow the retirements a quiet process never makes.
        """
        if not self._retired:
            return
        now = self._clock()
        due = [client for client, deadline in self._retired if deadline <= now]
        if not due:
            return
        self._retired = [entry for entry in self._retired if entry[1] > now]
        for client in due:
            await self._aclose_quietly(client)

    @staticmethod
    async def _aclose_quietly(client: httpx.AsyncClient) -> None:
        """``aclose`` a client, never letting teardown break the caller's RPC."""
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 — teardown must not fail a resolve
            logger.warning("Failed to close a forge httpx client", exc_info=True)

    async def _resolve_github(
        self,
        user_id: str,
        provider_repo_id: str | None,
        *,
        access: ForgeAccess,
        installation_id: str,
    ) -> GitHubAdapter:
        installations = await self._list_github_installations(user_id)
        if not installations:
            raise RuntimeError(
                f"user {user_id!r} has no GitHub App installation; "
                f"connect GitHub first",
            )
        installation = _pick_installation(
            installations, provider_repo_id, access=access, installation_id=installation_id,
        )
        return await self._get_or_build_github(installation.installation_id)

    async def _list_github_installations(
        self, user_id: str,
    ) -> list[ForgeInstallation]:
        resp = await self._state.list_forge_installations(
            ListForgeInstallationsRequest(user_id=user_id, provider="github"),
        )
        return list(resp.installations)

    async def _get_or_build_github(self, installation_id: str) -> GitHubAdapter:
        cached = self._github_cache.get(installation_id)
        if cached is not None:
            return cached[0]
        token_provider = await self._factory.github_installation_token_provider(
            installation_id,
        )
        client = build_github_client(
            base_url=self._github_api_base_url,
            token_provider=token_provider,
        )
        adapter = GitHubAdapter(client, token_provider)
        self._github_cache[installation_id] = (adapter, client)
        return adapter


def _pick_installation(
    installations: list[ForgeInstallation],
    provider_repo_id: str | None,
    *,
    access: ForgeAccess = "write",
    installation_id: str = "",
) -> ForgeInstallation:
    """Choose which installation serves a call.

    Rules (in order):

    1. A named ``installation_id`` → that installation, or a loud
       ``RuntimeError`` when the user has no such installation.
    2. Exactly one installation → use it unconditionally (no repo_id
       needed — the only viable choice; GitHub itself answers for a
       repository it does not cover).
    3. Multiple installations + ``provider_repo_id`` given → search
       each installation's ``repos_json`` for a matching ``full_name``
       or ``provider_repo_id`` field.  Malformed JSON is logged and
       skipped; we don't fail loudly because state-service treats
       ``repos_json`` as opaque and garbage-in-DB is possible.
    4. Multiple installations + no repo_id → a READ uses the first one (the
       connection-health probe asks exactly this: can an installation token
       be minted and used at all); a WRITE must narrow the scope — loud
       ``RuntimeError``. The repo picker names its installation (rule 1).
    5. No installation covers the repo → a READ uses the first one
       (installation order is state-service's ``created_at``, so the choice
       is deterministic): GitHub serves public repositories to any
       installation token and answers 404 for a private one. A WRITE is
       refused, naming the remedy.
    """
    if installation_id:
        for inst in installations:
            if inst.installation_id == installation_id:
                return inst
        raise RuntimeError(
            f"GitHub App installation {installation_id!r} is not one of the "
            f"{len(installations)} installations connected for this user",
        )
    if len(installations) == 1:
        return installations[0]
    if provider_repo_id is None:
        if access == "read":
            return installations[0]
        raise RuntimeError(
            f"user has {len(installations)} GitHub installations; "
            f"repo-scoped call needed to disambiguate",
        )
    for inst in installations:
        if _installation_covers_repo(inst, provider_repo_id):
            return inst
    if access == "read":
        return installations[0]
    raise RuntimeError(
        f"repo {provider_repo_id!r} not found in any of "
        f"{len(installations)} GitHub installations for this user — install the App "
        f"on its owner to push, open pull requests or comment there",
    )


def _installation_covers_repo(
    installation: ForgeInstallation,
    provider_repo_id: str,
) -> bool:
    raw = installation.repos_json or "[]"
    try:
        repos = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(
            "forge_installation %s has malformed repos_json; skipping",
            installation.installation_id,
        )
        return False
    if not isinstance(repos, list):
        return False
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        if repo.get("full_name") == provider_repo_id:
            return True
        if repo.get("provider_repo_id") == provider_repo_id:
            return True
    return False
