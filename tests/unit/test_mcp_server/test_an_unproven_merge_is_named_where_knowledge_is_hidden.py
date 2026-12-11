"""The listing notice names a hiding branch whose merge into the default nobody could prove.

ADR-061 amendment 2026-10-28. The producer's half — `unproven` in `out_of_scope` — is pinned on Neo4j
(`test_a_branch_keeps_the_own_work_it_was_seen_carrying_neo4j.py::TestTheReaderIsToldWhy`); this is
the renderer's half: the reason and the way out reach the agent, and only for the branches named.
"""

from __future__ import annotations

from mcp_server.tools.knowledge_tool import _out_of_scope_hint


def _scoped(unproven: list[str]) -> dict[str, object]:
    return {"out_of_scope": {"total": 2, "branches": ["feat/late", "feat/x"], "branches_total": 2,
                             "unproven": unproven}}


def test_the_unproven_branch_is_named_with_the_way_out() -> None:
    hint = _out_of_scope_hint(_scoped(["feat/late"]))

    assert "feat/late is in the default branch" in hint
    assert "cannot be proven" in hint
    assert "move_to_current_branch=True" in hint


def test_nothing_is_said_when_every_merge_is_settled() -> None:
    hint = _out_of_scope_hint(_scoped([]))

    assert "excluded because you are reading one branch" in hint, "the control: the notice itself is there"
    assert "cannot be proven" not in hint
