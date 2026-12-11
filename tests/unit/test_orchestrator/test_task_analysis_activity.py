"""Tests for the orchestrator task-analysis activities (T11.5.c.2.a/.b).

Covers ``fetch_work_tree_snapshot`` (dispatch → stage tarball on /clones → return
path), the pure RpcRequest builder, response parsing, ``cleanup_task_snapshot``
(bounded removal), and ``persist_task_analysis`` (T11.5.c.2.b — calls
task-workspace-service ``StoreTaskAnalysisReport`` → returns delta counts).
``dispatch_to_agent`` and the task-workspace stub are mocked — the agent
transport and the delta computation are exercised by their own suites.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    GetWorkTreeSnapshotResponse,
    RpcResponse,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    StoreTaskAnalysisReportRequest,
    StoreTaskAnalysisReportResponse,
    TaskAnalysisDelta,
    TaskAnalysisReport,
    TaskSmell,
)
from ai_council_shared.grpc_client import deadline_for_budget
from orchestrator_service.activities import task_analysis
from orchestrator_service.activities.dispatch_agent import DispatchToAgentResult
from orchestrator_service.config import settings
from temporalio.exceptions import ApplicationError


@pytest.fixture
def clones_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(settings, "clones_dir", root)
    return root


def _dispatch_ok(snapshot_targz: bytes, head_sha: str, file_count: int) -> object:
    rpc_response_json = RpcResponse(
        request_id="req-1",
        get_work_tree_snapshot=GetWorkTreeSnapshotResponse(
            snapshot_targz=snapshot_targz,
            head_sha=head_sha,
            file_count=file_count,
        ),
    ).to_json()

    async def _fake_dispatch(
        vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
    ) -> DispatchToAgentResult:
        _fake_dispatch.budgets.append(timeout_seconds)  # type: ignore[attr-defined]
        return DispatchToAgentResult(rpc_response_json=rpc_response_json, error="")

    _fake_dispatch.budgets = []  # type: ignore[attr-defined]
    return _fake_dispatch


class TestBuilder:
    def test_builds_valid_rpc_request(self) -> None:
        raw = task_analysis.build_get_work_tree_snapshot_rpc_request(
            request_id="abc", task_id="task-7",
        )
        payload = json.loads(raw)
        assert payload["requestId"] == "abc"
        assert payload["getWorkTreeSnapshot"]["taskId"] == "task-7"


@pytest.mark.asyncio
class TestFetchWorkTreeSnapshot:
    async def test_stages_tarball_and_returns_path(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        dispatch = _dispatch_ok(b"TARBYTES", "deadbeef", 5)
        monkeypatch.setattr(task_analysis, "dispatch_to_agent", dispatch)
        result = await task_analysis.fetch_work_tree_snapshot("task-7", "vm-1")

        # The agent is handed the same allowance Temporal gives the activity. Without it the
        # gateway applied its 60 s default to a job the workflow allowed five minutes.
        assert dispatch.budgets == [task_analysis.WORK_TREE_SNAPSHOT_BUDGET_S]  # type: ignore[attr-defined]

        assert result["head_sha"] == "deadbeef"
        assert result["file_count"] == 5
        staged = Path(result["snapshot_path"])
        assert staged.is_file()
        assert staged.read_bytes() == b"TARBYTES"
        # Staged under <clones>/task-analysis/<task_id>/.
        assert staged.parent == clones_dir / "task-analysis" / "task-7"

    async def test_empty_task_id_rejected(self, clones_dir: Path) -> None:
        with pytest.raises(ApplicationError, match="task_id is required"):
            await task_analysis.fetch_work_tree_snapshot("", "vm-1")

    async def test_dispatch_error_raises(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _fail(
            vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
        ) -> DispatchToAgentResult:
            return DispatchToAgentResult(rpc_response_json="{}", error="agent boom")

        monkeypatch.setattr(task_analysis, "dispatch_to_agent", _fail)
        with pytest.raises(ApplicationError, match="GetWorkTreeSnapshot failed"):
            await task_analysis.fetch_work_tree_snapshot("task-7", "vm-1")

    async def test_missing_oneof_branch_raises(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A well-formed RpcResponse with NO get_work_tree_snapshot branch set.
        rpc_response_json = RpcResponse(request_id="req-1").to_json()

        async def _no_branch(
            vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
        ) -> DispatchToAgentResult:
            return DispatchToAgentResult(rpc_response_json=rpc_response_json, error="")

        monkeypatch.setattr(task_analysis, "dispatch_to_agent", _no_branch)
        with pytest.raises(ApplicationError, match="missing get_work_tree_snapshot"):
            await task_analysis.fetch_work_tree_snapshot("task-7", "vm-1")

    async def test_malformed_reply_raises(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _garbage(
            vm_id: str, rpc_request_json: str, timeout_seconds: int = 0,
        ) -> DispatchToAgentResult:
            return DispatchToAgentResult(rpc_response_json="not json", error="")

        monkeypatch.setattr(task_analysis, "dispatch_to_agent", _garbage)
        with pytest.raises(ApplicationError, match="not valid JSON"):
            await task_analysis.fetch_work_tree_snapshot("task-7", "vm-1")


@pytest.mark.asyncio
class TestCleanupTaskSnapshot:
    async def test_removes_staged_tarball_and_empty_dir(self, clones_dir: Path) -> None:
        staged = clones_dir / "task-analysis" / "task-7" / "snap.tar.gz"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"x")

        await task_analysis.cleanup_task_snapshot(str(staged))

        assert not staged.exists()
        # Empty per-task dir is pruned too.
        assert not staged.parent.exists()

    async def test_missing_file_is_noop(self, clones_dir: Path) -> None:
        staged = clones_dir / "task-analysis" / "task-7" / "gone.tar.gz"
        staged.parent.mkdir(parents=True)
        # Must not raise.
        await task_analysis.cleanup_task_snapshot(str(staged))

    async def test_refuses_path_outside_staging(
        self, clones_dir: Path, tmp_path: Path,
    ) -> None:
        victim = tmp_path / "important.txt"
        victim.write_text("keep me")
        await task_analysis.cleanup_task_snapshot(str(victim))
        # The guard refused; the file is untouched.
        assert victim.exists()


def _stage_tarball(clones_dir: Path, task_id: str, name: str, *, age_s: float) -> Path:
    """Create a staged tarball with mtime ``age_s`` seconds in the past."""
    path = clones_dir / "task-analysis" / task_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    mtime = time.time() - age_s
    os.utime(path, (mtime, mtime))
    return path


@pytest.mark.asyncio
class TestSweepOrphanTaskSnapshots:
    async def test_removes_old_keeps_fresh(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "task_snapshot_orphan_max_age_seconds", 100)
        old = _stage_tarball(clones_dir, "task-old", "a.tar.gz", age_s=500)
        fresh = _stage_tarball(clones_dir, "task-fresh", "b.tar.gz", age_s=5)

        removed = await task_analysis.sweep_orphan_task_snapshots()

        assert removed == 1
        assert not old.exists()
        assert fresh.exists()

    async def test_prunes_emptied_task_dir(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "task_snapshot_orphan_max_age_seconds", 100)
        old = _stage_tarball(clones_dir, "task-old", "a.tar.gz", age_s=500)

        await task_analysis.sweep_orphan_task_snapshots()

        # Tarball gone AND its now-empty per-task dir pruned.
        assert not old.exists()
        assert not old.parent.exists()

    async def test_keeps_task_dir_with_surviving_tarball(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "task_snapshot_orphan_max_age_seconds", 100)
        # Same task dir holds one orphan + one fresh tarball.
        old = _stage_tarball(clones_dir, "task-x", "old.tar.gz", age_s=500)
        fresh = _stage_tarball(clones_dir, "task-x", "fresh.tar.gz", age_s=5)

        removed = await task_analysis.sweep_orphan_task_snapshots()

        assert removed == 1
        assert not old.exists()
        assert fresh.exists()
        assert fresh.parent.is_dir()  # not pruned — fresh survives

    async def test_missing_staging_root_is_noop(self, clones_dir: Path) -> None:
        # No task-analysis dir ever created (fresh deploy).
        assert await task_analysis.sweep_orphan_task_snapshots() == 0

    async def test_multiple_tasks_swept(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "task_snapshot_orphan_max_age_seconds", 100)
        _stage_tarball(clones_dir, "t1", "a.tar.gz", age_s=500)
        _stage_tarball(clones_dir, "t2", "b.tar.gz", age_s=500)
        _stage_tarball(clones_dir, "t3", "c.tar.gz", age_s=5)

        removed = await task_analysis.sweep_orphan_task_snapshots()

        assert removed == 2  # noqa: PLR2004 — two orphans, one fresh kept

    async def test_refuses_tarball_resolving_outside_staging(
        self, clones_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A symlinked per-task dir pointing outside the staging root must not
        let the sweep delete files elsewhere — the resolve()/relative_to guard
        skips it."""
        monkeypatch.setattr(settings, "task_snapshot_orphan_max_age_seconds", 100)
        outside = tmp_path / "outside"
        outside.mkdir()
        victim = outside / "victim.tar.gz"
        victim.write_bytes(b"keep")
        os.utime(victim, (time.time() - 500, time.time() - 500))

        staging = clones_dir / "task-analysis"
        staging.mkdir(parents=True)
        # Symlink a "task dir" to the outside directory.
        (staging / "evil").symlink_to(outside, target_is_directory=True)

        removed = await task_analysis.sweep_orphan_task_snapshots()

        assert removed == 0
        assert victim.exists()  # guard refused to delete outside the staging root


