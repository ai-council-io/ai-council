"""A road that delivers the rules of an ENTITY delivers the path rules of its place too (ADR-148).

ADR-140 brought path rules to every road that asks by PATH. The roads that ask by ENTITY kept
reading entity bindings only: `brief_me_on` (GetEntityConventions) and `explore_entity`
(GetEntityContext). Measured on the stand's telemetry over 30 days: 1 418 `brief_me_on` calls
against 27 `check_conventions_before_editing` — the rules written for a place reached the tool
used fifty times less often, and missed the one agents actually open first.

An entity's place is its file (`file_path` on a function or class, `path` on a file or module) or
its directory (`path` on a directory or package). A path rule reaches a file entity when a glob
names the file, and a directory entity when a glob names at least one file under it — the rules
an agent meets somewhere inside that place.

Two halves:

* the population is DERIVED — every domain function that reads entity bindings
  (`ENTITY_CONVENTIONS_CYPHER`) must also call `path_rules_for_entity`, so a third entity road
  added later is held without its author knowing this file exists;
* each servicer road is driven with a repository double: a rule arrives for an entity inside its
  globs and stays away from one outside them (the control), and a directory receives the rules
  of the files under it.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import GetEntityContextRequest, ProjectEntityRequest
from graph_service import domain as domain_pkg
from graph_service.audit import NullAuditEmitter
from graph_service.domain import repo_roots
from graph_service.domain.conventions import (
    ENTITY_PATH_CYPHER,
    FILES_UNDER_CYPHER,
    PATH_CONVENTIONS_CYPHER,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
RULE = "tool-contract-reaches-the-client"
GLOBS = ["services/mcp-server/src/mcp_server/tools/**"]
TOOL_FILE = "ai-council/services/mcp-server/src/mcp_server/tools/conventions_tool.py"
OTHER_FILE = "ai-council/services/mcp-server/src/mcp_server/server.py"
PACKAGE_DIR = "ai-council/services/mcp-server/src/mcp_server"


def _rule() -> dict[str, Any]:
    return {
        "fqn": f"{PID}::convention/{RULE}", "name": RULE, "description": f"body of {RULE}",
        "severity": "must", "category": "code", "author_ids": "[]",
        "path_globs": json.dumps(GLOBS), "content_hash": "h" * 64,
    }


class _Repo:
    """The entity's place, the files under a directory, and the path rules — nothing else."""

    def __init__(self, *, place: str, is_file: bool, files_under: list[str] | None = None) -> None:
        self.place = place
        self.is_file = is_file
        self.files_under = files_under or []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher == ENTITY_PATH_CYPHER:
            return [{"path": self.place, "layer": PID, "is_file": self.is_file}]
        if cypher == FILES_UNDER_CYPHER:
            prefix = params["prefix"]
            return [{"path": p} for p in self.files_under if p.startswith(prefix)]
        if cypher == PATH_CONVENTIONS_CYPHER:
            return [_rule()]
        if "RETURN" in cypher and "fqn" in params and "full_fqn" not in params:
            return []
        return []


def _entity_roads() -> list[str]:
    """Servicer RPCs that deliver the rules of one entity."""
    return ["get_entity_conventions", "get_entity_context"]


async def _rows(road: str, repo: _Repo, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    async def _roots(_host: str, _pid: str) -> tuple[str, ...]:
        return ("ai-council",)

    async def _resolved(fqn: str, *_a: Any, **_k: Any) -> str:  # noqa: ANN401
        return fqn

    monkeypatch.setattr(repo_roots, "repo_roots", _roots)
    monkeypatch.setattr("graph_service.domain.entity.resolve_fqn", _resolved)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]
    request_type = {
        "get_entity_conventions": ProjectEntityRequest,
        "get_entity_context": GetEntityContextRequest,
    }[road]
    response = await getattr(servicer, road)(
        request_type(project_id=PID, fqn=f"{PID}::function/x"),
    )
    payload = json.loads(response.json_payload)
    return list(payload if isinstance(payload, list) else payload.get("conventions", []))


async def _names(road: str, repo: _Repo, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    return [str(r.get("name")) for r in await _rows(road, repo, monkeypatch)]


def test_every_reader_of_entity_bindings_also_reads_path_rules() -> None:
    readers: dict[str, bool] = {}
    # Recursive: a reader in a subpackage of `domain` is a reader too (RF-2.6).
    for module_path in sorted(Path(inspect.getsourcefile(domain_pkg) or "").parent.rglob("*.py")):
        tree = ast.parse(module_path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            if "ENTITY_CONVENTIONS_CYPHER" in names:
                readers[f"{module_path.stem}.{node.name}"] = "path_rules_for_entity" in names
    assert len(readers) >= 2, f"the walk found too few readers of entity bindings: {readers}"
    missing = sorted(name for name, reads in readers.items() if not reads)
    assert not missing, (
        f"{missing} deliver entity-bound rules and not the path rules of the same place — "
        "brief_me_on and explore_entity reach an agent before any path road does"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _entity_roads())
async def test_a_file_entity_receives_the_path_rule_that_names_its_file(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = await _names(road, _Repo(place=TOOL_FILE, is_file=True), monkeypatch)
    assert RULE in names, (road, names)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _entity_roads())
async def test_an_entity_outside_the_globs_does_not(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: without it, a road handing every path rule to every entity passes above."""
    names = await _names(road, _Repo(place=OTHER_FILE, is_file=True), monkeypatch)
    assert RULE not in names, (road, names)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _entity_roads())
async def test_a_directory_receives_the_rules_of_the_files_under_it(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _Repo(place=PACKAGE_DIR, is_file=False, files_under=[TOOL_FILE, OTHER_FILE])
    names = await _names(road, repo, monkeypatch)
    assert RULE in names, (road, names)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _entity_roads())
async def test_a_directory_whose_files_the_globs_miss_receives_nothing(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _Repo(place="ai-council/docs", is_file=False, files_under=["ai-council/docs/adr.md"])
    names = await _names(road, repo, monkeypatch)
    assert RULE not in names, (road, names)


@pytest.mark.asyncio
async def test_the_brief_road_labels_the_rule_by_how_it_binds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path rule delivered by entity is still a path rule — `brief_me_on` drops `project` rows
    under `entity_conventions_only`, and a path rule must survive that filter."""
    rows = await _rows("get_entity_conventions", _Repo(place=TOOL_FILE, is_file=True), monkeypatch)
    [rule] = [r for r in rows if r.get("name") == RULE]
    assert rule.get("scope") == "path", rule
