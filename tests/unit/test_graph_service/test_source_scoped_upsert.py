"""An upsert never crosses a source boundary, and a title never lies about its own (AF-147).

``upsert_by_title`` matches ``(project_id, type, title)`` exactly. That is the right
idempotency for an agent re-storing its own note, and the wrong identity the moment a
machine picks the titles for entries that come from different places.

On the live base, tickets **10599** and **10622** both produced

    Ticket #10599: <the same title>

so the second distillation upserted over the first ticket's note and the orchestrator
attached a second ``DISTILLED_FROM`` edge to the survivor. The rule "use your own
number" existed only in the prompt handed to the model.

Two write-side rules replace it, and both are tested here with a control case that has
to come out differently:

* the lookup returns the entry for THIS source, and reports rather than hides a
  same-titled entry belonging to another one;
* a ticket-shaped title is corrected from the ``ticket_id`` tag, and the correction is
  handed back to the writer through the same ``fixes`` channel the diagram validator
  uses — a silent repair leaves the next distillation making the same mistake.
"""

from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.rows import TitleAsk, _find_entry_by_title_type
from graph_service.repository import Neo4jRepository

_KN = "graph_service.domain.knowledge.entries"


def _as_repo(fake: object) -> Neo4jRepository:
    """The fake, handed over as the repository it stands in for.

    One cast in one place rather than a `type: ignore` on every call: the fake
    implements the handful of methods these functions use, and pyright cannot learn
    that from a duck.
    """
    return cast("Neo4jRepository", fake)



class _Repo:
    """Answers the title lookup with a fixed candidate list; records every write."""

    def __init__(self, candidates: list[dict[str, Any]] | None = None) -> None:
        self.candidates = candidates or []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        self.queries.append((cypher, dict(params)))
        if "MATCH (k:KnowledgeEntry {project_id: $pid, type: $type, title: $title})" in cypher:
            return self.candidates
        return []

    async def upsert_node(self, label: str, fqn: str, props: dict[str, Any]) -> None:
        self.nodes.append((label, fqn, props))


def _candidate(fqn: str, *, tags: list[str], deleted: bool = False) -> dict[str, Any]:
    return {
        "fqn": fqn,
        "deleted_at": "2026-01-01T00:00:00Z" if deleted else None,
        "tags": json.dumps(tags),
        "work_ref": "",
    }


@pytest.mark.asyncio
class TestTheLookupIsScopedToOneSource:
    async def test_it_returns_the_entry_belonging_to_the_incoming_source(self) -> None:
        repo = _Repo([
            _candidate("other", tags=["ticket_id=10599"]),
            _candidate("mine", tags=["ticket_id=10622"]),
        ])

        found = await _find_entry_by_title_type(
            _as_repo(repo), "p", TitleAsk("T", "note", "", "ticket:10622"),
        )

        assert found.fqn == "mine", (
            "the newest same-titled row is not automatically the right one — the row "
            "for THIS ticket is"
        )
        assert found.blocked_by_source == ""

    async def test_another_source_blocks_the_upsert_and_says_so(self) -> None:
        repo = _Repo([_candidate("theirs", tags=["ticket_id=10599"])])

        found = await _find_entry_by_title_type(
            _as_repo(repo), "p", TitleAsk("T", "note", "", "ticket:10622"),
        )

        assert found.fqn == "", "upserting here is what destroyed 10599's note"
        assert found.blocked_by_source == "ticket:10599"

    async def test_an_unslotted_write_still_upserts_onto_an_unslotted_entry(self) -> None:
        """The control case, and the common one.

        Most knowledge is an agent's own note about the code in front of it. If the
        new rule changed those, it would be a regression wearing a fix's clothes.
        """
        repo = _Repo([_candidate("plain", tags=["architecture"])])

        found = await _find_entry_by_title_type(_as_repo(repo), "p", TitleAsk("T", "note", "", ""))

        assert found.fqn == "plain"

    async def test_an_unslotted_write_does_not_land_on_a_ticket_note(self) -> None:
        repo = _Repo([_candidate("ticket-note", tags=["ticket_id=10599"])])

        found = await _find_entry_by_title_type(_as_repo(repo), "p", TitleAsk("T", "note", "", ""))

        assert found.fqn == ""
        assert found.blocked_by_source == "ticket:10599"

    async def test_no_candidates_at_all_is_not_a_block(self) -> None:
        found = await _find_entry_by_title_type(
            _as_repo(_Repo()), "p", TitleAsk("T", "note", "", "ticket:1"),
        )

        assert found.fqn == ""
        assert found.blocked_by_source == "", (
            '"nothing exists" and "something exists and it is not yours" are different '
            "answers, and only the second one is worth reporting"
        )

    async def test_a_soft_deleted_entry_of_the_same_source_is_still_ours(self) -> None:
        repo = _Repo([_candidate("dead", tags=["ticket_id=10622"], deleted=True)])

        found = await _find_entry_by_title_type(
            _as_repo(repo), "p", TitleAsk("T", "note", "", "ticket:10622"),
        )

        assert (found.fqn, found.was_deleted) == ("dead", True)


