"""An imported convention binds the way it bound in the source (ADR-148).

Until 2026-09-23 the import RPC had no field for ``path_globs`` — and the export nulled them one hop
earlier — so a copied path rule arrived as a path rule with no globs, governing nothing, and its body
hash no longer matched the source's. The other direction is covered too: a bundle from an
installation that still stores a half its scope never reads (conditions on a project rule) lands on
the contract, because the import builds the node through the same reconciliation the start runs.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ImportConventionRequest
from ai_council_shared.content_hash import convention_content_hash
from graph_service.audit import NullAuditEmitter
from graph_service.domain.conventions import import_convention
from graph_service.servicer import GraphServiceImpl

from tests.graph_query_doubles import with_write_transactions

PID = "22222222-2222-2222-2222-222222222222"
COND = {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "hooks/.*"}]}
GLOBS = ["scripts/hooks/**", "scripts/install-hooks.sh"]


def _repo() -> tuple[MagicMock, list[dict[str, Any]]]:
    """Records what the import writes; answers as a fresh create."""
    calls: list[dict[str, Any]] = []

    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "on_create_props" in params:
            calls.append(params)
            return [{
                "final_fqn": params["candidate"], "was_renamed": False, "was_overwritten": False,
                "was_adopted": False, "was_unchanged": False,
            }]
        return []

    repo = MagicMock()
    repo.query = AsyncMock(side_effect=query)
    return with_write_transactions(repo), calls


async def _import(repo: MagicMock, scope: str, conditions: dict[str, Any] | None, globs: list[str] | None) -> None:
    await import_convention(
        repo, project_id=PID, target_fqn=f"{PID}::convention/r", source_fqn="src::convention/r",
        name="r", description="d", severity="must", category="architecture",
        binding_conditions=conditions, scope=scope, author_ids=[], path_globs=globs,
    )


def _hash(scope: str, conditions: dict[str, Any] | None, globs: list[str] | None) -> str:
    return convention_content_hash(
        name="r", description="d", severity="must", category="architecture",
        scope=scope, binding_conditions=conditions, path_globs=globs,
    )


@pytest.mark.asyncio
class TestTheImportedBinding:
    async def test_a_path_rule_is_stored_with_its_globs_and_the_sources_hash(self) -> None:
        repo, calls = _repo()
        await _import(repo, "path", None, GLOBS)
        props = calls[0]["on_create_props"]
        assert json.loads(props["path_globs"]) == GLOBS
        # The same body hash the source computed, so a re-import reads as unchanged.
        assert props["content_hash"] == _hash("path", None, GLOBS)
        assert calls[0]["content_hash"] == props["content_hash"]

    async def test_a_half_the_scope_never_reads_is_left_behind(self) -> None:
        # A bundle from an installation that still stores conditions on a project rule.
        repo, calls = _repo()
        await _import(repo, "project", COND, None)
        props = calls[0]["on_create_props"]
        assert props["binding_conditions"] == ""
        assert props["content_hash"] == _hash("project", None, None)

    async def test_an_inert_rule_arrives_as_it_stood(self) -> None:
        # Nothing stored says what it was meant to reach, so the import does not guess either;
        # the read path flags it on the target as it did on the source.
        repo, calls = _repo()
        await _import(repo, "path", COND, None)
        props = calls[0]["on_create_props"]
        assert json.loads(props["binding_conditions"]) == COND
        assert props["path_globs"] == ""

    async def test_an_entity_rule_keeps_its_conditions(self) -> None:
        repo, calls = _repo()
        await _import(repo, "entity", COND, None)
        assert json.loads(calls[0]["on_create_props"]["binding_conditions"]) == COND


@pytest.mark.asyncio
async def test_the_rpc_hands_the_globs_to_the_domain() -> None:
    repo, calls = _repo()
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())
    await servicer.import_convention(ImportConventionRequest(
        project_id=PID, target_fqn=f"{PID}::convention/r", source_fqn="src::convention/r",
        name="r", description="d", severity="must", category="architecture",
        scope="path", path_globs=json.dumps(GLOBS), author_ids="[]",
    ))
    assert json.loads(calls[0]["on_create_props"]["path_globs"]) == GLOBS