@pytest.mark.asyncio
class TestPersistTaskAnalysis:
    async def test_calls_store_and_returns_delta_counts(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, object] = {}

        async def fake_store(request: object) -> StoreTaskAnalysisReportResponse:
            captured["request"] = request
            return StoreTaskAnalysisReportResponse(
                report=TaskAnalysisReport(
                    task_id="t1",
                    delta=TaskAnalysisDelta(
                        added=[TaskSmell(smell_type="god_class")],
                        resolved=[
                            TaskSmell(smell_type="long_method"),
                            TaskSmell(smell_type="dup_code"),
                        ],
                        unchanged_count=3,
                        main_smell_count=5,
                        task_smell_count=4,
                        delta_available=True,
                    ),
                ),
            )

        stub = MagicMock()
        stub.store_task_analysis_report = AsyncMock(side_effect=fake_store)
        channel = MagicMock()
        deadlines: list[object] = []

        def _open(_cls: object, _addr: str, **kwargs: object) -> tuple[object, object]:
            deadlines.append(kwargs.get("timeout", "the generic default"))
            return stub, channel

        monkeypatch.setattr(task_analysis, "create_stub", _open)
        closed: list[object] = []
        monkeypatch.setattr(
            task_analysis, "close_channel_safely",
            AsyncMock(side_effect=lambda ch: closed.append(ch)),
        )

        report = {"format_version": "1.1", "smells": [{"smell_type": "god_class"}]}
        result = await task_analysis.persist_task_analysis(
            "t1", "proj-9", "base0", "abc123", "2026-05-28T00:00:00+00:00", report,
        )

        assert result == {
            "added": 1, "resolved": 2, "unchanged": 3,
            "main_smell_count": 5, "task_smell_count": 4, "delta_available": True,
        }
        # Report serialised + identity threaded into the request.
        req = cast("StoreTaskAnalysisReportRequest", captured["request"])
        assert req.task_id == "t1"
        assert req.project_id == "proj-9"
        assert req.base_commit == "base0"
        assert req.head_sha == "abc123"
        assert req.generated_at == "2026-05-28T00:00:00+00:00"
        assert json.loads(req.report_json) == report
        # Channel closed even on the happy path.
        assert closed == [channel]
        # The stub outlives the activity's own allowance (convention case 4): the workflow's
        # start_to_close is built from the same constant.
        assert deadlines == [deadline_for_budget(task_analysis.PERSIST_TASK_ANALYSIS_BUDGET_S)]

    async def test_channel_closed_on_store_failure(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub = MagicMock()
        stub.store_task_analysis_report = AsyncMock(
            side_effect=RuntimeError("store boom"),
        )
        channel = MagicMock()
        monkeypatch.setattr(
            task_analysis, "create_stub", lambda _cls, _addr, **_kw: (stub, channel),
        )
        closed: list[object] = []
        monkeypatch.setattr(
            task_analysis, "close_channel_safely",
            AsyncMock(side_effect=lambda ch: closed.append(ch)),
        )

        with pytest.raises(RuntimeError, match="store boom"):
            await task_analysis.persist_task_analysis(
                "t1", "p", "b", "h", "", {"smells": []},
            )
        # finally-block closed the channel despite the failure.
        assert closed == [channel]
