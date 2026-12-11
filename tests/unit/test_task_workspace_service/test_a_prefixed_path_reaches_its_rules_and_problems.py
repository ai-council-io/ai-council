"""A changed file whose project stores paths with a repository segment gets its rules and problems.

The measured failure, 2026-10-16, keycloak task `884f31a6…`
(`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`): the agent added Javadoc to
``services/src/…/GzipResourceEncodingProvider.java``, the graph held that file as
``keycloak/services/…``, and `EnrichTaskDiff` answered `provisional: true`, zero conventions,
zero problems, zero reach — which the panel rendered as "no new smells · reaches nothing else in
the graph". A rule WAS bound to the class.

Why `test_enrich_task_diff.py` could not catch it, and why this file exists beside it: that suite
hands the servicer a `MapPathsToFqnResponse` built by hand, so its `fqns` are whatever its author
typed. The author of a fixture cannot contradict the belief the fixture stands for — so here
`graph.map_paths_to_fqn` is the REAL `GraphServiceImpl.map_paths_to_fqn` over a double of Neo4j,
and everything the enrichment then reads is keyed by what that producer actually emitted: the
convention is bound to the FQN it returned, the problem carries the `file_path` it returned.

On the code before the fix every assertion here fails for one reason: the real producer answers
``fqns: []`` for a path it cannot match literally.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.agent.v1 import DiffFileEntry, GetDiffResponse
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from ai_council_proto.ai_council.state.v1 import GetTaskResponse
from ai_council_proto.ai_council.state.v1 import Task as ProtoTask
from ai_council_proto.ai_council.task_workspace.v1 import EnrichTaskDiffRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope, repo_roots
from graph_service.servicer import GraphServiceImpl
from task_workspace_service.servicer import TaskWorkspaceServiceImpl

PID = "proj-uuid"
REPO = "keycloak"
#: What the task's machine sends — a path from the repository root.
ASKED = "services/src/main/java/org/keycloak/encoding/GzipResourceEncodingProvider.java"
#: What the project stores.
STORED = f"{REPO}/{ASKED}"
FILE_FQN = f"{PID}::java_file/{STORED}"
MODULE_FQN = f"{PID}::java_module/{STORED}"
CLASS_FQN = f"{PID}::java_class/org.keycloak.encoding.GzipResourceEncodingProvider"

RULE_NAME = "cache-and-derived-copy"
RULE_FQN = f"{PID}::convention/{RULE_NAME}"
SMELL_TYPE = "long_method"


class _Neo4j:
    """A double of the store: the files it holds, keyed by the STORED path.

    It answers only the queries `file_scope` resolves a path with and the contents walk — which is
    the whole road `map_paths_to_fqn` is supposed to take. Anything that looked a file up another
    way finds nothing here.
    """

    def __init__(self, files: dict[str, tuple[str, str, list[str]]]) -> None:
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
                for stored, (fqn, _m, _c) in self.files.items()
                if fqn.endswith(want["suffix"])
            ]
        if cypher == file_scope.LAYER_CONTENTS_CYPHER:
            by_start = {
                start: [start, *contents]
                for fqn, module, contents in self.files.values()
                for start in (fqn, module)
            }
            return [
                {"start": start, "fqns": by_start[start]}
                for start in params["fqns"] if start in by_start
            ]
        return []

    def _row(self, asked: str, stored: str) -> dict[str, Any]:
        fqn, module, _contents = self.files[stored]
        return {"path": asked, "layer": PID, "fqn": fqn, "stored": stored, "modules": [module]}


def _keycloak_graph() -> _Neo4j:
    return _Neo4j({STORED: (FILE_FQN, MODULE_FQN, [CLASS_FQN])})


def _task() -> ProtoTask:
    return ProtoTask(
        id="task-uuid", user_id="user-uuid", project_id=PID, vm_id="vm-uuid",
        branch="docs/gzip-cache-javadoc", base_commit="deadbeef", status="active",
    )


def _real_graph_stub(
    store: _Neo4j,
    *,
    rule_on: str | None = None,
    smell_on: tuple[str, str] | None = None,
):
    """The graph as task-workspace-service sees it: the real `map_paths_to_fqn` over ``store``.

    ``rule_on`` is the FQN a convention is bound to, and ``smell_on`` the ``(file_path,
    entity_fqn)`` a problem carries — both given as the GRAPH would hold them, so a test can only
    make them match by having the producer return those very values.
    """
    graph = GraphServiceImpl(repository=store, audit=NullAuditEmitter())  # type: ignore[arg-type]
    stub = MagicMock()
    stub.map_paths_to_fqn = AsyncMock(side_effect=graph.map_paths_to_fqn)

    async def _conventions_for_path(req: Any, **_kw: object) -> DomainJsonResponse:
        """A rule bound to ``rule_on``, delivered for a path that resolves to it.

        The same question `GetConventionsForPath` answers, asked of this double by the path the
        enrichment sends: it is only reached for a path Phase 1 called KNOWN.
        """
        reached = rule_on is not None and req.file_path in (ASKED, STORED)
        return DomainJsonResponse(json_payload=json.dumps([
            {
                "fqn": RULE_FQN, "name": RULE_NAME, "severity": "must",
                "category": "architecture", "description": "publication is atomic",
                "at": rule_on,
            },
        ] if reached else []))

    stub.get_conventions_for_path = AsyncMock(side_effect=_conventions_for_path)
    stub.get_conventions = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps([])),
    )

    rows = [] if smell_on is None else [{
        "type": SMELL_TYPE, "severity": "medium", "category": "code",
        "description": "long method", "file_path": smell_on[0],
        "entity_fqn": smell_on[1], "start_line": 10, "detected_entities": [],
    }]
    stub.get_smells = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps(rows)),
    )
    stub.get_impact = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps(
            {"dependents": [{"fqn": f"{PID}::java_class/org.keycloak.encoding.Other"}],
             "transitive_dependents_count": 4},
        )),
    )
    return lambda: stub


def _servicer(
    graph_factory: Any, cache: MagicMock, repo: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> TaskWorkspaceServiceImpl:
    async def _dispatch(**_kwargs: object) -> GetDiffResponse:
        return GetDiffResponse(
            diff="diff body", files_changed=1, lines_added=7, lines_removed=0,
            head_sha="abc1234", working_tree_hash="wt5678",
            files=[DiffFileEntry(path=ASKED, lines_added=7, lines_removed=0)],
        )

    monkeypatch.setattr(
        "task_workspace_service.servicer.dispatch_get_diff_for_task", _dispatch,
    )
    state = MagicMock()
    state.get_task = AsyncMock(return_value=GetTaskResponse(task=_task()))
    return TaskWorkspaceServiceImpl(
        repository=repo, cache=cache,
        state_stub_factory=lambda: state, graph_stub_factory=graph_factory,
    )


@pytest.fixture(autouse=True)
def _roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """state-service names this project's repository — what joins the two spellings."""

    async def _lookup(_host: str, _project_id: str) -> tuple[str, ...]:
        return (REPO,)

    monkeypatch.setattr(repo_roots, "repo_roots", _lookup)


