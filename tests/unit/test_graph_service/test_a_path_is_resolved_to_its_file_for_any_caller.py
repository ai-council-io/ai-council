"""`ResolveFilePaths`: the file a path names, resolved the way every path road resolves it (ADR-186).

``brief_me_on`` held its own resolver in rag-service — one Cypher over the base graph matching a
target against every entity's FQN (``ENDS WITH``, ``CONTAINS``) — so it answered a path by
different rules than the hook and ``check_conventions_before_editing``: it never read the reader's
branch layers or the project's repository roots, and an absolute path from a checkout not named
after its repository (``…/ai_council`` holding ``ai-council``) matched nothing. Measured
2026-09-30: the same path found the file on the hook's road and "could not resolve" on the brief's.

The double answers only `file_scope`'s two resolution queries, the way Neo4j answers them, so an
RPC that resolved a path any other way would find nothing here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ResolveFilePathsRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope, repo_roots
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status
from grpclib.exceptions import GRPCError

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"
GZIP = "services/auth/src/main/java/org/acme/Gzip.java"


class _Repo:
    """Files by (layer, stored path); resolution only through `file_scope`'s two queries."""

    def __init__(self, files: list[tuple[str, str]]) -> None:
        self.files = files

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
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


@pytest.fixture(autouse=True)
def _roots(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _lookup(_host: str, _project_id: str) -> tuple[str, ...]:
        return ("ai-council", "billing")

    monkeypatch.setattr(repo_roots, "repo_roots", _lookup)


async def _resolve(repo: _Repo, *paths: str, branch: str = "") -> dict[str, Any]:
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]
    response = await servicer.resolve_file_paths(
        ResolveFilePathsRequest(project_id=PID, paths=list(paths), branch=branch),
    )
    return json.loads(response.json_payload)


@pytest.mark.asyncio
async def test_a_path_from_the_root_names_the_file_and_an_absolute_path_names_none() -> None:
    """The end of an absolute path is not evidence: `mcp_server.caller_paths` asked git before this."""
    repo = _Repo([(PID, f"ai-council/{GZIP}")])

    answer = await _resolve(repo, GZIP, f"/home/dev/projects/ai_council/{GZIP}")

    expected = {"fqn": f"{PID}::file/ai-council/{GZIP}", "path": f"ai-council/{GZIP}", "layer": PID}
    assert answer["files"] == {GZIP: expected, f"/home/dev/projects/ai_council/{GZIP}": None}
    assert answer["ambiguous"] == {}


@pytest.mark.asyncio
async def test_a_path_naming_no_file_is_answered_null_not_left_out() -> None:
    """Every path asked is in the answer: a missing key would be indistinguishable from a
    dropped one."""
    answer = await _resolve(_Repo([(PID, f"ai-council/{GZIP}")]), "services/nowhere.py")

    assert answer["files"] == {"services/nowhere.py": None}
    assert answer["ambiguous"] == {}


@pytest.mark.asyncio
async def test_a_path_two_repositories_share_names_none_and_says_which() -> None:
    """``choose_files`` refuses a tie rather than pick; the caller is told the candidates, so it
    can ask again from the project root instead of reading a guess."""
    repo = _Repo([(PID, f"ai-council/{GZIP}"), (PID, f"billing/{GZIP}")])

    answer = await _resolve(repo, GZIP)

    assert answer["files"] == {GZIP: None}
    assert answer["ambiguous"] == {GZIP: [f"ai-council/{GZIP}", f"billing/{GZIP}"]}


@pytest.mark.asyncio
async def test_the_project_root_spelling_picks_one_of_them() -> None:
    """The control for the tie above: the same two files, named unambiguously."""
    repo = _Repo([(PID, f"ai-council/{GZIP}"), (PID, f"billing/{GZIP}")])

    answer = await _resolve(repo, f"billing/{GZIP}")

    assert answer["files"][f"billing/{GZIP}"]["path"] == f"billing/{GZIP}"
    assert answer["ambiguous"] == {}


@pytest.mark.asyncio
async def test_a_file_only_the_branch_has_is_found_in_the_branch_layer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from graph_service.domain import visibility

    async def _layers(*_a: Any, **_k: Any) -> list[visibility.ReadLayer]:  # noqa: ANN401
        return [visibility.ReadLayer(scope=PID, kind="base"),
                visibility.ReadLayer(scope=OVERLAY, kind="branch", branch="feat/x")]

    monkeypatch.setattr(visibility, "read_layers", _layers)
    new_on_branch = "services/auth/src/main/java/org/acme/GzipStream.java"
    repo = _Repo([(PID, f"ai-council/{GZIP}"), (OVERLAY, f"ai-council/{GZIP}"),
                  (OVERLAY, f"ai-council/{new_on_branch}")])

    answer = await _resolve(repo, GZIP, new_on_branch, branch="feat/x")

    assert answer["files"][new_on_branch]["layer"] == OVERLAY
    # A file the base holds too answers with the base's identity, as the hook's road names it.
    assert answer["files"][GZIP]["fqn"] == f"{PID}::file/ai-council/{GZIP}"
    unscoped = await _resolve(repo, new_on_branch)
    assert unscoped["files"] == {new_on_branch: None}, (
        "the control: without the branch, the branch's file is not the reader's"
    )


@pytest.mark.asyncio
async def test_a_request_with_no_project_is_refused() -> None:
    servicer = GraphServiceImpl(repository=_Repo([]), audit=NullAuditEmitter())  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as refused:
        await servicer.resolve_file_paths(ResolveFilePathsRequest(paths=[GZIP]))

    assert refused.value.status == Status.INVALID_ARGUMENT
