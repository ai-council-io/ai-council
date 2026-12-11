"""Recording an entry's cited files after the fact (AM-10.1).

The hook that knows which files a session touched learns the entry's FQN only once the entry
exists, so provenance arrives a moment after the write. That is why this is a separate RPC and
not a field on the content-update path: provenance is excluded from `knowledge_content_hash`
(ADR-053) because it describes how an entry came to be rather than what it says, and routing a
metadata write through the content path would put identity within reach of it.

The behaviour that carries the most weight here is `only_if_absent`. An agent that passed
`cited_files` explicitly knew something the session log does not — it may be writing about a
subsystem it never opened — and a backfill landing a second later must not overwrite that.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from graph_service.domain.knowledge.entries import Citation
from graph_service.domain.knowledge.provenance_links import record_knowledge_provenance
from graph_service.domain.provenance import (
    BASIS_CITED,
    BASIS_SESSION_WINDOW,
    MAX_CITED_FILES,
    PROVENANCE_BASIS,
    PROVENANCE_FILES,
    PROVENANCE_SOURCE,
)
from graph_service.repository import Neo4jRepository


class FakeRepo:
    """Records the queries and returns whatever the test seeded."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows if rows is not None else [{"fqn": FQN, "entry_fqn": FQN, PROVENANCE_FILES: None}]
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((cypher, params))
        return self._rows

    @property
    def writes(self) -> list[dict[str, Any]]:
        return [params for cypher, params in self.calls if "SET" in cypher]


FQN = "proj::knowledge/note/abc"
PROJECT = "a1000000-0000-4000-8000-000000000001"


async def _record(
    repo: FakeRepo, *, cited_files: list[str], basis: str = BASIS_CITED, **kwargs: Any,
) -> dict[str, Any]:
    """Call under test, with the one cast the fake needs.

    `FakeRepo` implements the two methods this function touches, not the whole
    `Neo4jRepository` surface. Casting once here keeps every call site readable instead of
    scattering ten `type: ignore`s.
    """
    return await record_knowledge_provenance(
        cast("Neo4jRepository", repo), PROJECT, FQN, citation=Citation(cited_files, basis=basis), **kwargs,
    )


class TestTheWrite:
    async def test_files_are_recorded_on_the_entry(self) -> None:
        repo = FakeRepo()
        result = await _record(repo, cited_files=["b.py", "a.py"])
        assert result["recorded"] is True
        assert result["cited_files"] == ["a.py", "b.py"]
        props = repo.writes[0]["props"]
        assert json.loads(props[PROVENANCE_FILES]) == ["a.py", "b.py"]

    async def test_the_default_source_is_session(self) -> None:
        repo = FakeRepo()
        await _record(repo, cited_files=["a.py"])
        assert repo.writes[0]["props"][PROVENANCE_SOURCE] == "session"

    async def test_a_named_source_is_kept(self) -> None:
        repo = FakeRepo()
        await _record(repo, cited_files=["a.py"], source="mr")
        assert repo.writes[0]["props"][PROVENANCE_SOURCE] == "mr"

    async def test_the_cap_is_enforced_here_too(self) -> None:
        repo = FakeRepo()
        await _record(repo, cited_files=[f"f{i:03d}.py" for i in range(120)],
        )
        stored = json.loads(repo.writes[0]["props"][PROVENANCE_FILES])
        assert len(stored) == MAX_CITED_FILES

    async def test_a_missing_entry_is_reported_not_created(self) -> None:
        """A backfill must never conjure a node: the hook fires on a tool response, and a
        renamed or already-deleted entry would otherwise reappear as an empty husk."""
        repo = FakeRepo(rows=[])
        result = await _record(repo, cited_files=["a.py"])
        assert "error" in result
        assert repo.writes == []


class TestOnlyIfAbsent:
    async def test_existing_files_are_kept(self) -> None:
        repo = FakeRepo(rows=[{"fqn": FQN, "entry_fqn": FQN, PROVENANCE_FILES: json.dumps(["chosen.py"])}])
        result = await _record(repo, cited_files=["derived.py"], only_if_absent=True)
        assert result["recorded"] is False
        assert result["cited_files"] == ["chosen.py"]
        assert repo.writes == []

    async def test_an_absent_list_is_filled(self) -> None:
        repo = FakeRepo(rows=[{"fqn": FQN, "entry_fqn": FQN, PROVENANCE_FILES: None}])
        result = await _record(repo, cited_files=["derived.py"], only_if_absent=True)
        assert result["recorded"] is True
        assert json.loads(repo.writes[0]["props"][PROVENANCE_FILES]) == ["derived.py"]

    async def test_an_empty_stored_list_counts_as_absent(self) -> None:
        """`"[]"` is what `create_knowledge` writes when the caller said nothing, so treating
        it as a deliberate "cites nothing" would make the backfill a no-op for every entry."""
        repo = FakeRepo(rows=[{"fqn": FQN, "entry_fqn": FQN, PROVENANCE_FILES: "[]"}])
        result = await _record(repo, cited_files=["derived.py"], only_if_absent=True)
        assert result["recorded"] is True

    async def test_without_the_flag_an_explicit_write_overwrites(self) -> None:
        repo = FakeRepo(rows=[{"fqn": FQN, "entry_fqn": FQN, PROVENANCE_FILES: json.dumps(["old.py"])}])
        result = await _record(repo, cited_files=["new.py"], only_if_absent=False)
        assert result["recorded"] is True
        assert json.loads(repo.writes[0]["props"][PROVENANCE_FILES]) == ["new.py"]


class TestTheBasisTravelsWithTheFiles:
    """Files the writing session touched are not the files a claim rests on (2026-10-28).

    The knowledge-provenance hook sends the files a session touched since its previous write.
    They were stored exactly like an author's citation, and the uncommitted-work mark read them
    as the files the entry is about: a note on branch visibility was marked as describing
    uncommitted work in two documents its session had edited for another task.
    """

    async def test_the_hook_s_window_is_recorded_as_a_window(self) -> None:
        repo = FakeRepo()
        result = await _record(repo, cited_files=["a.py"], basis=BASIS_SESSION_WINDOW)
        assert repo.writes[0]["props"][PROVENANCE_BASIS] == BASIS_SESSION_WINDOW
        assert result["basis"] == BASIS_SESSION_WINDOW

    async def test_a_citation_is_recorded_as_cited(self) -> None:
        repo = FakeRepo()
        result = await _record(repo, cited_files=["a.py"], basis=BASIS_CITED)
        assert repo.writes[0]["props"][PROVENANCE_BASIS] == BASIS_CITED
        assert result["basis"] == BASIS_CITED

    async def test_an_unknown_basis_is_not_stored_as_either_claim(self) -> None:
        """A basis this version does not know is neither: stored as `cited` it would mark the
        entry as describing work in those files, which nobody said. The files are still kept —
        they are what was sent — and the entry reads as one of unknown basis."""
        repo = FakeRepo()
        result = await _record(repo, cited_files=["a.py"], basis="guess")
        assert PROVENANCE_BASIS not in repo.writes[0]["props"]
        assert result["basis"] == ""


class TestEmptyInput:
    @pytest.mark.parametrize("files", [[], ["  "], ["", "   "]])
    async def test_nothing_usable_writes_nothing(self, files: list[str]) -> None:
        """Recording `[]` is the positive claim "this entry rests on no files", which stops the
        freshness check asking again. Silence has to stay silence.
        """
        repo = FakeRepo()
        result = await _record(repo, cited_files=files)
        assert result["recorded"] is False
        assert repo.writes == []