@pytest.mark.asyncio
async def test_the_file_is_found_in_the_graph_and_the_binding_is_not_provisional(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`provisional: true` was the whole visible symptom. The FQNs are the graph's, not synthesised."""
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph()), cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    binding = next(b for b in resp.file_to_fqn if b.path == ASKED)
    assert binding.provisional is False
    assert CLASS_FQN in binding.fqns, "the class the rule is bound to must be among the FQNs"
    assert FILE_FQN in binding.fqns


@pytest.mark.asyncio
async def test_a_rule_bound_to_the_class_reaches_the_diff(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The panel said "no applicable conventions" while a must-rule stood on the changed class."""
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph(), rule_on=CLASS_FQN),
        cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    rules = {c.convention_fqn: c for c in resp.applicable_conventions}
    assert RULE_FQN in rules, "a rule bound to what the file defines must reach the diff"
    assert rules[RULE_FQN].any_provisional is False
    assert list(rules[RULE_FQN].files) == [ASKED]


@pytest.mark.asyncio
async def test_a_problem_of_the_touched_code_reaches_the_diff(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A problem keyed by the GRAPH's spelling of the file, which the machine never sends.

    Both arms must work: the row is matched by its `entity_fqn` (now that the FQNs are the
    graph's) and its `file_path` is the stored spelling the enrichment compares against.
    """
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph(), smell_on=(STORED, CLASS_FQN)),
        cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    assert [s.smell_type for s in resp.smells_delta] == [SMELL_TYPE]
    assert resp.smells_delta[0].file_path == STORED


@pytest.mark.asyncio
async def test_a_problem_keyed_only_by_the_stored_file_path_still_matches(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The path arm on its own: a row whose entity is not among the file's FQNs.

    1 225 of keycloak's 7 125 problem rows carry neither key and cannot match by construction
    (measured 2026-10-16); the rest carry both. This is the arm that compared the caller's
    spelling with the project's, and it has to compare two spellings of the SAME kind.
    """
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph(), smell_on=(STORED, f"{PID}::java_class/Elsewhere")),
        cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    assert [s.smell_type for s in resp.smells_delta] == [SMELL_TYPE]


@pytest.mark.asyncio
async def test_the_reach_is_computed_over_the_entities_that_were_found(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """"reaches nothing else in the graph" was a count of zero affected entities, not of reach."""
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph()), cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    assert resp.impact_summary.affected_entities_count == 3, "module, file and class"
    assert resp.impact_summary.total_dependent_count >= 1


@pytest.mark.asyncio
async def test_the_answer_is_not_declared_incomplete(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: nothing failed, so nothing may claim the enrichment was partly unread."""
    servicer = _servicer(
        _real_graph_stub(_keycloak_graph(), rule_on=CLASS_FQN, smell_on=(STORED, CLASS_FQN)),
        cache_mock, repo_mock, monkeypatch,
    )

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    assert list(resp.degraded) == []


@pytest.mark.asyncio
async def test_a_path_two_repositories_both_hold_is_declared_undecided(
    cache_mock: MagicMock, repo_mock: MagicMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tie is a NAMED non-answer, never an empty one dressed as a clean file.

    No synthesised FQN either: the graph has this file twice, and anything a guessed FQN matched
    would be reported as a rule for a file nobody identified.
    """
    other = f"other-repo/{ASKED}"
    store = _Neo4j({
        STORED: (FILE_FQN, MODULE_FQN, [CLASS_FQN]),
        other: (f"{PID}::java_file/{other}", f"{PID}::java_module/{other}", []),
    })

    async def _both_roots(_host: str, _project_id: str) -> tuple[str, ...]:
        return (REPO, "other-repo")

    monkeypatch.setattr(repo_roots, "repo_roots", _both_roots)
    servicer = _servicer(_real_graph_stub(store), cache_mock, repo_mock, monkeypatch)

    resp = await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

    binding = next(b for b in resp.file_to_fqn if b.path == ASKED)
    assert list(binding.fqns) == [], "no guess for a path that names two files"
    assert binding.provisional is True
    marker = next(d for d in resp.degraded if d.kind == "ambiguous_path")
    assert marker.target == ASKED
    assert STORED in marker.detail and other in marker.detail
