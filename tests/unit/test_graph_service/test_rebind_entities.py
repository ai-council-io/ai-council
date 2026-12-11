"""Unit tests for scoped rebinding (conventions + knowledge) after a file edit.

Incremental analysis re-creates a file's nodes on every edit, which drops
their inbound APPLIES_TO/DOCUMENTS edges, and a file created after the last
full analysis never had any. The worker therefore rebinds exactly the FQNs it
just wrote. The property that matters most: bindings of entities OUTSIDE that
set must survive untouched — a project-wide rebind on every keystroke is what
this replaces, not what it may silently become.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.conventions import rebind_conventions_for_entities
from graph_service.domain.knowledge.linking import link_knowledge_for_entities


def _query_calls(mock_repo: AsyncMock) -> list[tuple[str, dict[str, Any]]]:
    """Flatten repo.query calls into (cypher, params) pairs."""
    return [(call.args[0], call.kwargs) for call in mock_repo.query.call_args_list]


class TestRebindConventionsForEntities:
    @pytest.mark.asyncio
    async def test_no_fqns_is_a_no_op(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])

        result = await rebind_conventions_for_entities(repo, "p1", [])

        assert result == {"conventions_processed": 0, "total_bindings": 0}
        repo.query.assert_not_called()

    @pytest.mark.asyncio
    async def test_binds_matching_convention_within_scope(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{  # enabled entity-scope conventions
                "fqn": "p1::convention/hook-state",
                "bc": json.dumps({
                    "conditions": [
                        {"type": "fqn_match", "pattern": "^p1::file/.*\\.sh$"},
                    ],
                }),
            }],
            [{"bound": 1}],  # the rule's scoped rebind: unbind and bind in one statement
        ])

        result = await rebind_conventions_for_entities(
            repo, "p1", ["p1::file/scripts/kb-gate.sh"],
        )

        assert result == {"conventions_processed": 1, "total_bindings": 1}

        calls = _query_calls(repo)
        # The bind query must be scoped to the given FQNs, or it would
        # silently become a project-wide rebind on every keystroke.
        bind_cypher, bind_params = calls[1]
        assert "n.fqn IN $scope_fqns" in bind_cypher
        assert "APPLIES_TO" in bind_cypher
        assert bind_params["scope_fqns"] == ["p1::file/scripts/kb-gate.sh"]

    @pytest.mark.asyncio
    async def test_unbind_is_restricted_to_scope(self) -> None:
        """Stale edges are dropped only for entities being re-evaluated — and only the rule's own,
        inside the statement that binds it again (ADR-193)."""
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{
                "fqn": "p1::convention/hook-state",
                "bc": json.dumps({"conditions": [{"type": "fqn_match", "pattern": ".*\\.sh$"}]}),
            }],
            [{"bound": 0}],
        ])

        await rebind_conventions_for_entities(repo, "p1", ["p1::file/a.sh"])

        rebind_cypher, rebind_params = _query_calls(repo)[1]
        unbind = rebind_cypher[: rebind_cypher.index("CREATE")]
        assert "DELETE old" in unbind
        assert "UNWIND $scope_fqns AS f" in unbind and "(c)-[old:APPLIES_TO]->" in unbind
        assert rebind_params["scope_fqns"] == ["p1::file/a.sh"]
        assert rebind_params["conv_fqn"] == "p1::convention/hook-state"

    @pytest.mark.asyncio
    async def test_skips_convention_with_unusable_conditions(self) -> None:
        """A convention with no usable conditions binds nothing, breaks nothing."""
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [
                {"fqn": "p1::convention/empty", "bc": json.dumps({"conditions": []})},
                {"fqn": "p1::convention/broken", "bc": "not json"},
            ],
            [{"bound": 0}],  # each rule's bindings here only go
            [{"bound": 0}],
        ])

        result = await rebind_conventions_for_entities(repo, "p1", ["p1::file/a.sh"])

        assert result == {"conventions_processed": 0, "total_bindings": 0}
        # The listing, then one unbind per rule; no bind query was issued.
        calls = _query_calls(repo)
        assert len(calls) == 3
        assert [params.get("conv_fqn") for _, params in calls[1:]] == [
            "p1::convention/empty", "p1::convention/broken",
        ]
        assert not any("CREATE" in cypher for cypher, _ in calls)


class TestLinkKnowledgeForEntities:
    @pytest.mark.asyncio
    async def test_no_fqns_is_a_no_op(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])

        result = await link_knowledge_for_entities(repo, "p1", [])

        assert result == {"entries_processed": 0, "total_links": 0}
        repo.query.assert_not_called()

    @pytest.mark.asyncio
    async def test_links_entry_whose_pattern_matches_new_file(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{  # active entries with patterns
                "fqn": "p1::knowledge/note/hooks",
                "patterns": json.dumps(["scripts/hooks/.*"]),
            }],
            [{"linked": 1}],  # scoped relink: unlink and link in one statement
        ])

        result = await link_knowledge_for_entities(
            repo, "p1", ["p1::file/scripts/hooks/kb-gate.sh"],
        )

        assert result == {"entries_processed": 1, "total_links": 1}

        link_cypher, link_params = _query_calls(repo)[1]
        assert "DOCUMENTS" in link_cypher
        assert "n.fqn IN $scope_fqns" in link_cypher
        assert link_params["scope_fqns"] == ["p1::file/scripts/hooks/kb-gate.sh"]
        # One (entry, pattern) pair — patterns stay regex-matched in Neo4j
        # rather than being re-implemented in Python.
        assert len(link_params["pairs"]) == 1
        assert link_params["pairs"][0]["k_fqn"] == "p1::knowledge/note/hooks"

    @pytest.mark.asyncio
    async def test_unlink_is_restricted_to_scope(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{"fqn": "p1::knowledge/note/x", "patterns": json.dumps(["a.*"])}],
            [{"linked": 0}],
        ])

        await link_knowledge_for_entities(repo, "p1", ["p1::file/a.sh"])

        relink_cypher, relink_params = _query_calls(repo)[1]
        unlink = relink_cypher[: relink_cypher.index("MERGE")]
        assert "DELETE old" in unlink
        assert "UNWIND $scope_fqns AS f" in unlink, "only the re-evaluated entities lose links"
        assert relink_params["scope_fqns"] == ["p1::file/a.sh"]

    @pytest.mark.asyncio
    async def test_entries_without_patterns_are_skipped(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{"fqn": "p1::knowledge/note/x", "patterns": json.dumps([])}],
            [],
        ])

        result = await link_knowledge_for_entities(repo, "p1", ["p1::file/a.sh"])

        assert result == {"entries_processed": 0, "total_links": 0}
        # The relink statement still ran (stale edges must go), carrying no pair to link.
        assert repo.query.call_count == 2
        assert _query_calls(repo)[1][1]["pairs"] == []