@pytest.mark.asyncio
class TestCreateKnowledgeAppliesTheRules:
    async def test_the_second_ticket_does_not_overwrite_the_first(self) -> None:
        """The live pair, replayed: 10622 writing 10599's title must not upsert."""
        repo = _Repo([_candidate("10599-note", tags=["source=redmine", "ticket_id=10599"])])

        with patch(f"{_KN}._upsert_existing_entry", AsyncMock()) as upsert:
            result = await create_knowledge(
                _as_repo(repo), "p", "note", "Ticket #10599: Corefy", "body",
                tags=["source=redmine", "ticket_id=10622"],
                upsert_by_title=True,
            )

        upsert.assert_not_awaited()
        assert repo.nodes, "a fresh entry is created instead"
        assert result["upsert_refused"]["held_by"] == "ticket:10599"
        assert result["upsert_refused"]["wrote"] == "ticket:10622"

    async def test_the_title_is_corrected_from_the_tag_and_reported(self) -> None:
        repo = _Repo()

        result = await create_knowledge(
            _as_repo(repo), "p", "note", "Ticket #10599: Corefy", "body",
            tags=["source=redmine", "ticket_id=10622"],
            upsert_by_title=True,
        )

        assert result["title"].startswith("Ticket #10622:")
        assert any(f.get("rule") == "source_title" for f in result["fixes"]), (
            "the writer has to be told, or the next distillation repeats it"
        )
        _label, _fqn, props = repo.nodes[-1]
        assert props["title"].startswith("Ticket #10622:"), (
            "the corrected title is what gets STORED — it is the upsert key"
        )

    async def test_the_corrected_title_is_what_the_lookup_uses(self) -> None:
        """Order matters: correct first, then look up.

        Looking up the wrong title first would find 10599's note and upsert onto it —
        the correction would arrive after the damage.
        """
        repo = _Repo()

        await create_knowledge(
            _as_repo(repo), "p", "note", "Ticket #10599: Corefy", "body",
            tags=["ticket_id=10622"], upsert_by_title=True,
        )

        lookups = [
            params for cypher, params in repo.queries
            if "type: $type, title: $title" in cypher
        ]
        assert lookups and lookups[0]["title"].startswith("Ticket #10622:")

    async def test_an_ordinary_note_gets_no_refusal_and_no_correction(self) -> None:
        """The control case: nothing about an ordinary write changes."""
        repo = _Repo()

        result = await create_knowledge(
            _as_repo(repo), "p", "note", "Curator merge gate", "body",
            tags=["curator"], upsert_by_title=True,
        )

        assert "upsert_refused" not in result
        assert result["title"] == "Curator merge gate"
        assert result["fixes"] == []


@pytest.mark.asyncio
class TestAnAssemblyKeepsEverySlotItAbsorbed:
    """A merged entry occupies every absorbed ticket's slot (found live 2026-08-20).

    `merge_knowledge` unions tags, so an entry built out of several ticket notes carries
    several `ticket_id` tags — 12 such entries live, one with 62. Matching the candidate
    on a single key would send the next distillation of an absorbed ticket off to create
    a duplicate beside the assembly, which is the defect this rule prevents, inverted.
    """

    ASSEMBLY = ["source=redmine", "ticket_id=10415", "ticket_id=10025"]

    async def test_a_distillation_of_an_absorbed_ticket_finds_it(self) -> None:
        repo = _Repo([_candidate("assembly", tags=self.ASSEMBLY)])

        found = await _find_entry_by_title_type(
            _as_repo(repo), "p", TitleAsk("T", "note", "", "ticket:10025"),
        )

        assert found.fqn == "assembly"

    async def test_an_unrelated_ticket_is_still_blocked(self) -> None:
        """The control case: absorbing tickets does not make it everybody's entry."""
        repo = _Repo([_candidate("assembly", tags=self.ASSEMBLY)])

        found = await _find_entry_by_title_type(
            _as_repo(repo), "p", TitleAsk("T", "note", "", "ticket:99999"),
        )

        assert found.fqn == ""
        assert "ticket:10025" in found.blocked_by_source
