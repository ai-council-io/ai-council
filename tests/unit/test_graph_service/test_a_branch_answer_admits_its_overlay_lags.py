"""The seam where a lagging branch overlay reaches the reader (audit AF-66, AF-67).

Two defects met here. `overlay_staleness` computed a verdict nobody called, and the answer a
branch reader got carried no way to say the slice might lag — so an architecture measured
against a base from weeks ago arrived looking exactly like a current one.

Tested at the servicer rather than in the domain because the point of the item is the WIRING:
the verdict is only worth anything if a real read performs it, and the refresh is only automatic
if a real read records the demand. Both are asserted from what the repository was asked to do,
not from the shape of a return value.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from graph_service.audit import NullAuditEmitter
from graph_service.domain import visibility

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"

pytestmark = pytest.mark.asyncio


class _Repo:
    """Answers the branch queries; every history query comes back empty.

    An empty history is deliberate: this file is about the BANNER, and a slice would only make
    the assertions harder to read. The status the summariser then reports is `no_history`,
    which is itself a reminder that the note has to survive next to a refusal — a banner that
    only renders on the happy path is the shape of defect that made AM-1.6.b necessary.
    """

    def __init__(
        self, overlay: dict[str, str], repos: list[str] | None = None, *, status: str = "active",
    ) -> None:
        self.overlay = overlay
        self.repos = repos if repos is not None else [REPO]
        self.status = status
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "branches:find-repos-by-name" in cypher:
            return [{"repo_id": r} for r in self.repos]
        if "branches:get-overlay-sha" in cypher:
            return [self.overlay] if self.overlay else []
        if "branches:overlay-order-subject" in cypher:
            # The columns the order's read projects — the branch as a pass would judge it.
            return [{
                "name": params.get("name"),
                "is_base": self.overlay.get("is_base", "false"),
                "status": self.status,
                "observed": "true",
                "tip_sha": self.overlay.get("tip_sha", ""),
            }] if self.overlay else []
        if "branches:mark-overlay-demanded" in cypher:
            return [{"name": params.get("name")}]
        return []

    def asked(self, marker: str) -> list[dict[str, Any]]:
        return [params for cypher, params in self.queries if marker in cypher]


def _servicer(repo: _Repo) -> Any:
    from graph_service.servicer import GraphServiceImpl

    return GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]


async def _ask(repo: _Repo, *, branch: str = "feat/x", repo_id: str = "") -> dict[str, Any]:
    import json

    from ai_council_proto.ai_council.graph.v1 import ArchitectureAsOfRequest

    async def _read_layers(*_a: Any, **_kw: Any) -> list[Any]:
        # One branch layer, because the reader is standing on a branch. The overlay's freshness
        # is what this file is about, and read_layers has its own tests.
        return _layers(branch)

    with patch.object(visibility, "read_layers", _read_layers):
        resp = await _servicer(repo).get_architecture_as_of(
            ArchitectureAsOfRequest(
                project_id=PID, at="2026-08-01", branch=branch, repo_id=repo_id,
            ),
        )
    return json.loads(resp.json_payload)


def _layers(branch: str) -> list[Any]:
    return [
        visibility.ReadLayer(scope=PID, kind="base"),
        visibility.ReadLayer(scope=f"{PID}::overlay", kind="branch", branch=branch),
    ]


def _overlay(**over: str) -> dict[str, str]:
    row = {
        "overlay_sha": "head1", "tip_sha": "head1",
        "overlay_base_sha": "base1", "overlay_base_branch": "main",
        # Stamped, because the producer stamps it: a computed overlay carries the
        # recipe it was built under, and a fixture that omits it stands in for a
        # row Neo4j never returns. Derived from the shared constant rather than
        # written out, so a bump cannot leave these rows describing an overlay
        # that would now be rebuilt.
        "overlay_recipe": OVERLAY_RECIPE,
        "overlay_computed_at": "2026-08-18T10:00:00Z", "is_base": "false",
        "live_base_branch": "main", "live_base_tip": "base1",
    }
    row.update(over)
    return row


class TestTheAnswerAdmitsALaggingOverlay:
    async def test_a_moved_base_is_said_in_the_answer(self) -> None:
        """The case that was invisible: the branch never moved, the base did."""
        repo = _Repo(_overlay(live_base_tip="base2"))

        answer = await _ask(repo)

        notes = " ".join(answer["notes"])
        assert "base has moved" in notes
        assert "base1" in notes

    async def test_a_current_overlay_adds_no_banner(self) -> None:
        """The control. A banner on every answer is a banner nobody reads, and it would
        also mark demand for every branch anyone ever asks about."""
        repo = _Repo(_overlay())

        answer = await _ask(repo)

        assert answer["notes"] == []
        assert repo.asked("branches:mark-overlay-demanded") == []


class TestAskingIsWhatSchedulesTheRefresh:
    """Recency decides which branches an automatic refresh may take; a read decides which
    branches deserve to jump that queue. Without this write the sweep would refresh whatever
    was pushed recently and ignore the branch somebody is actually working on."""

    async def test_a_read_that_hit_a_stale_overlay_records_the_demand(self) -> None:
        repo = _Repo(_overlay(tip_sha="head2"))

        await _ask(repo)

        assert [p["name"] for p in repo.asked("branches:mark-overlay-demanded")] == ["feat/x"]

    async def test_a_stale_overlay_on_a_merged_line_records_no_demand(self) -> None:
        """No pass rebuilds a merged line (ADR-146), so a demand for it would be a write
        nobody reads. The banner still tells the reader the answer lags — that is about
        what they read, not about scheduling work."""
        repo = _Repo(_overlay(tip_sha="head2"), status="merged")

        await _ask(repo)

        assert repo.asked("branches:mark-overlay-demanded") == []

    async def test_a_branch_in_two_repositories_is_not_guessed_at(self) -> None:
        """Same-named branches across a multi-repo project are normal (ADR-046). Picking one
        would attribute one repository's work to another — and would mark demand for a branch
        the reader never named."""
        repo = _Repo(_overlay(tip_sha="head2"), repos=[REPO, "other-repo"])

        answer = await _ask(repo)

        assert answer["notes"] == []
        assert repo.asked("branches:mark-overlay-demanded") == []

    async def test_a_named_repository_needs_no_resolution(self) -> None:
        repo = _Repo(_overlay(tip_sha="head2"), repos=[])

        answer = await _ask(repo, repo_id=REPO)

        assert any("moved since" in note for note in answer["notes"])

    async def test_a_reader_without_a_branch_asks_nothing_about_overlays(self) -> None:
        """The base line has no overlay, so looking one up would be a query per read for an
        answer that cannot exist."""
        repo = _Repo(_overlay())

        await _ask(repo, branch="")

        assert repo.asked("branches:get-overlay-sha") == []
