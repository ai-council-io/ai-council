"""ticketing-service names the trackers its build reads, and only those (ADR-230).

The settings page and the bind dialog offer a tracker only when the server names it, so a
tracker the shared list names and the build has no adapter for is not offered at all. The
names come from the servicer's registry — the open adapters plus what the extension added —
in the shared list's order. The control: a registry with an extension's adapter names it.

Mutations that turn these red: answer with the shared list (`TICKET_PROVIDERS`) instead of
the registry; answer in the registry's order instead of the list's.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from ai_council_proto.ai_council.ticketing.v1 import ListProvidersRequest
from ai_council_shared.ticket_providers import TICKET_PROVIDERS
from ticketing_service.factory import OPEN_ADAPTERS, adapters_with
from ticketing_service.servicer import TicketingServicer


class _StandInJira:
    """An adapter class as an extension would register it; nothing here calls it."""

    provider: ClassVar[str] = "jira"
    reading_version: ClassVar[int] = 1


class _StandInRedmine(_StandInJira):
    provider: ClassVar[str] = "redmine"


def _servicer(adapters: Any) -> TicketingServicer:  # noqa: ANN401
    return TicketingServicer(
        settings=object(),  # type: ignore[arg-type]
        state_client=object(),  # type: ignore[arg-type]
        resolver=object(),  # type: ignore[arg-type]
        http=object(),  # type: ignore[arg-type]
        adapters=adapters,
    )


@pytest.mark.asyncio
async def test_the_open_build_names_only_its_open_trackers() -> None:
    assert "jira" in TICKET_PROVIDERS, "the case needs a listed tracker outside the open registry"
    assert "jira" not in OPEN_ADAPTERS, "the open registry reads Jira again"
    resp = await _servicer(OPEN_ADAPTERS).list_providers(ListProvidersRequest())
    assert resp.providers == [key for key in TICKET_PROVIDERS if key in OPEN_ADAPTERS]
    assert "jira" not in resp.providers


@pytest.mark.asyncio
async def test_a_tracker_the_extension_registers_is_named_in_the_list_s_order() -> None:
    # The registry holds the open GitHub first, then these, so an answer in the registry's
    # order differs from one in the list's.
    registry = adapters_with((_StandInRedmine, _StandInJira))  # type: ignore[arg-type]
    resp = await _servicer(registry).list_providers(ListProvidersRequest())
    assert resp.providers == [key for key in TICKET_PROVIDERS if key in registry]
    assert set(resp.providers) == {"github", "jira", "redmine"}
