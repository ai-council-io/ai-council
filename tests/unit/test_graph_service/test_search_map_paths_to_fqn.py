"""``map_paths_to_fqn`` — the path road the workspace diff enrichment reads through (ADR-034).

The lookup `task-workspace-service.EnrichTaskDiff` chains for every changed file: a path in, the
entities the graph holds for it out, and — when it holds none — the empty list that sends the
caller to its provisional-binding phase.

The double here answers ONLY `file_scope`'s queries, the way Neo4j would (a stored spelling, or the
FQN-suffix fallback), so a version that resolved a path any other way finds nothing. That is not a
stylistic choice: between T-WD-002 and 2026-10-16 this function had a resolver of its own — exact
equality against ``:File.path`` — and a double answering `MAP_PATHS_TO_FQN_CYPHER` proved it worked
while every changed file of every project that stores paths with a repository segment came back
"not in the graph" (`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`).

The discriminating input is therefore the one every test below uses: the file is STORED with its
repository segment and ASKED without one.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import MapPathsToFqnRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope, repo_roots
from graph_service.domain.search import map_paths_to_fqn
from graph_service.servicer import GraphServiceImpl

PID = "p1"
REPO = "keycloak"
#: What a task's machine sends: a path from the repository root.
ASKED = "services/src/main/java/org/keycloak/encoding/GzipResourceEncodingProvider.java"
#: What the project stores. The repository segment is the whole difference.
STORED = f"{REPO}/{ASKED}"
FILE_FQN = f"{PID}::java_file/{STORED}"
MODULE_FQN = f"{PID}::java_module/{STORED}"
CLASS_FQN = f"{PID}::java_class/org.keycloak.encoding.GzipResourceEncodingProvider"
METHOD_FQN = f"{CLASS_FQN}.getEncodedStream"


class _Graph:
    """The files this graph holds, by their STORED path, each with its module and contents.

    Answers the resolver's two queries and the contents walk; everything else is empty. A second
    file under the same relative path in another repository is how a tie is set up.
    """

    def __init__(self, files: dict[str, tuple[str, str, list[str]]]) -> None:
        #: stored path -> (file fqn, module fqn, contained fqns)
        self.files = files

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == file_scope.PATH_FILES_CYPHER:
            return [
                self._row(want["path"], stored)
                for want in params["wanted"]
                for stored in self.files
                if stored in want["spellings"]
            ]
        if cypher == file_scope.PATH_SUFFIX_FILES_CYPHER:
            return [
                self._row(want["path"], stored)
                for want in params["wanted"]
                for stored, (fqn, _module, _contents) in self.files.items()
                if fqn.endswith(want["suffix"])
            ]
        if cypher == file_scope.LAYER_CONTENTS_CYPHER:
            by_start: dict[str, list[str]] = {}
            for fqn, module, contents in self.files.values():
                for start in (fqn, module):
                    by_start[start] = [start, *contents]
            return [
                {"start": start, "fqns": by_start[start]}
                for start in params["fqns"] if start in by_start
            ]
        return []

    def _row(self, asked: str, stored: str) -> dict[str, Any]:
        fqn, module, _contents = self.files[stored]
        return {"path": asked, "layer": PID, "fqn": fqn, "stored": stored, "modules": [module]}


def _keycloak() -> _Graph:
    return _Graph({STORED: (FILE_FQN, MODULE_FQN, [CLASS_FQN, METHOD_FQN])})


@pytest.fixture(autouse=True)
def _roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """state-service names this project's one repository — what joins the two spellings."""

    async def _lookup(_host: str, _project_id: str) -> tuple[str, ...]:
        return (REPO,)

    monkeypatch.setattr(repo_roots, "repo_roots", _lookup)


