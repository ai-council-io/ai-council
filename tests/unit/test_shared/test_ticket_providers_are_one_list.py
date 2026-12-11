"""Every place that must know the ticket providers agrees with the one list (ADR-173).

`ai_council_shared.ticket_providers.TICKET_PROVIDERS` is the list. Python readers import
it and cannot drift. Three readers CANNOT import it and are compared here, each read
off its own artifact rather than restated:

* ticketing-service's adapter registry — a provider nobody can poll;
* the CHECK constraints the latest state-service migration writes — a provider the
  database refuses at the first credential save;
* the UI mirror — a provider nobody can pick (or one the server refuses).

What this does NOT check: that an adapter WORKS, or that a migration was applied to a
running database. It checks the lists; each adapter has its own tests, and the release
gate applies the migrations.
"""
from __future__ import annotations

import re
from pathlib import Path

from ai_council_shared.ticket_providers import (
    TICKET_PROVIDER_KEYS,
    TICKET_PROVIDERS,
    IdScope,
    id_space,
    provider_check_sql,
    tracker_project,
)

_ROOT = Path(__file__).resolve().parents[3]
_MIGRATIONS = _ROOT / "services" / "state-service" / "src" / "state_service" / "migrations" / "versions"
_UI_MIRROR = _ROOT / "ui" / "src" / "features" / "tickets" / "api" / "ticket-providers.ts"

_CONSTRAINTS = ("ck_ticket_credential_provider", "ck_project_ticket_source_provider")
_PROVIDER_CHECK = re.compile(r'^_PROVIDER_CHECK\s*=\s*"provider IN \(([^)]*)\)"', re.M)


def _latest_check(constraint: str) -> tuple[str, set[str]]:
    """The provider set the newest migration naming ``constraint`` writes.

    Migrations are frozen history, so each carries its own literal; the NEWEST one is
    what a freshly migrated database enforces. A file naming the constraint without a
    readable ``_PROVIDER_CHECK`` fails loudly rather than being skipped — skipping
    would compare an older, smaller set and pass.
    """
    naming = sorted(
        path for path in _MIGRATIONS.glob("[0-9][0-9][0-9]_*.py")
        if constraint in path.read_text()
    )
    assert naming, f"no migration names {constraint}"
    latest = naming[-1]
    found = _PROVIDER_CHECK.findall(latest.read_text())
    assert len(found) == 1, (
        f"{latest.name} names {constraint} but carries {len(found)} `_PROVIDER_CHECK = "
        f"\"provider IN (...)\"` assignments — the gate reads exactly one"
    )
    return latest.name, {value.strip().strip("'") for value in found[0].split(",")}


def test_the_database_accepts_exactly_the_listed_providers() -> None:
    for constraint in _CONSTRAINTS:
        where, values = _latest_check(constraint)
        assert values == set(TICKET_PROVIDER_KEYS), (
            f"{where} writes {constraint} over {sorted(values)}, the list is "
            f"{sorted(TICKET_PROVIDER_KEYS)} — a new provider needs a migration"
        )


def test_the_model_constraint_is_derived_from_the_list() -> None:
    from sqlalchemy import CheckConstraint, Table
    from state_service.models import ProjectTicketSource, TicketCredential

    for model in (TicketCredential, ProjectTicketSource):
        table = model.__table__
        assert isinstance(table, Table)
        checks = [
            str(constraint.sqltext) for constraint in table.constraints
            if isinstance(constraint, CheckConstraint) and constraint.name in _CONSTRAINTS
        ]
        assert checks == [provider_check_sql()], (model.__name__, checks)


def test_every_open_adapter_drives_a_listed_provider() -> None:
    """The open build may carry fewer trackers than the list names (ADR-230): the paid ones come
    from the extension. That the paid build carries every listed tracker is held by its own tests."""
    from ticketing_service.factory import OPEN_ADAPTERS

    assert OPEN_ADAPTERS, "the open build drives no tracker at all"
    assert set(OPEN_ADAPTERS) <= set(TICKET_PROVIDER_KEYS), set(OPEN_ADAPTERS) - set(TICKET_PROVIDER_KEYS)
    for key, adapter in OPEN_ADAPTERS.items():
        assert adapter.provider == key, (key, adapter)


def test_the_ui_mirror_lists_the_same_providers() -> None:
    source = _UI_MIRROR.read_text()
    keys = set(re.findall(r"key:\s*'([^']+)'", source))
    assert keys, f"{_UI_MIRROR} names no provider — the parse found nothing to compare"
    assert keys == set(TICKET_PROVIDER_KEYS)
    for key, spec in TICKET_PROVIDERS.items():
        # The default API address the form pre-fills is the server's, not a second copy.
        assert f"defaultBaseUrl: '{spec.default_base_url}'" in source, key


def test_the_services_that_import_the_list_do_not_restate_it() -> None:
    from api_gateway.routes import ticket_credentials
    from state_service import ticket_source_rpcs

    assert ticket_source_rpcs._TICKET_CREDENTIAL_PROVIDERS is TICKET_PROVIDER_KEYS
    assert ticket_credentials._KNOWN_PROVIDERS is TICKET_PROVIDER_KEYS


def test_an_id_space_is_the_server_or_the_server_and_project() -> None:
    # Positive control for the guard that keeps two repositories apart in one project.
    assert TICKET_PROVIDERS["redmine"].id_scope is IdScope.INSTANCE
    assert id_space("redmine", "https://redmine.example.net/", "a") == id_space(
        "redmine", "https://REDMINE.example.net", "b",
    )
    assert id_space("github", "https://api.github.com", "keycloak/keycloak") == id_space(
        "github", "https://api.github.com/", "Keycloak/Keycloak",
    )
    assert id_space("github", "https://api.github.com", "keycloak/keycloak") != id_space(
        "github", "https://api.github.com", "keycloak/keycloak-benchmark",
    )
    # Two trackers never share one, whatever their addresses.
    assert id_space("redmine", "https://api.github.com", "keycloak/keycloak") != id_space(
        "github", "https://api.github.com", "keycloak/keycloak",
    )
    # Two Redmine projects share a server's id space and are still two projects.
    assert tracker_project("https://redmine.example.net/", "northwind-dwh") != tracker_project(
        "https://redmine.example.net", "example_erp",
    )
    assert tracker_project("https://redmine.example.net/", "northwind-dwh") == tracker_project(
        "https://REDMINE.example.net", " northwind-dwh ",
    )
