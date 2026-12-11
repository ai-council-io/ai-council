"""Files named by the writer must be recorded whichever branch the write takes.

`store_knowledge` always sends `upsert_by_title: True` (`knowledge_tool.py`), so one call
reaches the graph by one of two roads: a fresh entry, or an update of the entry that already
answers to that (project, type, title). The first road carries provenance into the node props;
the second one dropped it on the floor.

Nothing failed when it did. `_upsert_existing_entry` delegates to `update_knowledge`, whose
contract deliberately carries no provenance (ADR-053 keeps it out of the content hash), so the
files simply had nowhere to go. And the `knowledge-provenance` hook, which fills the silent
case in from session activity, stands down precisely here — it checks whether the caller passed
`cited_files` and does nothing when they did, on the correct reasoning that a deliberate
citation must beat an automatic one. So the agent did the right thing, the citation went
nowhere, and no layer reported a problem.

The check is derived from the PRODUCER rather than from a list of fields: the same call is run
down both roads and required to leave the same trace. A test that asserted "the upsert branch
passes `cited_files`" would be written by the same hand that forgot to pass it, and would be
satisfied by a parameter that goes on to be ignored.
"""

from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.knowledge import provenance_links
from graph_service.domain.knowledge.entries import Citation, create_knowledge
from graph_service.repository import Neo4jRepository

_KN = "graph_service.domain.knowledge.entries"

#: What the writer names. Two paths so a single-element slip is visible.
_CITED = ["services/graph-service/src/graph_service/domain/knowledge.py", "docs/setup-guide.md"]


def _as_repo(fake: object) -> Neo4jRepository:
    return cast("Neo4jRepository", fake)


class _Repo:
    """Answers the title lookup and the provenance read; records every write."""

    def __init__(self, candidates: list[dict[str, Any]] | None = None) -> None:
        self.candidates = candidates or []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        self.queries.append((cypher, dict(params)))
        if "MATCH (k:KnowledgeEntry {project_id: $pid, type: $type, title: $title})" in cypher:
            return self.candidates
        if cypher == provenance_links.READ_PROVENANCE_FILES_CYPHER:
            # The entry exists and has never been cited — the state a first citation lands on.
            return [{"fqn": params.get("fqn"), "entry_fqn": params.get("fqn"), "provenance_files": None}]
        if cypher == provenance_links.SET_PROVENANCE_CYPHER:
            return [{"fqn": params.get("fqn")}]
        return []

    async def upsert_node(self, label: str, fqn: str, props: dict[str, Any]) -> None:
        self.nodes.append((label, fqn, props))

    def files_recorded(self) -> set[str]:
        """Every path this repository was told to store, by whichever road it arrived.

        Reads the two places provenance can land — the node props of a fresh write and the
        dedicated provenance SET — so the assertion does not have to know which branch ran.

        Returned as a SET on purpose. `provenance_props` normalises the list, and order is
        not something the producer promises; requiring it would be the test asserting more
        than the code claims, which is how a green check starts depending on an accident.
        """
        found: list[str] = []
        for _label, _fqn, props in self.nodes:
            found.extend(json.loads(props.get("provenance_files") or "[]"))
        for cypher, params in self.queries:
            if cypher != provenance_links.SET_PROVENANCE_CYPHER:
                continue
            props = cast("dict[str, Any]", params.get("props") or {})
            found.extend(json.loads(props.get("provenance_files") or "[]"))
        return set(found)


def _candidate(fqn: str) -> dict[str, Any]:
    return {"fqn": fqn, "deleted_at": None, "tags": json.dumps([]), "work_ref": ""}


@pytest.mark.asyncio
class TestACitationSurvivesBothRoads:
    async def test_a_fresh_entry_records_the_files(self) -> None:
        """The control. This road already worked; without it the pair proves nothing."""
        repo = _Repo()

        await create_knowledge(
            _as_repo(repo), "p", "note", "A title nobody holds", "body",
            upsert_by_title=True, citation=Citation(list(_CITED)),
        )

        assert repo.files_recorded() == set(_CITED)

    async def test_an_upsert_over_an_existing_entry_records_them_too(self) -> None:
        """Same call, same input, other road — and the same trace is owed."""
        repo = _Repo([_candidate("p/knowledge/note/held")])

        with patch(f"{_KN}._upsert_existing_entry", AsyncMock(return_value={"fqn": "held"})):
            await create_knowledge(
                _as_repo(repo), "p", "note", "A title someone holds", "body",
                upsert_by_title=True, citation=Citation(list(_CITED)),
            )

        assert repo.files_recorded() == set(_CITED), (
            "the writer named these files and the upsert road dropped them; the provenance "
            "hook does not cover this case either, because it stands down when the caller "
            "cited files explicitly"
        )

    async def test_naming_no_files_writes_no_citation_on_either_road(self) -> None:
        """The opposite input, so a version that always writes something cannot pass.

        An empty list is not "no opinion" — recording it would assert that the entry rests on
        no files, which tells the freshness check to stop asking.
        """
        fresh = _Repo()
        await create_knowledge(
            _as_repo(fresh), "p", "note", "Uncited and new", "body", upsert_by_title=True,
        )

        held = _Repo([_candidate("p/knowledge/note/held")])
        with patch(f"{_KN}._upsert_existing_entry", AsyncMock(return_value={"fqn": "held"})):
            await create_knowledge(
                _as_repo(held), "p", "note", "Uncited and held", "body", upsert_by_title=True,
            )

        assert fresh.files_recorded() == set()
        assert held.files_recorded() == set()
