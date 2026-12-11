"""The ticket systems Council reads (ADR-173) — one list, read by every service.

A provider used to be spelled out by hand in six places that had to agree: the
ticketing-service adapter registry, both CHECK constraints in state-service, the
state-service credential guard, two api-gateway routes and an MCP default — plus the
UI. Adding the second provider meant finding all of them, and forgetting one fails
far from the list (a credential the gateway refuses, a binding the database refuses,
a poll that has no adapter). So the list lives here, every Python reader derives its
set from it, and the places that cannot import it — the database CHECK written by a
migration, the TypeScript mirror — are compared against it by
``tests/unit/test_shared/test_ticket_providers_are_one_list.py``.

What this does NOT hold: how a provider is reached. That is the adapter's (in
ticketing-service); this module carries only what more than one service must agree on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from ai_council_shared.forge import GITHUB_API_BASE_URL


class IdScope(StrEnum):
    """Where a provider's ticket ids are unique — the property the graph relies on.

    Every reader finds a ticket by ``(project, external_id)`` — the detail view, the MCP
    ``get_ticket``, the ticket↔code links — so ``external_id`` must be unique across
    EVERY ticket binding of a Council project. That holds for any number of Redmine
    projects on one server (an issue id is unique on its server) and for exactly one
    GitHub repository (an issue number is unique within its repository: two
    repositories both have #1). It never holds across two trackers.
    """

    #: Unique on the tracker's server (Redmine issue ids, Jira issue keys).
    INSTANCE = "instance"
    #: Unique only within one project/repository on the server (GitHub issue numbers).
    PROJECT = "project"


@dataclass(frozen=True, slots=True)
class TicketProvider:
    """One ticket system as every service must see it."""

    key: str
    display_name: str
    #: Where the tracker's API answers when the person does not say — ``""`` when there
    #: is no such place (every Redmine is someone's own server).
    default_base_url: str
    id_scope: IdScope


TICKET_PROVIDERS: Mapping[str, TicketProvider] = MappingProxyType({
    "redmine": TicketProvider(
        key="redmine", display_name="Redmine", default_base_url="",
        id_scope=IdScope.INSTANCE,
    ),
    "github": TicketProvider(
        key="github", display_name="GitHub", default_base_url=GITHUB_API_BASE_URL,
        id_scope=IdScope.PROJECT,
    ),
    # An issue key (`PROJ-123`) carries its project, so it is unique on the server: several
    # Jira projects of one site share one id space, as Redmine projects of one server do.
    "jira": TicketProvider(
        key="jira", display_name="Jira", default_base_url="", id_scope=IdScope.INSTANCE,
    ),
})

#: The provider keys, for a membership check.
TICKET_PROVIDER_KEYS: frozenset[str] = frozenset(TICKET_PROVIDERS)


def provider_check_sql() -> str:
    """The ``provider IN (...)`` clause a CHECK constraint over these keys spells."""
    return "provider IN (" + ", ".join(f"'{key}'" for key in sorted(TICKET_PROVIDERS)) + ")"


def tracker_project(base_url: str, project_identifier: str) -> str:
    """One project on one tracker, as two bindings are compared.

    Without case and without a trailing slash: ``https://redmine.example.net`` and
    ``https://redmine.example.net/`` are one server, and GitHub reads ``Keycloak/keycloak`` and
    ``keycloak/keycloak`` as one repository (a Redmine identifier is lower-case by
    Redmine's own rule). What it cannot see: a Redmine project named once by its key and
    once by its numeric id — telling those apart takes asking the server.
    """
    return f"{_server(base_url)}#{project_identifier.strip().lower()}"


def id_space(provider: str, base_url: str, project_identifier: str) -> str:
    """The namespace a binding's ticket ids live in.

    Every ticket binding of one Council project must share it, or two different tickets
    answer to one number there. For an instance-scoped provider it is the server; for a
    project-scoped one it is the tracker project itself (:func:`tracker_project`). The
    provider is part of it, so two trackers never share one.

    Raises ``KeyError`` for a provider this module does not list.
    """
    spec = TICKET_PROVIDERS[provider]
    if spec.id_scope is IdScope.PROJECT:
        return f"{provider}:{tracker_project(base_url, project_identifier)}"
    return f"{provider}:{_server(base_url)}"


def _server(base_url: str) -> str:
    return base_url.strip().rstrip("/").lower()
