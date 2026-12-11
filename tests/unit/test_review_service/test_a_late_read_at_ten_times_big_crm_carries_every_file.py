"""The late read of a review, at ten times the largest measured, carries every file (ADR-169).

After the model has answered, a review reads the hunks of every file a finding named, to place the
findings on lines. Until ADR-169 that was ONE `ReviewHunksWorkflow` answer, and the answer is a
Temporal message refused over 2 MiB. big-crm's largest run (270 files) has a `git diff` of
1 010 628 bytes, a quarter of it non-ASCII — three times its UTF-8 bytes on the wire — so ten
times that is ~15 MB in one answer. This drives the review-service half — the measurer and the
reader a run asks — against a double of the workflow whose doer is the REAL activity
(`orchestrator_service.activities.review_hunks.measure_review_hunks`, git replaced by the
generated diff), and whose server refuses a start or a result at the walls with their measured
sentences:

    files        2 700, every one named by a finding — the heaviest read a run can ask
    diff         10 106 280 bytes of UTF-8 (1 010 628 x 10), 23.5 % non-ASCII as measured
    one file     796 060 bytes (the largest measured, 79 606, x 10)

Every file either comes back with its hunks or is NAMED as too heavy for one answer; no answer
reaches a wall; the pages cover the files in order, once each.

**What this does NOT establish.** Git itself is replaced: `diff_hunks` is tested against real
repositories elsewhere, and what is under test is what crosses Temporal. Nor time: each page is a
prologue and a diff, and the pages run one after another.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.git_branches.changes import DiffHunks
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.workflows.review_change import ReviewHunksInput
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from orchestrator_service.activities import review_hunks as doer
from review_service import change_measurer
from review_service.domain.unit_identity import DiffFile
from temporalio.client import WorkflowFailureError
from temporalio.converter import DataConverter
from temporalio.exceptions import TerminatedError
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import (
    BIG_CRM,
    HEADROOM,
    TEMPORAL_BLOB_LIMIT,
    TEMPORAL_BLOB_REFUSAL,
    TEMPORAL_GRPC_LIMIT,
    TEMPORAL_GRPC_REFUSAL,
    diff_lines,
)

_FILES = BIG_CRM.review_files * HEADROOM
_DIFF_BYTES = BIG_CRM.review_diff_bytes * HEADROOM
_NONASCII = BIG_CRM.review_diff_nonascii_bytes / BIG_CRM.review_diff_bytes
_LARGEST = BIG_CRM.largest_file_diff_bytes * HEADROOM
_ADDRESS = ReviewMaterialAddress(
    project_id="ad000000-5f57-44b1-ad65-f833eccb8d0f", repo_id="rid",
    base_sha="a" * 40, head_sha="b" * 40,
)


def _world() -> tuple[list[ChangedFile], list[DiffHunk]]:
    files = [
        ChangedFile(operation="M", path=f"modules/m{i // 10:03d}/src/file_{i}.py")
        for i in range(_FILES)
    ]
    each = (_DIFF_BYTES - _LARGEST) // (_FILES - 1)
    hunks = [
        DiffHunk(
            file_path=file.path, new_start=1,
            lines=diff_lines(_LARGEST if i == 0 else each, nonascii=_NONASCII, seed=i),
        )
        for i, file in enumerate(files)
    ]
    return files, hunks


class _TheWorkflowAtItsWalls:
    """`ReviewHunksWorkflow` as far as the caller can see it: its doer is the real activity, and
    Temporal refuses a start or a result over a wall with the measured sentence."""

    def __init__(self, hunks: Sequence[DiffHunk], tmp: Path) -> None:
        self._hunks = hunks
        self._tmp = tmp
        self.starts: list[int] = []
        self.results: list[int] = []

    async def start_workflow(self, name: str, arg: object, **_: object) -> _Handle:
        assert isinstance(arg, ReviewHunksInput)
        size = await _encoded(arg)
        if size > TEMPORAL_GRPC_LIMIT:
            raise RPCError(TEMPORAL_GRPC_REFUSAL, RPCStatusCode.RESOURCE_EXHAUSTED, b"")
        if size > TEMPORAL_BLOB_LIMIT:
            raise RPCError(TEMPORAL_BLOB_REFUSAL, RPCStatusCode.INVALID_ARGUMENT, b"")
        self.starts.append(size)
        answer = await self._doer(arg)
        weight = await _encoded(answer)
        self.results.append(weight)
        if weight > TEMPORAL_BLOB_LIMIT:
            return _Handle(failure=WorkflowFailureError(cause=TerminatedError(
                "BadScheduleActivityAttributes: "
                "CompleteWorkflowExecutionCommandAttributes.Result exceeds size limit.",
            )))
        return _Handle(answer=answer)

    async def _doer(self, arg: ReviewHunksInput) -> Any:  # noqa: ANN401
        wanted = {f.path for f in arg.files}

        async def _diff(_repo: Path, *, base: str, head: str, files: object) -> DiffHunks:
            return DiffHunks(hunks=tuple(h for h in self._hunks if h.file_path in wanted))

        (self._tmp / "review-material" / arg.address.project_id / arg.address.repo_id).mkdir(
            parents=True, exist_ok=True,
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(doer.settings, "clones_dir", str(self._tmp))
            patch.setattr(doer, "tree_unreadable_reason", lambda _path: "")
            patch.setattr(doer, "diff_hunks", _diff)
            return await doer.measure_review_hunks(
                arg.address.project_id, arg.address.repo_id,
                arg.address.base_sha, arg.address.head_sha, list(arg.files),
            )


class _Handle:
    def __init__(self, *, answer: object = None, failure: Exception | None = None) -> None:
        self._answer = answer
        self._failure = failure

    async def result(self) -> object:
        if self._failure is not None:
            raise self._failure
        return self._answer

    async def describe(self) -> object:
        await asyncio.Event().wait()
        raise AssertionError  # pragma: no cover

    def fetch_history_events(self) -> object:  # pragma: no cover - never reached
        raise AssertionError


async def _encoded(value: object) -> int:
    payloads = await DataConverter.default.encode([value])
    return sum(len(p.data) for p in payloads)


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    files, hunks = _world()
    server = _TheWorkflowAtItsWalls(hunks, tmp_path_factory.mktemp("clones"))
    measurer = change_measurer.TemporalChangeMeasurer(host="h", namespace="n", task_queue="q")
    measurer._client = server  # type: ignore[assignment]  # noqa: SLF001 - the seam
    reader = change_measurer.MeasuredHunkReader(measurer)
    reading = asyncio.run(reader(
        [DiffFile(operation="modified", path=f.path) for f in files], address=_ADDRESS,
    ))
    return {"files": files, "hunks": hunks, "server": server, "reading": reading}


def test_the_world_is_ten_times_big_crm(measured: dict[str, Any]) -> None:
    hunks = measured["hunks"]
    utf8 = sum(len("\n".join(h.lines).encode("utf-8")) + 1 for h in hunks)
    assert utf8 >= _DIFF_BYTES
    assert len(measured["files"]) == _FILES


def test_no_answer_reaches_a_wall(measured: dict[str, Any]) -> None:
    server = measured["server"]
    assert server.results, "nothing was read"
    assert max(server.results) <= TEMPORAL_BLOB_LIMIT, (
        f"an answer of {max(server.results)} bytes crossed the result wall"
    )
    assert max(server.starts) <= TEMPORAL_BLOB_LIMIT


def test_every_file_comes_back_or_is_named(measured: dict[str, Any]) -> None:
    reading = measured["reading"]
    carried = {h.file_path for h in reading.hunks}
    named = {
        f.path for f in measured["files"] if f.path in reading.unreadable_reason
    }
    missing = [f.path for f in measured["files"] if f.path not in carried | named]
    assert not missing, (
        f"{len(missing)} file(s) neither carried nor named, e.g. {missing[:3]}: "
        f"{reading.unreadable_reason[:300]}"
    )
    assert not carried & named, "a file both came back and was called too heavy"


def test_the_hunks_come_back_in_order_and_once(measured: dict[str, Any]) -> None:
    reading = measured["reading"]
    order = list(dict.fromkeys(h.file_path for h in reading.hunks))
    expected = [f.path for f in measured["files"] if f.path in set(order)]
    assert order == expected
    assert len(reading.hunks) == len(order), "a file's hunks came back twice"


def test_it_took_pages_not_one_answer(measured: dict[str, Any]) -> None:
    """The discriminating half: one answer could not have held this read."""
    server = measured["server"]
    assert len(server.results) > 1
    assert sum(server.results) > TEMPORAL_BLOB_LIMIT