class TestMapPathsToFqnDomain:
    @pytest.mark.asyncio
    async def test_empty_paths_short_circuits(self) -> None:
        repo = MagicMock()
        repo.query = AsyncMock(return_value=[])

        assert await map_paths_to_fqn(repo, PID, []) == {"entries": []}  # type: ignore[arg-type]
        repo.query.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_path_from_the_repository_root_finds_a_file_stored_with_its_repository(
        self,
    ) -> None:
        """The measured case. On the broken version every field below was empty."""
        result = await map_paths_to_fqn(_keycloak(), PID, [ASKED], repo_roots=(REPO,))  # type: ignore[arg-type]

        entry = result["entries"][0]
        assert entry["path"] == ASKED, "the caller's own spelling is the key it reads back by"
        assert entry["stored_path"] == STORED
        assert set(entry["fqns"]) == {MODULE_FQN, FILE_FQN, CLASS_FQN, METHOD_FQN}
        assert entry["ambiguous"] == []

    @pytest.mark.asyncio
    async def test_the_file_and_its_modules_come_first(self) -> None:
        """Modules before contents, as `FileAnchor.fqns` orders them: the richest name first."""
        result = await map_paths_to_fqn(_keycloak(), PID, [ASKED], repo_roots=(REPO,))  # type: ignore[arg-type]

        assert result["entries"][0]["fqns"][:2] == [MODULE_FQN, FILE_FQN]

    @pytest.mark.asyncio
    async def test_a_path_the_graph_does_not_hold_stays_empty(self) -> None:
        """The control: a brand-new file must still reach the provisional phase (ADR-034)."""
        result = await map_paths_to_fqn(
            _keycloak(),  # type: ignore[arg-type]
            PID, ["services/src/main/java/org/keycloak/NotWrittenYet.java"],
            repo_roots=(REPO,),
        )

        entry = result["entries"][0]
        assert entry["fqns"] == []
        assert entry["stored_path"] == ""
        assert entry["ambiguous"] == []

    @pytest.mark.asyncio
    async def test_a_path_two_repositories_both_hold_is_undecided_and_says_which(self) -> None:
        """A tie answers nothing, and names the files it could be — never the first row.

        Without the names this is indistinguishable from "the graph has no such file", and the
        reader is told the opposite of what is true: the graph has two.
        """
        other = f"other-repo/{ASKED}"
        graph = _Graph({
            STORED: (FILE_FQN, MODULE_FQN, [CLASS_FQN]),
            other: (f"{PID}::java_file/{other}", f"{PID}::java_module/{other}", []),
        })

        result = await map_paths_to_fqn(graph, PID, [ASKED], repo_roots=(REPO, "other-repo"))  # type: ignore[arg-type]

        entry = result["entries"][0]
        assert entry["fqns"] == []
        assert entry["stored_path"] == ""
        assert entry["ambiguous"] == sorted([STORED, other])

    @pytest.mark.asyncio
    async def test_cosmetic_spellings_reach_the_same_file(self) -> None:
        """``./`` and a trailing slash are trimmed by the resolver, for every road at once."""
        result = await map_paths_to_fqn(_keycloak(), PID, [f"./{ASKED}"], repo_roots=(REPO,))  # type: ignore[arg-type]

        entry = result["entries"][0]
        assert entry["path"] == f"./{ASKED}", "the answer is keyed by what the caller sent"
        assert entry["stored_path"] == STORED

    @pytest.mark.asyncio
    async def test_a_repeated_path_is_asked_once_and_answered_once(self) -> None:
        result = await map_paths_to_fqn(_keycloak(), PID, [ASKED, ASKED], repo_roots=(REPO,))  # type: ignore[arg-type]

        assert [entry["path"] for entry in result["entries"]] == [ASKED]

    @pytest.mark.asyncio
    async def test_a_mixed_batch_answers_each_path_on_its_own(self) -> None:
        unknown = "services/src/main/java/org/keycloak/NotWrittenYet.java"

        result = await map_paths_to_fqn(_keycloak(), PID, [ASKED, unknown], repo_roots=(REPO,))  # type: ignore[arg-type]

        assert [entry["path"] for entry in result["entries"]] == [ASKED, unknown]
        assert result["entries"][0]["fqns"]
        assert result["entries"][1]["fqns"] == []


class TestMapPathsToFqnServicer:
    @pytest.mark.asyncio
    async def test_servicer_returns_the_typed_response_with_every_field(self) -> None:
        """Typed, not DomainJsonResponse — and every key the domain produced is on the wire.

        `stored_path` and `ambiguous` are the two the caller cannot do without: one is what a
        path-keyed read must use, the other is the difference between "no such file" and "two".
        """
        servicer = GraphServiceImpl(repository=_keycloak(), audit=NullAuditEmitter())  # type: ignore[arg-type]

        resp = await servicer.map_paths_to_fqn(
            MapPathsToFqnRequest(project_id=PID, paths=[ASKED]),
        )

        assert len(resp.entries) == 1
        entry = resp.entries[0]
        assert entry.path == ASKED
        assert entry.stored_path == STORED
        assert set(entry.fqns) == {MODULE_FQN, FILE_FQN, CLASS_FQN, METHOD_FQN}
        assert list(entry.ambiguous) == []

    @pytest.mark.asyncio
    async def test_servicer_empty_paths(self) -> None:
        repo = MagicMock()
        repo.query = AsyncMock(return_value=[])
        servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())

        resp = await servicer.map_paths_to_fqn(
            MapPathsToFqnRequest(project_id=PID, paths=[]),
        )

        assert list(resp.entries) == []
        repo.query.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_servicer_asks_state_service_for_this_project_s_repository_roots(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Without the roots the two spellings cannot be joined, so the road must read them."""
        asked: list[str] = []

        async def _lookup(_host: str, project_id: str) -> tuple[str, ...]:
            asked.append(project_id)
            return (REPO,)

        monkeypatch.setattr(repo_roots, "repo_roots", _lookup)
        servicer = GraphServiceImpl(repository=_keycloak(), audit=NullAuditEmitter())  # type: ignore[arg-type]

        await servicer.map_paths_to_fqn(MapPathsToFqnRequest(project_id=PID, paths=[ASKED]))

        assert asked == [PID]
