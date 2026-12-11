"""The sweep may not send a report it could not produce.

An empty branch list has two causes that look identical on the wire: a
repository with no commits yet, and a repository nobody could read. graph-service
refuses to act on either when the graph knows branches — correctly, since acting
would archive the knowledge of every one of them — but its refusal can only
describe the silence. The cause is known HERE, in the process that ran git, and
it has to be said here or it is lost.

Measured 2026-08-27 (AF-379): `serena` and `v2rayN` had every hourly sweep refused
for six days, 154 passes each, while the operator-visible record said only
"empty branch report for repo <id> while the graph knows 154 branches — refusing
to mark them all deleted". git had named the cause precisely on every one of
those passes; nothing carried it out of the container.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    SyncBranchesResponse,
)
from ai_council_shared.git_branches.parents import ParentGuess
from ai_council_shared.git_branches.refs import BranchRef, BranchReport
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    BranchSyncResult,
    RepoToSync,
    _write_branches,
)


class _StubStub:
    """A graph-service that records whether it was asked to sweep at all."""

    def __init__(self) -> None:
        self.sync_calls: list[Any] = []

    async def sync_branches(self, req: Any) -> Any:  # noqa: ANN401 - proto message
        self.sync_calls.append(req)
        msg = "the sweep must not reach graph-service on an unreadable repository"
        raise AssertionError(msg)

    async def list_branches(self, req: Any) -> Any:  # noqa: ANN401 - proto message
        msg = "the known-branch read happens after the refusal, never before it"
        raise AssertionError(msg)

    async def list_stale_anchors(self, req: Any) -> Any:  # noqa: ANN401 - proto message
        msg = "the anchor repair needs refs, so it runs after the refusal, never before it"
        raise AssertionError(msg)

    async def list_unplaced_anchors(self, req: Any) -> Any:  # noqa: ANN401 - proto message
        msg = "the anchor points follow the branch write, so they are never asked about on a refusal"
        raise AssertionError(msg)

    async def list_line_cutoffs(self, req: Any) -> Any:  # noqa: ANN401 - proto message
        msg = "the line cutoffs follow the branch write, so they are never asked about on a refusal"
        raise AssertionError(msg)


def _as_stub(double: _StubStub) -> GraphServiceStub:
    """Present a double as the stub `_write_branches` is typed against.

    The doubles implement the two RPCs this path reaches for and nothing else.
    Saying so with a cast keeps the production signature honest: widening it to
    a protocol shaped like the test would make the type stop describing what the
    activity actually needs.
    """
    return cast("GraphServiceStub", double)


REPO = RepoToSync(repo_id="r-1", name="serena", default_branch="main")


@pytest.fixture()
def _no_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Silence the two probes that are not the subject.

    ``repo_tree`` answers "no directory at …" for a path that does not exist,
    and that reason is preferred over git's — correctly, since the filesystem
    is the more specific answer. Here the tree is assumed present so the test
    measures what GIT said, which is the half that was being discarded.
    """
    async def _none(_repo_dir: Path) -> str:
        return ""

    def _present(
        _clones: Path, project_id: str, repo_name: str,
    ) -> tuple[Path, str]:
        return Path("/clones") / project_id / repo_name, ""

    monkeypatch.setattr(mod, "checked_out_branch", _none)
    monkeypatch.setattr(mod, "repo_tree", _present)


