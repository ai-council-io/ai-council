"""A reader's base gets the number of the first observation of its line that holds it (ADR-233 BR-D2; BR-3.2b).

A reader with a working tree sends ``merge-base(HEAD, default branch)``. When the sha IS a tip the server
observed, the number is known at once (``is_tip``). Otherwise the question is left for the branch sweep — one
``:LineBase`` per line and sha — which asks git in its clone (``orchestrator_service.line_cutoffs``) and records
what it proved (``RecordLineCutoffs``), compare-and-set; until then the reader is told ``pending``, and a base git
could not place is ``unknown`` with the reason, asked again only when the line moves.

Real Neo4j and real git for the whole road: the domain function, the servicer's two RPCs and the sweep's step.
The discriminating inputs: a base inside one push (a tip-only lookup never finds it, a tip-based answer says
``is_tip``), a base older than the journal (it is observation 1, as old knowledge stays visible), a base no
observation holds yet, a shallow clone, and a force-push that ends the epoch an answer was given in.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsRequest,
    ListLineCutoffsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
)
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.line_cutoffs import CutoffAnswers, record_cutoffs
from graph_service.domain.reader_bases import (
    BASE_KNOWN,
    BASE_PENDING,
    BASE_UNKNOWN,
    BaseAnswer,
    ReaderBase,
    reader_base,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.anchor_placement import Clone
from orchestrator_service.line_cutoffs import settle_line_cutoffs

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "77777777-5555-5555-5555-777777777777"
REPO = "88888888-6666-6666-6666-888888888888"
_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    return work


async def _sweep(graph: Neo4jRepository, main: str, *, move: str = TIP_MOVE_FORWARD) -> None:
    await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=move)], merges=[],
    )


async def _base(graph: Neo4jRepository, sha: str, line: str = "main") -> ReaderBase:
    return await reader_base(graph, project_id=PID, repo_id=REPO, line=line, sha=sha)


async def _questions(graph: Neo4jRepository) -> int:
    rows = await graph.query("MATCH (q:LineBase) RETURN count(q) AS n")
    return int(rows[0]["n"])


class _Stub:
    """The graph-service stub as the sweep calls it, answered by the real servicer over the real graph."""

    def __init__(self, graph: Neo4jRepository) -> None:
        self._rpcs = BranchSyncRpcs()
        self._rpcs._repo = graph  # noqa: SLF001 — the mixin's one dependency
        self.bases_listed = 0
        self.bases_recorded = 0

    async def list_line_cutoffs(self, request: ListLineCutoffsRequest) -> ListLineCutoffsResponse:
        answer = await self._rpcs.list_line_cutoffs(request)
        self.bases_listed += len(answer.bases)
        return answer

    async def record_line_cutoffs(self, request: RecordLineCutoffsRequest) -> RecordLineCutoffsResponse:
        answer = await self._rpcs.record_line_cutoffs(request)
        self.bases_recorded += answer.bases_recorded
        return answer


async def _settle(graph: Neo4jRepository, work: Path, *, shallow: bool = False) -> _Stub:
    stub = _Stub(graph)
    result = BranchSyncResult()
    await settle_line_cutoffs(
        stub, PID, RepoToSync(name="", repo_id=REPO), result,  # type: ignore[arg-type]
        Clone(work, shallow=shallow, beat=lambda _what: None),
    )
    assert result.errors == []
    return stub


class TestABaseTheJournalNames:
    async def test_a_tip_the_server_observed_is_known_at_once_and_asks_nothing(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[0])
        await _sweep(graph, c[2])

        assert await _base(graph, c[0]) == ReaderBase(state=BASE_KNOWN, seq=1, is_tip=True, epoch=1)
        assert await _base(graph, c[2]) == ReaderBase(state=BASE_KNOWN, seq=2, is_tip=True, epoch=1)
        assert await _questions(graph) == 0, "a base the journal names leaves no question for the sweep"


class TestABaseOnlyGitCanPlace:
    async def test_a_base_inside_one_push_is_asked_once_and_placed_by_the_sweep(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """main was observed at c1, then at c3 (c2 and c3 pushed together). A reader cut at c2 is in
        observation 2, and c2 is not its tip."""
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(4)]
        await _sweep(graph, c[1])
        await _sweep(graph, c[3])

        assert (await _base(graph, c[2])).state == BASE_PENDING
        assert (await _base(graph, c[2])).state == BASE_PENDING
        assert await _questions(graph) == 1, "the same base asked twice is one question"

        stub = await _settle(graph, work)

        assert stub.bases_listed == 1 and stub.bases_recorded == 1
        assert await _base(graph, c[2]) == ReaderBase(state=BASE_KNOWN, seq=2, is_tip=False, epoch=1)
        assert (await _settle(graph, work)).bases_listed == 0, "an answered base is not asked again"

    async def test_a_base_older_than_the_journal_is_the_first_observation(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[2])
        await _base(graph, c[0])

        await _settle(graph, work)

        assert await _base(graph, c[0]) == ReaderBase(state=BASE_KNOWN, seq=1, is_tip=False, epoch=1)

    async def test_a_base_no_observation_holds_is_unknown_until_the_line_moves_onto_it(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The reader's origin/main is ahead of what the server observed: no observation holds the base yet."""
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[0])
        assert (await _base(graph, c[1])).state == BASE_PENDING

        await _settle(graph, work)

        unknown = await _base(graph, c[1])
        assert unknown.state == BASE_UNKNOWN and unknown.seq == 0
        assert "no observation of main" in unknown.reason, unknown
        assert (await _settle(graph, work)).bases_listed == 0, "asked again only when the line moves"

        await _sweep(graph, c[2])
        assert (await _base(graph, c[1])).state == BASE_PENDING, "the line moved: the old unknown no longer holds"
        await _settle(graph, work)
        assert await _base(graph, c[1]) == ReaderBase(state=BASE_KNOWN, seq=2, is_tip=False, epoch=1)

    async def test_a_shallow_clone_that_cannot_tell_records_the_reason(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(4)]
        shallow = tmp_path / "shallow"
        _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{work}", str(shallow))
        await _sweep(graph, c[3])
        await _base(graph, c[0])

        await _settle(graph, shallow, shallow=True)

        unknown = await _base(graph, c[0])
        assert unknown.state == BASE_UNKNOWN and "could not say" in unknown.reason, unknown
        assert (await _settle(graph, shallow, shallow=True)).bases_listed == 0

    async def test_a_force_push_ends_the_epoch_an_answer_was_given_in(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """c1 was placed in observation 2 of epoch 1; a force-push to c2 opens epoch 2, where the old number means
        nothing. The reader waits for the sweep again rather than read observation 2 of a history that ended."""
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(4)]
        await _sweep(graph, c[0])
        await _sweep(graph, c[3])
        await _base(graph, c[1])
        await _settle(graph, work)
        assert await _base(graph, c[1]) == ReaderBase(state=BASE_KNOWN, seq=2, is_tip=False, epoch=1)

        await _sweep(graph, c[2], move=TIP_MOVE_REWRITTEN)

        assert (await _base(graph, c[2])) == ReaderBase(state=BASE_KNOWN, seq=3, is_tip=True, epoch=2), (
            "the new epoch's journal names its own tip"
        )
        assert (await _base(graph, c[1])).state == BASE_PENDING, "an answer is never read across epochs"
        assert (await _settle(graph, work)).bases_listed == 1
        assert await _base(graph, c[1]) == ReaderBase(state=BASE_KNOWN, seq=3, is_tip=False, epoch=2)


