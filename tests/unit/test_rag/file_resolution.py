"""graph-service's answer to ResolveFilePaths, produced by graph-service itself — for rag doubles.

`BriefingHandler` asks it before resolving a target any other way (ADR-186). A double of the
brief's graph stub that wrote the answer by hand would restate the servicer's shape and drift from
it, so the answer is the REAL handler's, run over a graph that holds exactly the files a test names
and answers only `file_scope`'s two resolution queries, the way Neo4j answers them. The repository
roots are none: a test that needs them names the file as stored.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, ResolveFilePathsRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope
from graph_service.servicer import GraphServiceImpl


class _Files:
    """``(layer, stored path)`` pairs; a file's FQN is ``<layer>::file/<stored path>``."""

    def __init__(self, files: tuple[tuple[str, str], ...]) -> None:
        self.files = files

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher not in (file_scope.PATH_FILES_CYPHER, file_scope.PATH_SUFFIX_FILES_CYPHER):
            return []
        rows = []
        for want in params["wanted"]:
            for layer, stored in self.files:
                fqn = f"{layer}::file/{stored}"
                named = (
                    stored in want["spellings"] if cypher == file_scope.PATH_FILES_CYPHER
                    else fqn.endswith(want["suffix"])
                )
                if named and layer in params["pids"]:
                    rows.append({"path": want["path"], "layer": layer, "fqn": fqn,
                                 "stored": stored, "modules": []})
        return rows


def names_files(*files: tuple[str, str]) -> AsyncMock:
    """A `resolve_file_paths` for a stub double whose graph holds ``files`` and nothing else."""
    graph = _Files(files)

    async def _no_roots(*_a: Any, **_k: Any) -> tuple[str, ...]:  # noqa: ANN401
        return ()

    async def _answer(request: ResolveFilePathsRequest, **_kwargs: Any) -> DomainJsonResponse:  # noqa: ANN401
        servicer = GraphServiceImpl(repository=graph, audit=NullAuditEmitter())  # type: ignore[arg-type]
        with patch("graph_service.domain.repo_roots.repo_roots", _no_roots):
            return await servicer.resolve_file_paths(request)

    return AsyncMock(side_effect=_answer)


def names_no_file() -> AsyncMock:
    """A `resolve_file_paths` for a graph that holds no file: every path answers ``null``."""
    return names_files()
