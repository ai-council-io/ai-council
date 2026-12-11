"""Every field the convention decoder reads is asked for by both read projections.

`_row_to_convention` turns a row into what the Conventions page, `list_conventions` and the
detail view show. A key it reads that the projection never asked for arrives absent, and the
decoder fills a plausible default — the AF-31 shape one label over, where nothing fails and the
answer is simply wrong. Measured 2026-09-23 on the first path rule this project ever held:
`path_globs` was projected only by the DELIVERY query, so the listing and the detail view decoded
it as `[]`, and `binds_nothing` — computed from it — marked a rule that was being delivered as
one that reaches nothing. That is the "a path rule looks dead" complaint of the ADR-140 incident,
reproduced at the listing (`list_conventions` printed `binds_nothing="true"` beside it).

The population is DERIVED, not listed: the decoder runs on a row that records every key it
reads, so a field the decoder learns next month is held here without anyone editing this file.

What it does not see: a key read under a name the projection spells differently on purpose, and
whether the node actually carries the property — that is the writer's half.
"""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    GET_CONVENTION_CYPHER,
    LIST_CONVENTIONS_CYPHER,
    _row_to_convention,
)

#: What the listing leaves out, and why. A key here is a decision, not an oversight.
LISTING_OMITS = {
    # The listing is the light read for a whole project; the entities a rule binds are read
    # on the detail view (GET_CONVENTION_CYPHER collects them), and the listing carries the
    # count alone.
    "bound_entities",
}


class _RecordingRow(dict):  # type: ignore[type-arg]
    """An empty row that remembers every key the decoder asked it for."""

    def __init__(self) -> None:
        super().__init__()
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        self.read.add(key)
        return default

    def __getitem__(self, key: str) -> Any:
        self.read.add(key)
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        self.read.add(str(key))
        return False


def _keys_the_decoder_reads() -> set[str]:
    row = _RecordingRow()
    _row_to_convention(row, {})
    return row.read


def _projects(cypher: str, key: str) -> bool:
    return re.search(rf"\bAS {re.escape(key)}\b", cypher) is not None


def test_the_recording_sees_the_fields_known_to_be_read() -> None:
    """The control: a recording that stopped seeing reads would pass both tests below empty."""
    assert {"fqn", "scope", "path_globs", "binding_conditions"} <= _keys_the_decoder_reads()


def test_the_listing_asks_for_every_field_the_decoder_reads() -> None:
    missing = sorted(
        key for key in _keys_the_decoder_reads() - LISTING_OMITS
        if not _projects(LIST_CONVENTIONS_CYPHER, key)
    )

    assert missing == [], f"LIST_CONVENTIONS_CYPHER never asks for {missing}"


def test_the_detail_view_asks_for_every_field_the_decoder_reads() -> None:
    missing = sorted(
        key for key in _keys_the_decoder_reads()
        if not _projects(GET_CONVENTION_CYPHER, key)
    )

    assert missing == [], f"GET_CONVENTION_CYPHER never asks for {missing}"


@pytest.mark.asyncio
async def test_the_create_answer_carries_the_globs_it_stored() -> None:
    """The create answer is built by hand (`_convention_response`), not decoded from a read, so it
    is held on its own: without the globs the gateway's schema default answers `[]` for them."""
    globs = ["services/mcp-server/src/mcp_server/tools/**"]
    repo = MagicMock()
    repo.query = AsyncMock(return_value=[])
    repo.create_node_if_absent = AsyncMock(return_value=True)

    result = await conventions.create_convention(
        repo, "11111111-1111-1111-1111-111111111111", name="a path rule", description="d",
        scope="path", path_globs=globs, author_ids=["u1"],
    )

    assert result["path_globs"] == globs
    assert repo.create_node_if_absent.await_args.args[2]["path_globs"], "stored with the globs"


def test_a_path_rule_decoded_from_the_listing_is_not_called_dead() -> None:
    """The consequence the projection gap produced, stated on the decoder itself: with its globs
    present, a path rule is a rule that reaches something."""
    entry = _row_to_convention(
        {"fqn": "p::convention/r", "name": "r", "scope": "path",
         "path_globs": '["services/mcp-server/src/mcp_server/tools/**"]'},
        {},
    )

    assert entry["path_globs"] == ["services/mcp-server/src/mcp_server/tools/**"]
    assert entry["binds_nothing"] is False