class TestWhatTheGraphTakes:
    async def test_a_line_the_graph_does_not_hold_is_unknown_and_asks_nothing(self, graph: Neo4jRepository) -> None:
        answer = await _base(graph, "a" * 40)
        assert answer.state == BASE_UNKNOWN and "main" in answer.reason
        assert await _questions(graph) == 0

    async def test_a_base_that_is_not_a_full_sha_is_refused(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="full commit sha"):
            await _base(graph, "HEAD~1")

    async def test_an_observation_of_another_sha_is_not_written(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[0])
        await _sweep(graph, c[2])
        await _base(graph, c[1])

        recorded = await record_cutoffs(
            graph, project_id=PID, repo_id=REPO,
            answers=CutoffAnswers(bases=(BaseAnswer(line="main", base_sha=c[1], line_seq=2, seq=2, sha=c[0]),)),
        )

        assert recorded.bases == 0 and recorded.changed_since_listed == 1
        assert (await _base(graph, c[1])).state == BASE_PENDING

    async def test_an_unknown_for_a_journal_that_moved_since_the_listing_is_not_written(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[0])
        await _base(graph, c[1])
        await _sweep(graph, c[2])

        recorded = await record_cutoffs(
            graph, project_id=PID, repo_id=REPO,
            answers=CutoffAnswers(bases=(
                BaseAnswer(line="main", base_sha=c[1], line_seq=1, unknown="asked at observation 1"),
            )),
        )

        assert recorded.bases == 0
        assert (await _base(graph, c[1])).state == BASE_PENDING

    async def test_a_number_without_the_commit_git_found_is_refused(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="observation"):
            await record_cutoffs(
                graph, project_id=PID, repo_id=REPO,
                answers=CutoffAnswers(bases=(BaseAnswer(line="main", base_sha="b" * 40, line_seq=1, seq=1),)),
            )
