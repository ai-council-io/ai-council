"""A name git itself refuses is never a branch in the graph (ADR-116).

``*`` is the wide-view sentinel (``BRANCH_ALL``), safe as a sentinel only because git refuses it
as a ref name. The graph's write path did not: on 2026-08-24 a ``store_knowledge(branch="*")`` —
the tool still took a branch name then — made ``anchor_entry(create_missing=True)`` invent a
branch called ``*`` in ai_council's graph, and anchored an entry on it that no reader on any real
branch can see. The tool no longer takes a name (AF-345), but the REST routes still accept
anchors, and the move route added in ADR-116 is one more door. So the rule lives where every
anchor passes: ``anchor_entry``.

The truth for "does git refuse it" is git, run here, not a list written beside the function:
a list would be written by the author of the function and share its blind spots.
"""
from __future__ import annotations

import contextlib
import dataclasses
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from graph_service.domain.anchors import (
    AnchorResult,
    BranchAnchor,
    anchor_entry,
    move_entry_anchors,
)
from graph_service.domain.branches import branch_fqn, is_git_branch_name
from graph_service.domain.knowledge import anchoring as knowledge_anchoring

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
ENTRY = f"{PID}::knowledge/note/misfiled"

_CORPUS = [
    # Names real repositories carry, including this project's own.
    "main", "stable", "feat/x", "PROJ-10831", "К3-10264", "release-2026-09-18-2243",
    "fix/a.b", "v1.0", "a@b", "x_y", "feature/predlozhenie-imeni-vetki", "a-", "@x",
    # Names git refuses, one rule each.
    "*", "a*b", "a b", "a..b", "a.lock", "b/a.lock", ".a", "a/.b", "-a", "a/", "/a",
    "a//b", "a.", "@", "a@{b", "a~b", "a^b", "a:b", "a::b", "a?b", "a[b", "a\\b",
    "a\tb", "a\x7fb", "HEAD",
]


def _git_accepts(name: str, cwd: Path) -> bool:
    done = subprocess.run(
        ["git", "check-ref-format", "--branch", name],
        cwd=cwd, capture_output=True, check=False,
    )
    return done.returncode == 0


@pytest.mark.skipif(shutil.which("git") is None, reason="git is the oracle and it is absent")
def test_the_rule_agrees_with_git_on_every_name(tmp_path: Path) -> None:
    verdicts = {name: _git_accepts(name, tmp_path) for name in _CORPUS}
    # The corpus must hold both answers, or agreement proves nothing.
    assert any(verdicts.values()) and not all(verdicts.values())
    assert verdicts["*"] is False, "the sentinel's safety rests on git refusing it"

    disagreements = {
        name: {"git": accepted, "ours": is_git_branch_name(name)}
        for name, accepted in verdicts.items()
        if is_git_branch_name(name) != accepted
    }
    assert disagreements == {}


def test_the_empty_name_is_not_a_branch() -> None:
    """git cannot be asked about "" through argv in every version; the answer is fixed."""
    assert is_git_branch_name("") is False


class _Graph:
    """Answers which branches exist and records every write, so a refusal is observable as
    the ABSENCE of a write — the only honest evidence that nothing was invented."""

    def __init__(self, *, branches: set[str]) -> None:
        self.branches = set(branches)
        self.edges: list[tuple[str, str]] = []
        self.branch_writes: list[str] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_Graph]:
        # Recorded, not raised: an exception could be swallowed by the code under test and
        # read as a refusal; an empty record cannot.
        self.branch_writes.append("transaction")
        yield self

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        self.branch_writes.append(f"upsert_node {label} {fqn}")
        return dict(properties)

    async def create_edge(
        self, source_fqn: str, target_fqn: str, rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self.edges.append((source_fqn, target_fqn))
        return dict(properties or {})

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "anchors:existing-branches" in cypher:
            return [{"fqn": f, "incarnation": "1"} for f in params["fqns"] if f in self.branches]
        if "branches:defaults" in cypher:
            return [{"repo_id": REPO, "name": "stable"}]
        raise AssertionError(f"unexpected query: {cypher[:60]}")


@pytest.mark.asyncio
async def test_a_refused_name_is_neither_invented_nor_anchored() -> None:
    graph = _Graph(branches={branch_fqn(PID, REPO, "stable")})

    result = await anchor_entry(
        graph, project_id=PID, entry_fqn=ENTRY, create_missing=True,
        anchors=[
            BranchAnchor(repo_id=REPO, branch="stable"),
            BranchAnchor(repo_id=REPO, branch="*"),
        ],
    )

    assert graph.edges == [(ENTRY, branch_fqn(PID, REPO, "stable"))]
    assert graph.branch_writes == [], "a branch was invented for a name git refuses"
    assert result.invalid_branches == [f"{REPO}/*"]
    assert result.written_branch_names == ["stable"]
    assert not result.complete


@pytest.mark.asyncio
async def test_a_refused_name_is_not_anchored_even_where_the_graph_already_holds_it() -> None:
    """The ``*`` node from 2026-08-24 is still in ai_council's graph. Refusing only the
    INVENTION would let every later write hang entries on it without inventing anything."""
    graph = _Graph(branches={branch_fqn(PID, REPO, "*")})

    result = await anchor_entry(
        graph, project_id=PID, entry_fqn=ENTRY, create_missing=True,
        anchors=[BranchAnchor(repo_id=REPO, branch="*")],
    )

    assert graph.edges == []
    assert graph.branch_writes == []
    assert result.invalid_branches == [f"{REPO}/*"]


def test_every_way_an_anchor_can_fail_reaches_the_author() -> None:
    """Derived from ``AnchorResult`` itself: a failure list added there and not reported by
    ``_anchor_failures`` would make ``complete`` false with nothing to say why."""
    failure_fields = [
        f.name for f in dataclasses.fields(AnchorResult)
        if f.name not in {"written", "written_branches", "written_branch_names"}
    ]
    assert failure_fields, "no failure lists found — the derivation is looking at nothing"

    for name in failure_fields:
        kwargs: dict[str, Any] = {name: [f"{REPO}/probe-{name}"]}
        outcome = AnchorResult(**kwargs)
        assert not outcome.complete, f"{name} does not count against completeness"
        reported = knowledge_anchoring._anchor_failures(outcome)  # noqa: SLF001 — the seam under test
        assert [r["branch"] for r in reported] == [f"{REPO}/probe-{name}"], name
        assert all(r["reason"] for r in reported), name


class _GraphHoldingTheEntry(_Graph):
    """The same double, holding ``ENTRY`` on ``stable`` so a move has something to keep."""

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "anchors:of-entry" in cypher:
            return [{"repo_id": REPO, "branch": "stable", "branch_status": "active",
                     "commit_sha": "", "anchor_state": "pending", "task_id": ""}]
        return await super().query(cypher, **params)


@pytest.mark.asyncio
async def test_a_move_refused_for_its_name_says_which_name_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The warning printed when a move keeps the old anchors listed only missing and unwritable
    branches — so a refused name produced "the target  did not take it", naming nothing. Found
    live on 2026-09-21, together with an INFO line that called the same refusal "Moved"."""
    graph = _GraphHoldingTheEntry(branches={branch_fqn(PID, REPO, "stable")})

    with caplog.at_level("WARNING", logger="graph_service.domain.anchors"):
        moved = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="*")],
        )

    assert not moved.complete
    assert moved.added.failed_branches == [f"{REPO}/*"]
    assert any(
        "was not moved off" in r.getMessage() and f"{REPO}/*" in r.getMessage()
        for r in caplog.records
    ), [r.getMessage() for r in caplog.records]
