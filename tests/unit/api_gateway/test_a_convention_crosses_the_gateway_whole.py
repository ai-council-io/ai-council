"""Every key graph-service puts on a convention survives the gateway's `response_model`.

`ConventionListResponse` is a filter: a key `ConventionResponse` does not name is dropped with no
error. Two keys were about to die there (ADR-148): ``content_hash`` — the value a compare-and-set
`update_convention` must send back, so an agent reading the listing would have had nothing to sign
its edit with — and ``contract_issue``, the sentence saying a stored rule binds by what its scope
ignores.

The expectation is derived from the PRODUCER, never listed here: `_row_to_convention` is executed
over rows whose results differ in shape (an entity rule, a path rule, a project rule with leftover
conditions, a draft, a retired rule, a deleted rule, a default slot), and every key it returned must
be declared. A list of expected keys would be written by whoever forgot one.

What this does NOT cover: the single-convention GET and the PUT/POST answers, which have no
`response_model` and return the domain dict whole; and the MCP renderer, which has its own tests.
"""

from __future__ import annotations

import json
from typing import Any

from api_gateway.schemas.conventions import ConventionListResponse, ConventionResponse
from graph_service.domain.conventions import _row_to_convention

#: Keys the gateway transforms on purpose rather than passes through, each with where it goes.
_TRANSFORMED = {
    # `enrich_list_with_authors` replaces the ids with resolved `authors` in place.
    "author_ids": "authors",
}

_BASE: dict[str, Any] = {
    "fqn": "p1::convention/a-rule",
    "name": "A rule",
    "description": "Body.",
    "severity": "must",
    "category": "architecture",
    "enabled": "true",
    "audience": "authoring",
    "author_ids": json.dumps(["u-1"]),
    "bound_count": 3,
    "content_hash": "h-stored",
}

_CONDITIONS = json.dumps(
    {"operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "services/.*"}]},
)

_SCENARIOS: dict[str, dict[str, Any]] = {
    "entity rule": {"scope": "entity", "binding_conditions": _CONDITIONS},
    "path rule": {"scope": "path", "path_globs": json.dumps(["services/*/src/**"])},
    "project rule with leftover conditions": {
        "scope": "project", "binding_conditions": _CONDITIONS,
    },
    "draft": {"scope": "project", "is_draft": "true", "draft_owner_id": "u-1"},
    "retired": {
        "scope": "project", "enabled": "false",
        "retired_by": "defaults-v3", "superseded_by_fqn": "p1::convention/other",
    },
    "deleted": {
        "scope": "project", "enabled": "false",
        "deleted_at": "2026-09-23T00:00:00+00:00", "deleted_by": "u-1",
    },
    "default slot": {"scope": "project", "seeded_content_hash": "h-seeded"},
}


def _produced() -> dict[str, dict[str, Any]]:
    return {
        label: _row_to_convention({**_BASE, **extra}, {"p1::convention/a-rule": "h-default"})
        for label, extra in _SCENARIOS.items()
    }


def test_every_key_the_producer_returns_is_declared() -> None:
    declared = set(ConventionResponse.model_fields)
    for label, entry in _produced().items():
        undeclared = set(entry) - declared - set(_TRANSFORMED)
        assert not undeclared, (
            f"{label}: graph-service returns {sorted(undeclared)} and ConventionResponse does not "
            "declare it — the listing drops it silently on the way to the UI and the MCP tool"
        )


def test_the_transformed_keys_still_land_somewhere() -> None:
    declared = set(ConventionResponse.model_fields)
    for source, target in _TRANSFORMED.items():
        assert target in declared, f"{source} is transformed into {target}, which is not declared"


def test_the_scenarios_produce_what_they_are_here_for() -> None:
    """The control: a scenario that no longer produces its key tests nothing."""
    produced = _produced()
    assert produced["project rule with leftover conditions"]["contract_issue"], (
        "a project rule carrying conditions no longer reports a contract issue — the scenario "
        "that exercises `contract_issue` has stopped doing so"
    )
    assert produced["entity rule"]["contract_issue"] == ""
    assert all(entry["content_hash"] == "h-stored" for entry in produced.values()), (
        "the listing lost the content hash an edit is signed with"
    )


def test_the_values_survive_serialisation() -> None:
    produced = _produced()
    listing = ConventionListResponse.model_validate(
        {"conventions": list(produced.values())},
    ).model_dump()
    by_scope = {row["scope"]: row for row in listing["conventions"] if row["contract_issue"]}
    assert "project" in by_scope, listing
    assert "binding_conditions" in by_scope["project"]["contract_issue"]
    assert {row["content_hash"] for row in listing["conventions"]} == {"h-stored"}