@pytest.mark.usefixtures("_no_checkout")
class TestAnUnreadableRepositoryIsNotAnEmptyOne:
    async def test_the_sweep_refuses_locally_and_names_gits_own_words(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _unreadable(_repo_dir: Path) -> BranchReport:
            return BranchReport(
                refs=[],
                unreadable_reason=(
                    "fatal: detected dubious ownership in repository at "
                    "'/projects/serena'"
                ),
            )

        monkeypatch.setattr(mod, "list_branches", _unreadable)
        stub = _StubStub()
        result = BranchSyncResult()

        await _write_branches(_as_stub(stub), "p-1", REPO, {}, result, "u-1")

        assert stub.sync_calls == [], "an unproducible report must not be sent"
        assert len(result.refused) == 1
        assert "dubious ownership" in result.refused[0]
        assert "serena" in result.refused[0]
        assert result.errors == [], "a caller-fixable state is not a fault"
        assert result.repos_synced == 0

    async def test_a_repository_with_no_commits_still_reaches_the_server(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control, and it decides whether the test above measures anything.

        Both cases produce zero refs. If the refusal keyed on emptiness rather
        than on the REASON, this would refuse too — and a freshly-cloned empty
        repository would stop being swept at all.
        """
        async def _empty(_repo_dir: Path) -> BranchReport:
            return BranchReport(refs=[], unreadable_reason="")

        sent: list[Any] = []

        class _Accepting(_StubStub):
            async def sync_branches(self, req: Any) -> Any:  # noqa: ANN401
                sent.append(req)
                return _Resp()

            async def list_stale_anchors(self, req: Any) -> Any:  # noqa: ANN401
                return ListStaleAnchorsResponse()

            async def list_unplaced_anchors(self, req: Any) -> Any:  # noqa: ANN401
                return ListUnplacedAnchorsResponse()

            async def list_line_cutoffs(self, req: Any) -> Any:  # noqa: ANN401
                return ListLineCutoffsResponse()

        monkeypatch.setattr(mod, "list_branches", _empty)
        monkeypatch.setattr(mod, "_known_branches", _no_known)
        monkeypatch.setattr(mod, "_repair_parent_chains", _no_repair)
        monkeypatch.setattr(mod, "first_parent_shas", _no_trunk)
        monkeypatch.setattr(mod, "_merges_from_forge", _no_merges)
        monkeypatch.setattr(mod, "_merges_from_git", _no_merges)
        monkeypatch.setattr(mod, "_merges_from_vanished", _no_merges)
        result = BranchSyncResult()

        await _write_branches(_as_stub(_Accepting()), "p-1", REPO, {}, result, "u-1")

        assert len(sent) == 1, "an empty repository is a real answer and is sent"
        assert result.refused == []

    async def test_a_readable_repository_is_swept_normally(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The positive control: the refusal is not simply always on."""
        async def _one(_repo_dir: Path) -> BranchReport:
            return BranchReport(refs=[BranchRef(name="main", tip_sha="a" * 40)])

        sent: list[Any] = []

        class _Accepting(_StubStub):
            async def sync_branches(self, req: Any) -> Any:  # noqa: ANN401
                sent.append(req)
                return _Resp()

            async def list_stale_anchors(self, req: Any) -> Any:  # noqa: ANN401
                return ListStaleAnchorsResponse()

            async def list_unplaced_anchors(self, req: Any) -> Any:  # noqa: ANN401
                return ListUnplacedAnchorsResponse()

            async def list_line_cutoffs(self, req: Any) -> Any:  # noqa: ANN401
                return ListLineCutoffsResponse()

        monkeypatch.setattr(mod, "list_branches", _one)
        monkeypatch.setattr(mod, "_known_branches", _no_known)
        monkeypatch.setattr(mod, "_repair_parent_chains", _no_repair)
        monkeypatch.setattr(mod, "first_parent_shas", _no_trunk)
        monkeypatch.setattr(mod, "_merges_from_forge", _no_merges)
        monkeypatch.setattr(mod, "_merges_from_git", _no_merges)
        monkeypatch.setattr(mod, "_merges_from_vanished", _no_merges)
        monkeypatch.setattr(mod, "rank_parent", _no_parent)
        result = BranchSyncResult()

        await _write_branches(_as_stub(_Accepting()), "p-1", REPO, {}, result, "u-1")

        assert len(sent) == 1
        assert [b.name for b in sent[0].branches] == ["main"]
        assert result.refused == []
        assert result.repos_synced == 1


def _Resp() -> SyncBranchesResponse:  # noqa: N802 — reads as a type at the call sites
    """The REAL response message. A narrow hand-written slice of it goes stale silently:
    a field the sweep starts reporting and the slice does not carry is caught by
    ``sync_project_branches`` and filed as a per-repository ERROR, indistinguishable from a repository
    that genuinely could not be swept."""
    return SyncBranchesResponse(branches_upserted=1)


async def _no_known(*_a: object, **_k: object) -> mod.KnownBranches:
    return mod.KnownBranches()


async def _no_repair(*_a: object, **_k: object) -> tuple[dict[str, str], list[str]]:
    return {}, []


async def _no_trunk(*_a: object, **_k: object) -> list[str]:
    return []


async def _no_merges(*_a: object, **_k: object) -> list[Any]:
    return []


async def _no_parent(*_a: object, **_k: object) -> ParentGuess:
    return ParentGuess("", inferred=True)
