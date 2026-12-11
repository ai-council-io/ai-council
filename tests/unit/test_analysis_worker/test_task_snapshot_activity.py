"""Tests for the analysis-worker task-snapshot analysis activity (T11.5.c.2.a).

``run_task_snapshot_analysis`` is the thin activity that reads a staged snapshot
tarball off the shared ``/clones`` volume and pipes it through
``analyze_task_snapshot`` (T11.5.c.1, tested separately). Here we cover the
activity's own responsibilities: the clones-dir path guard, file reading, and
arg threading. ``analyze_task_snapshot`` is mocked for unit speed/isolation.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.analysis_contract import TaskSnapshotAnalysisInput
from analysis_worker import task_local, task_snapshot
from analysis_worker.config import settings
from analysis_worker.task_snapshot import (
    _resolve_within_clones,
    run_task_snapshot_analysis,
)


def _make_targz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


@pytest.fixture
def clones_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(settings, "clones_dir", root)
    return root


class TestResolveWithinClones:
    def test_accepts_path_inside_clones(self, clones_dir: Path) -> None:
        p = clones_dir / "task-analysis" / "t" / "x.tar.gz"
        assert _resolve_within_clones(str(p)) == p.resolve()

    def test_rejects_path_outside_clones(self, clones_dir: Path) -> None:
        with pytest.raises(ValueError, match="must be under"):
            _resolve_within_clones("/etc/passwd")

    def test_rejects_traversal_escape(self, clones_dir: Path) -> None:
        with pytest.raises(ValueError, match="must be under"):
            _resolve_within_clones(str(clones_dir / ".." / "secret.tar.gz"))


@pytest.mark.asyncio
class TestRunTaskSnapshotAnalysis:
    async def test_reads_tar_and_threads_args(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        staged = clones_dir / "task-analysis" / "task-1" / "snap.tar.gz"
        staged.parent.mkdir(parents=True)
        targz = _make_targz({"src/app.py": b"x = 1\n"})
        staged.write_bytes(targz)

        captured: dict[str, Any] = {}

        # `**kwargs`, not a hand-written copy of the real signature: this fake
        # restated `analyze_task_snapshot`'s parameters, so adding a field to
        # the contract reddened this test with a TypeError that says nothing
        # about what it asserts. What the activity must thread is checked
        # against the REAL signature in the test below, not against this list.
        async def fake_analyze(
            snapshot_targz: bytes, project_id: str,
            languages: list[str] | None = None, **kwargs: Any,
        ) -> dict[str, Any]:
            captured["bytes"] = snapshot_targz
            captured["project_id"] = project_id
            captured["languages"] = languages
            captured.update(kwargs)
            return {"format_version": "1.0", "ok": True}

        monkeypatch.setattr(task_snapshot, "analyze_task_snapshot", fake_analyze)

        report = await run_task_snapshot_analysis(TaskSnapshotAnalysisInput(
            snapshot_path=str(staged), project_id="proj-9", languages=["python"],
            generated_at="2026-05-28T00:00:00+00:00",
            task_id="task-7",
            changed_paths=["src/app.py"],
            repo_segment="app",
        ))

        assert report == {"format_version": "1.0", "ok": True}
        # Read the exact bytes off the shared volume and passed them through.
        assert captured["bytes"] == targz
        assert captured["project_id"] == "proj-9"
        # The overlay identity travels too (ADR-061 §4): without these the run
        # still reports, but the task's graph goes nowhere.
        assert captured["task_id"] == "task-7"
        assert captured["changed_paths"] == ["src/app.py"]
        assert captured["languages"] == ["python"]
        assert captured["generated_at"] == "2026-05-28T00:00:00+00:00"
        # D2: the coordinate system the overlay will land on. Dropped here, the
        # task's nodes sit one segment away from the base graph and override
        # nothing — an overlay that reads as empty rather than as broken.
        assert captured["repo_segment"] == "app"

    async def test_every_keyword_the_analysis_accepts_is_threaded(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Derived from the PRODUCER, so the next field cannot be forgotten.

        The activity is a pass-through, and a field it silently drops does not
        fail — the analysis runs with a default and answers plausibly. Listing
        the fields here by hand would be written by whoever forgot one, so the
        expectation is read off `analyze_task_snapshot`'s own signature.
        """
        import inspect

        staged = clones_dir / "task-analysis" / "task-1" / "snap.tar.gz"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(_make_targz({"src/app.py": b"x = 1\n"}))

        seen: dict[str, Any] = {}

        async def fake_analyze(
            snapshot_targz: bytes, project_id: str,
            languages: list[str] | None = None, **kwargs: Any,
        ) -> dict[str, Any]:
            seen.update(kwargs)
            return {}

        expected = {
            name for name, p in
            inspect.signature(task_local.analyze_task_snapshot).parameters.items()
            if p.kind is inspect.Parameter.KEYWORD_ONLY
        }
        assert len(expected) >= 3, (
            "the signature read as nearly empty — this comparison is not reading "
            "the producer, and its agreement means nothing"
        )

        monkeypatch.setattr(task_snapshot, "analyze_task_snapshot", fake_analyze)
        await run_task_snapshot_analysis(
            TaskSnapshotAnalysisInput(snapshot_path=str(staged), project_id="p"),
        )

        assert set(seen) == expected, (
            f"the activity does not thread {sorted(expected - set(seen))} — the "
            "analysis will run with a default nobody chose"
        )

    async def test_rejects_path_outside_clones(self, clones_dir: Path) -> None:
        with pytest.raises(ValueError, match="must be under"):
            await run_task_snapshot_analysis(TaskSnapshotAnalysisInput(
                snapshot_path="/tmp/evil.tar.gz", project_id="p",
            ))

    async def test_missing_file_raises(self, clones_dir: Path) -> None:
        missing = clones_dir / "task-analysis" / "t" / "gone.tar.gz"
        with pytest.raises(FileNotFoundError, match="snapshot tarball not found"):
            await run_task_snapshot_analysis(TaskSnapshotAnalysisInput(
                snapshot_path=str(missing), project_id="p",
            ))
