"""Forge-service dependency graph bootstrap (T1.5.e.vi.c, ADR-024).

Assembles every piece the gRPC servicer needs from plain
:class:`~forge_service.config.Settings` + a state-service stub:

* :class:`~forge_service.crypto.TokenCipher` — required; raises if
  ``token_encryption_keys`` is empty (OAuth at all requires storing
  encrypted tokens; degraded boot is worse than loud failure).
* :class:`~forge_service.factory.ForgeProviderFactory` — owns its own
  non-auth httpx clients for token exchange.
* :class:`~forge_service.resolver.FactoryAdapterResolver` — owns per-
  scope authed httpx clients for adapter calls.
* :class:`~forge_service.oauth.GitLabOAuthFlow` — built iff GitLab OAuth
  App credentials are configured; else ``None``.
* :class:`~forge_service.oauth.GitHubAppInstallFlow` — built iff the GitHub
  App's id + PEM are configured; else ``None`` (GitHub names the slug and
  page itself, ``GET /app``).  When present the
  handler receives a ``repos_fetcher`` closure that mints an IAT via
  the factory and calls :meth:`~forge_service.github.adapter.GitHubAdapter.list_repos`
  through a per-call httpx client (closed immediately after use —
  install-time fetch is rare, a dedicated client keeps the cache on
  :class:`FactoryAdapterResolver` focused on long-running RPC work).

The returned :class:`ForgeServiceDeps` is a handle: hand ``.servicer``
to the grpclib server, call ``.close()`` on shutdown.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from forge_service.app_installations import AppInstallations
from forge_service.config import Settings
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.factory import ForgeProviderFactory
from forge_service.flow_provider import OAuthFlowProvider
from forge_service.forge_build import ForgeBuild
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.oauth import ReposFetcher
from forge_service.provider_table import OPEN_TABLE, ForgeTable
from forge_service.resolver import FactoryAdapterResolver
from forge_service.servicer import ForgeServicer
from forge_service.system_config_cache import SystemConfigReader

logger = logging.getLogger(__name__)


@dataclass
class ForgeServiceDeps:
    """Fully wired forge-service dependencies with a single close() seam.

    T1.11.b.d: ``OAuthFlowProvider`` now owns the GitLab httpx client
    that the eager bootstrap construction used to track via
    ``_extra_http_clients`` — the close chain delegates to the provider
    instead.
    """

    servicer: ForgeServicer
    factory: ForgeProviderFactory
    resolver: FactoryAdapterResolver
    flow_provider: OAuthFlowProvider
    _closed: bool = False

    async def close(self) -> None:
        """Idempotent shutdown: release httpx pools + clear caches."""
        if self._closed:
            return
        self._closed = True
        await self.resolver.close()
        await self.factory.close()
        await self.flow_provider.close()


async def build_forge_deps(
    settings: Settings,
    *,
    state_client: object,
    forges: ForgeTable = OPEN_TABLE,
) -> ForgeServiceDeps:
    """Assemble the forge-service dependency graph.

    ``state_client`` is typed as ``object`` because it has to satisfy
    multiple narrow Protocols from different modules (factory, resolver,
    flow handlers).  In production this is a live ``StateServiceStub``;
    tests pass fakes.  Pyright verifies the structural fit at each
    call site where the stub is forwarded.
    """
    if not settings.token_encryption_keys:
        raise RuntimeError(
            "AI_COUNCIL_TOKEN_ENCRYPTION_KEYS must be set to boot forge-service",
        )

    cipher = TokenCipher(list(settings.token_encryption_keys))
    build = ForgeBuild(settings=settings, forges=forges)
    system_config_reader = SystemConfigReader(state_client=state_client)  # type: ignore[arg-type]

    # One resolver feeds the factory and the flow provider, so a user's own credential is
    # read once per its 60 s window.
    credential_resolver = ForgeCredentialResolver(state_client=state_client)  # type: ignore[arg-type]

    factory = ForgeProviderFactory(
        build=build,
        cipher=cipher,
        state_client=state_client,  # type: ignore[arg-type]
        system_config=system_config_reader.get,
        credential_resolver=credential_resolver,
    )
    resolver = FactoryAdapterResolver(
        factory=factory,
        state_client=state_client,  # type: ignore[arg-type]
        github_api_base_url=settings.github_api_base_url,
    )

    # T1.11.b.d: replaces the boot-time Settings-driven flow construction
    # with a lazy provider that reads the GitHub App (its ID and private key)
    # from ``system_config`` on every flow request.  No conditional checks at
    # boot — admins can configure or rotate it under Settings → Git Forges
    # without a forge-service restart.  The provider owns its own httpx
    # client (formerly tracked in ``_extra_http_clients``) and is closed via
    # :meth:`ForgeServiceDeps.close`.
    #
    # ``get_fresh``, not ``get``: every read this provider makes is one a
    # person waits on — the settings page's status, the install button, the
    # callback, the test button — and the page's own load fills the cache, so
    # a cached read hid the admin's save for a minute (2026-09-28). It is the
    # same reader the factory uses: the fresh answer is left in the shared
    # cache, so the factory's hot path sees it from then on.
    flow_provider = OAuthFlowProvider(
        build=build,
        cipher=cipher,
        state_client=state_client,  # type: ignore[arg-type]
        system_config=system_config_reader.get_fresh,
        credential_resolver=credential_resolver,
        repos_fetcher=_build_repos_fetcher(factory, settings),
    )

    servicer = ForgeServicer(
        adapter_resolver=resolver,
        flow_provider=flow_provider,
        # State-service stub structurally satisfies ForgeConnectionsReader
        # Protocol (the two methods are native stub methods).  Pyright
        # checks this at the call site via structural typing — no
        # runtime cast needed.
        connections_reader=state_client,  # type: ignore[arg-type]
        # The App's installations as GitHub lists them, beside the record of them (ADR-172):
        # the flow provider reads GitHub as the App, state-service answers which are recorded.
        installations=AppInstallations(listing=flow_provider, ledger=state_client),  # type: ignore[arg-type]
        forges=forges,
    )

    return ForgeServiceDeps(
        servicer=servicer,
        factory=factory,
        resolver=resolver,
        flow_provider=flow_provider,
    )


def _build_repos_fetcher(
    factory: ForgeProviderFactory,
    settings: Settings,
) -> ReposFetcher:
    """Closure satisfying :data:`~forge_service.oauth.ReposFetcher`.

    Called by :meth:`GitHubAppInstallFlow.complete_flow` right after
    state consumption, *before* the forge_installation row is upserted.
    Mints an installation-scoped IAT via the factory, lists repos via
    a dedicated short-lived httpx client (closed immediately — this is
    a per-install-callback operation, not hot path), and JSON-encodes
    the result as the ``repos_json`` payload for state-service.

    Why a dedicated client instead of the resolver's cache: at install
    time the ``forge_installation`` row doesn't exist yet, so
    :meth:`FactoryAdapterResolver._resolve_github` would throw "no
    installations" (it reads from state-service).  We need a
    bottom-up path that knows the fresh ``installation_id`` directly.
    """

    async def fetch(installation_id: str) -> str:
        token_provider = await factory.github_installation_token_provider(
            installation_id,
        )
        client = build_github_client(
            base_url=settings.github_api_base_url,
            token_provider=token_provider,
        )
        try:
            adapter = GitHubAdapter(client, token_provider)
            repos = await adapter.list_repos()
        finally:
            await client.aclose()
        return json.dumps([
            {
                "provider_repo_id": r.provider_repo_id,
                "full_name": r.full_name,
                "canonical_url": r.canonical_url,
                "default_branch": r.default_branch,
                "private": r.private,
                "description": r.description or "",
            }
            for r in repos
        ])

    return fetch
