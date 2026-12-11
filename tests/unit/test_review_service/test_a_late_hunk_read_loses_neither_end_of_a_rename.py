"""The seam between the run's late read and the thing that can actually read.

`run_review` asks a `HunkReader` for "these files, their hunks" and holds no
opinion about where they come from. `TemporalChangeMeasurer` answers "these files,
at this address" through the orchestrator. Between them sits one translation, and
everything it can silently drop is checked here:

    both ends of a rename    `-M` matches a rename only with the old path in the
                             pathspec. Asked for the new one alone git prints a
                             whole-file ADDITION, the reviewer is handed untouched
                             lines as new work, and every finding it raises
                             ANCHORS — the failure looks like a working review.
    new_start                a hunk without it cannot place anything
    the reason               a read that failed and a file with nothing readable
                             are both an empty hunk list
    the address              a read at other ends answers about other content

The translation is trivial and that is exactly why it is tested: nothing here is
hard, and every one of the four is invisible when it goes wrong.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.workflows.review_change import ReviewHunksMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.change_measurer import MeasuredHunkReader, MeasurementOutcome, Reading
from review_service.domain.unit_identity import DiffFile

_ADDRESS = ReviewMaterialAddress(
    project_id="pid", repo_id="repo", base_sha="base", head_sha="head",
)


class _Measurer:
    def __init__(self, answer: ReviewHunksMeasurement | None = None) -> None:
        self.answer = answer or ReviewHunksMeasurement()
        self.asked: list[tuple[ReviewMaterialAddress, list[ChangedFile]]] = []

    async def hunks(
        self, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
    ) -> Reading[ReviewHunksMeasurement]:
        self.asked.append((address, list(files)))
        # The outcome is DERIVED from the answer, as the real measurer derives
        # it: `reason` non-empty means the doer said no. The late read does not
        # branch on the outcome — its failure degrades the run instead of ending
        # it — so this fake must not be free to invent a pairing the producer
        # cannot make.
        return Reading(
            self.answer,
            MeasurementOutcome.REFUSED
            if self.answer.reason
            else MeasurementOutcome.MEASURED,
        )


@pytest.mark.asyncio
async def test_both_ends_of_a_rename_reach_the_pathspec() -> None:
    """The one field whose loss produces a REVIEW rather than an error.

    `diff_hunks` builds its pathspec from `path` and `previous_path`; a translation
    that carried only the new path would leave the old one outside what git may
    look at, and the rename would come back as a fresh file of `+` lines.
    """
    measurer = _Measurer()
    await MeasuredHunkReader(measurer)(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="api/new.py",
                  previous_path="api/old.py")],
        address=_ADDRESS,
    )

    _, files = measurer.asked[0]
    assert (files[0].path, files[0].previous_path) == ("api/new.py", "api/old.py")


@pytest.mark.asyncio
async def test_the_read_happens_at_the_address_it_was_bound_to() -> None:
    measurer = _Measurer()
    await MeasuredHunkReader(measurer)(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="a.py")], address=_ADDRESS,
    )

    assert measurer.asked[0][0] == _ADDRESS


@pytest.mark.asyncio
async def test_a_hunk_keeps_the_line_number_a_finding_is_placed_by() -> None:
    """`new_start` and `lines` are both carried and neither derives the other —
    the same pair `DiffHunk` exists to keep together."""
    measurer = _Measurer(ReviewHunksMeasurement(hunks=[
        DiffHunk(file_path="a.py", new_start=42, lines=(" ctx", "+added")),
    ]))

    reading = await MeasuredHunkReader(measurer)(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="a.py")], address=_ADDRESS,
    )

    hunk, = reading.hunks
    assert (hunk.file_path, hunk.new_start) == ("a.py", 42)
    assert hunk.lines == (" ctx", "+added")


@pytest.mark.asyncio
async def test_a_failed_read_arrives_as_a_reason_and_not_as_no_hunks() -> None:
    """Both are an empty hunk list, and they are opposite.

    Dropped, the run would place nothing and report that as nothing to place — a
    findings list with no places, indistinguishable from a change whose files hold
    no readable lines.
    """
    measurer = _Measurer(ReviewHunksMeasurement(reason="the clone went away"))

    reading = await MeasuredHunkReader(measurer)(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="a.py")], address=_ADDRESS,
    )

    assert reading.unreadable_reason == "the clone went away"
    assert reading.hunks == ()


@pytest.mark.asyncio
async def test_a_read_that_stopped_part_way_keeps_what_it_read_and_says_why() -> None:
    """ADR-169 reads in pages, and a page that fails keeps the pages before it. The measurement
    then carries the material and the READING says why it stops short — so both reach the run:
    the findings on the files read can still be placed, and the rest is named as unread."""

    class _PartWay:
        async def hunks(
            self, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
        ) -> Reading[ReviewHunksMeasurement]:
            return Reading(
                ReviewHunksMeasurement(hunks=[
                    DiffHunk(file_path="a.py", new_start=3, lines=("+added",)),
                ]),
                MeasurementOutcome.REFUSED,
                unread_reason="git could not read the second page",
            )

    reading = await MeasuredHunkReader(_PartWay())(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="a.py"), DiffFile(operation="modified", path="b.py")],
        address=_ADDRESS,
    )

    assert [hunk.file_path for hunk in reading.hunks] == ["a.py"]
    assert reading.unreadable_reason == "git could not read the second page"


@pytest.mark.asyncio
async def test_a_read_that_answered_nothing_carries_no_reason() -> None:
    """The other side of the same tri-state: asked, answered, nothing readable —
    a binary change, a pure rename. A manufactured reason here would report a
    healthy read as a failure and send the reader to check the orchestrator."""
    reading = await MeasuredHunkReader(_Measurer())(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="logo.png")], address=_ADDRESS,
    )

    assert reading.unreadable_reason == ""
    assert reading.hunks == ()


@pytest.mark.asyncio
async def test_the_reader_never_raises_at_the_run() -> None:
    """An exception here discards every answer the run already collected — the
    same reason `Judge` may not raise. The measurer's own contract is never-raise;
    this asserts the translation does not reintroduce one."""

    class _Angry:
        async def hunks(
            self, address: ReviewMaterialAddress, files: Sequence[ChangedFile],
        ) -> Reading[ReviewHunksMeasurement]:
            msg = "temporal is down"
            raise RuntimeError(msg)

    reading = await MeasuredHunkReader(_Angry())(  # type: ignore[arg-type]
        [DiffFile(operation="modified", path="a.py")], address=_ADDRESS,
    )

    assert "temporal is down" in reading.unreadable_reason
    assert reading.hunks == ()
