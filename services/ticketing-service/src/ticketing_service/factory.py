"""Ticket adapter registry (ADR-056, ADR-173, ADR-230).

Maps a provider literal to the :class:`~ticketing_service.adapter.TicketAdapter` class that
drives it. The open adapters are ``OPEN_ADAPTERS``; a build's extension registers more
(``TicketingExtension.adapters``), and ``adapters_with`` joins the two into the registry the
servicer reads. Every adapter's provider is named by ``ai_council_shared.ticket_providers``, the
one list every service reads; ``tests/unit/test_shared/test_ticket_providers_are_one_list.py``
holds it for the open adapters, and the paid build's tests hold that it drives every listed
tracker.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Protocol

import httpx
from ai_council_shared.extensions import ExtensionContractError
from ai_council_shared.outbound_url import Resolver, assert_fetchable
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS

from ticketing_service.adapter import TicketAdapter
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.github import GitHubIssuesAdapter


class AdapterClass(Protocol):
    """What the registry holds: a class that names its provider and builds an adapter."""

    @property
    def provider(self) -> str: ...

    @property
    def reading_version(self) -> int: ...

    def __call__(
        self, *, http: httpx.AsyncClient, base_url: str, api_key: str, account: str,
    ) -> TicketAdapter: ...


#: The trackers the open build drives, keyed by the adapter's own ``provider``.
OPEN_ADAPTERS: Mapping[str, AdapterClass] = MappingProxyType({
    adapter.provider: adapter for adapter in (GitHubIssuesAdapter,)
})


def adapters_with(
    added: Iterable[AdapterClass], *, open_adapters: Mapping[str, AdapterClass] | None = None,
) -> Mapping[str, AdapterClass]:
    """The registry of a build: the open adapters plus what its extension ``added``.

    Raises :class:`~ai_council_shared.extensions.ExtensionContractError` when an added adapter
    would replace an open one or drives a tracker the shared list does not name — a build that
    breaks its contract does not start.
    """
    registry = dict(OPEN_ADAPTERS if open_adapters is None else open_adapters)
    for adapter in added:
        if adapter.provider in registry:
            msg = f"the extension registers a second adapter for {adapter.provider!r}"
            raise ExtensionContractError(msg)
        if adapter.provider not in TICKET_PROVIDER_KEYS:
            msg = (
                f"the extension registers {adapter.provider!r}, which "
                "ai_council_shared.ticket_providers does not name"
            )
            raise ExtensionContractError(msg)
        registry[adapter.provider] = adapter
    return MappingProxyType(registry)


def build_adapter(
    provider: str,
    *,
    http: httpx.AsyncClient,
    credential: TicketCredential,
    allowed_internal: frozenset[str] | None = None,
    resolver: Resolver | None = None,
) -> TicketAdapter | None:
    """Build the OPEN adapter for ``provider`` over one user's ``credential``, or ``None`` if the
    open build has none for it. The servicer builds from its build's registry with
    :func:`build_adapter_of` instead."""
    adapter_class = OPEN_ADAPTERS.get(provider)
    if adapter_class is None:
        return None
    return build_adapter_of(
        adapter_class, http=http, credential=credential,
        allowed_internal=allowed_internal, resolver=resolver,
    )


def build_adapter_of(
    adapter_class: AdapterClass,
    *,
    http: httpx.AsyncClient,
    credential: TicketCredential,
    allowed_internal: frozenset[str] | None = None,
    resolver: Resolver | None = None,
) -> TicketAdapter:
    """Build ``adapter_class`` over one user's ``credential``.

    The credential travels whole — the address, the secret, and the account it signs in as
    where the tracker asks for one beside the secret (Jira Cloud); a provider whose secret
    signs in alone ignores the account.

    The address comes from a per-user credential, so it is checked here
    (SSRF, roadmap tier E item 116). This is the one place every adapter passes
    through, an extension's included, which is why the check lives here rather than in an
    adapter: a ticket system added later inherits it without its author needing to know it
    exists.

    Raises :class:`~ai_council_shared.outbound_url.OutboundUrlRefusedError` when
    the address must not be fetched. A provider the build has no adapter for never reaches
    here (the servicer refuses it first), so a plain configuration mistake does not produce
    a DNS-dependent answer.
    """
    assert_fetchable(credential.base_url, allowed_internal=allowed_internal, resolver=resolver)
    return adapter_class(
        http=http, base_url=credential.base_url, api_key=credential.api_key,
        account=credential.account,
    )
