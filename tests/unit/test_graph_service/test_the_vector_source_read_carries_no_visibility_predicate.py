"""A cleanup read must not inherit a reader's predicate (AF-274, carried into ADR-191).

`list_knowledge` is the READER's door. It narrows by branch reachability, draft ownership,
provisional expiry and archival — all correctly: those decide who may SEE an entry. The curator's
vector sweep once borrowed that door to ask a different question, "what has this project retired",
and the predicate came with it. Measured on the live stand 2026-08-27:

    graph holds retired                                614
    the sweep saw, through list_knowledge(branch="*")  180   <- those WITH an ANCHORED_IN edge
    Qdrant points whose entry no longer exists         434   <- exactly the remainder

Since ADR-191 the question is asked by the vector index reconcile, per FQN, through
`VectorSources` — and the same rule holds there: whether a vector's source exists does not depend
on who may see it. Four parts, each covering where the others are blind:

    1  EXECUTED against a fake repository: what the source read ASKS Neo4j for — a fake cannot
       fake a projection;
    2  the CONTROL, load-bearing: the reader's door on the same fake must still carry those terms,
       or "the terms are absent" is indistinguishable from a term list that matches nothing;
    3  DERIVED from the reconcile's AST: it must reach VectorSources, and never the reader's door;
    4  the CONTRACT: the request names FQNs and nothing that implies a viewer or a project.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path
from typing import Any

import pytest
from graph_service.domain import vector_sources, visibility
from graph_service.domain.knowledge import listing as knowledge_listing

#: Terms the delivery predicate is built from. Each decides who may SEE an entry; none of them
#: has anything to say about whether a vector's source exists. `project_id` joins them here: the
#: lookup is by FQN across every project, and a project filter would call another project's live
#: node absent.
_VISIBILITY_TERMS = (
    "is_draft",
    "draft_owner_id",
    "provisional_until",
    "archived_at",
    "branch",
    "project_id",
)


class _RecordingRepo:
    """Records what Cypher it was asked for. The one thing a fake cannot invent."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def query(self, cypher: str, **_: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append(cypher)
        return []


class TestTheSourceReadAsksWhatExistsAndNothingElse:
    """Part 1 — executed; the assertion lands on the query, not on rows."""

    @pytest.mark.asyncio
    async def test_it_asks_one_query_and_names_the_retirement(self) -> None:
        repo = _RecordingRepo()
        await vector_sources.vector_sources(repo, ["p::a"])  # type: ignore[arg-type]
        assert len(repo.queries) == 1, (
            f"expected exactly one query, got {len(repo.queries)} — a cleanup read that fans out "
            f"is a different mechanism than the one this file judges"
        )
        assert "deleted_at IS NOT NULL" in repo.queries[0], (
            "the source read must ask for what IS retired. Asking for the complement of what is "
            "LIVE is the data-loss shape: an entry hidden by any predicate would look retired."
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("term", _VISIBILITY_TERMS)
    async def test_it_carries_no_visibility_term(self, term: str) -> None:
        repo = _RecordingRepo()
        await vector_sources.vector_sources(repo, ["p::a"])  # type: ignore[arg-type]
        assert term not in repo.queries[0], (
            f"the source read narrows by `{term}`, which decides who may SEE an entry. A vector's "
            f"source exists regardless — carrying this term left 434 of 614 retired entries "
            f"unnamed and their vectors searchable (AF-274)."
        )

    @pytest.mark.asyncio
    async def test_control_the_readers_door_does_carry_them(self) -> None:
        """THE CONTROL, and the file is worth nothing without it."""
        repo = _RecordingRepo()
        await knowledge_listing.list_knowledge(
            repo,  # type: ignore[arg-type]
            "p1",
            include_deleted=True,
            line=visibility.ReaderLine(branch="*"),
            apply_branch_scope=True,
        )
        asked = " ".join(repo.queries)
        present = [t for t in _VISIBILITY_TERMS if t in asked]
        assert present, (
            "the READER's door carries none of the visibility terms either, so the absence "
            f"asserted above proves nothing. Terms searched: {', '.join(_VISIBILITY_TERMS)}"
        )


class TestTheReconcileReachesTheSourceDoor:
    """Part 3 — derived from the caller's source, so the wiring cannot be undone in silence."""

    def test_the_reconcile_asks_vector_sources(self) -> None:
        from orchestrator_service.activities import vector_reconcile  # noqa: PLC0415

        source = inspect.getsource(vector_reconcile)
        called = {
            node.func.attr
            for node in ast.walk(ast.parse(textwrap.dedent(source)))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert "vector_sources" in called, (
            "the vector index reconcile no longer reaches VectorSources. Whatever it asks instead "
            f"answers a different question — calls found: {', '.join(sorted(called))}"
        )
        assert "list_knowledge" not in called, (
            "the reconcile reads the reader's door, which applies the delivery predicate — what hid "
            "434 of 614 retired entries (AF-274)."
        )


class TestTheContractSaysItIsNotAReadersView:
    """Part 4 — the request must not carry a field that implies a viewer or a project."""

    def test_the_request_declares_only_the_fqns(self) -> None:
        proto = Path(__file__).resolve().parents[3] / "proto/ai_council/graph/v1/graph.proto"
        text = proto.read_text()
        start = text.index("message VectorSourcesRequest")
        body = text[start : text.index("}", start)]
        for field in ("caller_user_id", "project_id", "branch"):
            assert field not in body, (
                f"VectorSourcesRequest declares {field}. Nothing may read it — a vector's source "
                "exists or not regardless of who asks — so it can only mislead the next author."
            )
        assert "fqns" in body
