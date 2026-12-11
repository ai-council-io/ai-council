"""The late hunk read asks again from where each answer stopped, and every way that can go wrong
has a sentence (ADR-169).

`TemporalChangeMeasurer.hunks` sends the files in requests bounded by their own weight, and asks
each request again from the index its answer stopped at, until an answer is whole. The ×10 test
next door drives the real doer; this one scripts the answers, to reach the edges a real doer does
not produce: a page that makes no progress, a page that fails after others succeeded, and a
request list too heavy for one message.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import ReviewHunksInput, ReviewHunksMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.change_measurer import (
    HUNKS_REQUEST_CAP_BYTES,
    MeasurementOutcome,
    TemporalChangeMeasurer,
)

_ADDRESS = ReviewMaterialAddress(project_id="p", repo_id="r", base_sha="a" * 40, head_sha="b" * 40)


def _files(count: int, *, width: int = 10) -> list[ChangedFile]:
    return [ChangedFile(operation="M", path=f"src/{'d' * width}/f{i:05d}.py") for i in range(count)]


def _hunk(file: ChangedFile) -> DiffHunk:
    return DiffHunk(file_path=file.path, new_start=1, lines=("+x = 1",))


class _Scripted:
    """Answers each start from a script: a function of the files asked about."""

    def __init__(self, answer: object) -> None:
        self._answer = answer
        self.asked: list[list[str]] = []

    async def start_workflow(self, _name: str, arg: object, **_: object) -> _Handle:
        assert isinstance(arg, ReviewHunksInput)
        self.asked.append([f.path for f in arg.files])
        return _Handle(self._answer(arg.files))  # type: ignore[operator]


class _Handle:
    def __init__(self, answer: object) -> None:
        self._answer = answer

    async def result(self) -> object:
        return self._answer

    async def describe(self) -> object:
        await asyncio.Event().wait()
        raise AssertionError  # pragma: no cover

    def fetch_history_events(self) -> object:  # pragma: no cover
        raise AssertionError


def _measurer(client: _Scripted) -> TemporalChangeMeasurer:
    measurer = TemporalChangeMeasurer(host="h", namespace="n", task_queue="q")
    measurer._client = client  # type: ignore[assignment]  # noqa: SLF001 - the seam
    return measurer


@pytest.mark.asyncio
async def test_each_answer_is_asked_on_from_where_it_stopped() -> None:
    files = _files(7)

    def three_a_page(asked: Sequence[ChangedFile]) -> ReviewHunksMeasurement:
        page = list(asked)[:3]
        return ReviewHunksMeasurement(
            hunks=[_hunk(f) for f in page], unread_from=3 if len(asked) > 3 else 0,
        )

    client = _Scripted(three_a_page)
    reading = await _measurer(client).hunks(_ADDRESS, files)

    assert reading.outcome is MeasurementOutcome.MEASURED
    assert [h.file_path for h in reading.measurement.hunks] == [f.path for f in files]
    assert [len(a) for a in client.asked] == [7, 4, 1]


@pytest.mark.asyncio
async def test_an_answer_that_makes_no_progress_is_refused_not_asked_forever() -> None:
    client = _Scripted(lambda asked: ReviewHunksMeasurement(unread_from=len(asked)))

    reading = await _measurer(client).hunks(_ADDRESS, _files(4))

    assert reading.outcome is MeasurementOutcome.REFUSED
    assert "no progress" in reading.measurement.reason
    assert len(client.asked) == 1


@pytest.mark.asyncio
async def test_a_page_that_fails_keeps_what_the_pages_before_it_carried() -> None:
    files = _files(6)

    def fails_second(asked: Sequence[ChangedFile]) -> ReviewHunksMeasurement:
        if len(asked) == len(files):
            return ReviewHunksMeasurement(hunks=[_hunk(f) for f in asked[:3]], unread_from=3)
        return ReviewHunksMeasurement(reason="git could not read the second page")

    reading = await _measurer(_Scripted(fails_second)).hunks(_ADDRESS, files)

    assert [h.file_path for h in reading.measurement.hunks] == [f.path for f in files[:3]]
    # Material OR a reason, never both (`test_a_measurement_carries_material_or_a_reason_never_both`):
    # a measurement carrying both reads as a REFUSAL of the whole read, and a reader branching
    # on that would throw the pages already read away. Why it stops short is the READING's word.
    assert reading.measurement.reason == ""
    assert reading.unread_reason == "git could not read the second page"


@pytest.mark.asyncio
async def test_a_first_page_that_fails_is_a_refusal_with_nothing_read() -> None:
    """The control: nothing was carried, so this IS a refusal, and it says so where a refusal is
    said — on the measurement, with no material and nothing "part way" about it."""
    reading = await _measurer(_Scripted(
        lambda asked: ReviewHunksMeasurement(reason="the clone went away"),
    )).hunks(_ADDRESS, _files(4))

    assert reading.measurement.hunks == []
    assert reading.measurement.reason == "the clone went away"
    assert reading.unread_reason == ""


@pytest.mark.asyncio
async def test_no_request_weighs_more_than_its_cap() -> None:
    """A file list is itself a message: 5 000 long paths weigh over a megabyte."""
    files = _files(5000, width=200)
    assert wire_bytes(files) > HUNKS_REQUEST_CAP_BYTES, "the input fits one request"

    client = _Scripted(lambda asked: ReviewHunksMeasurement(hunks=[_hunk(f) for f in asked]))
    reading = await _measurer(client).hunks(_ADDRESS, files)

    assert len(client.asked) > 1
    assert all(
        wire_bytes([f for f in files if f.path in set(paths)]) <= HUNKS_REQUEST_CAP_BYTES
        for paths in client.asked
    )
    assert [h.file_path for h in reading.measurement.hunks] == [f.path for f in files]
