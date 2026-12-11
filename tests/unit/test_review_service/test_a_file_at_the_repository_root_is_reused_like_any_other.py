"""A file at the repository root is reused on the next run like a file anywhere else.

`group_units` anchors a unit at ``posixpath.dirname`` of its path, and for a file
at the root that is ``""`` — a DIRECTORY, the root one. `fingerprint` read the
same empty string as "the anchor is unknown" and refused, so a root file never got
a usable fingerprint, was never stored, and went back to the model on every run.

Measured 2026-09-23 on git_test: `review/block6-acceptance` (one new file,
`export_report.py`, at the root) re-run with nothing moved came back
``reused 0 · checked 1`` with ``rechecked_because`` "the group anchor is unknown,
so a result obtained beside different neighbours could be reused here" — a paid
model call per run, and a new verdict each time for the same bytes.

Driven through the real `run_review`, because the helper the sibling file uses
derives its anchor with ``rsplit("/", 1)[0]``, which for a root file returns the
file's own name and so cannot express the case at all.
"""

from __future__ import annotations

import pytest
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import restore_results
from review_service.domain.run import RunReport, run_review
from review_service.domain.unit_identity import DiffFile, supplied_files

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _rules,
)

#: One file at the root and — the control — one inside a directory. Without the
#: control an implementation that re-reviewed EVERYTHING on every run would fail
#: this file for the right-looking reason, and one that reused everything blindly
#: would pass it.
_ROOT = "export_report.py"
_NESTED = "pkg/counter.py"


async def _run(*, judge: _Judge, stored: dict | None = None) -> RunReport:
    paths = [_ROOT, _NESTED]
    hunks = [_hunk(p) for p in paths]
    files = [DiffFile(operation="added", path=p) for p in paths]
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(*paths),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored=stored or {}, judge=judge,
        allow_reuse=True, units_per_call=MAX_UNITS_PER_CALL, tree=_OVERLAY, whole_change=False,
    )


@pytest.mark.asyncio
async def test_a_second_run_over_an_unchanged_root_file_asks_the_model_nothing() -> None:
    first = await _run(judge=_Judge())
    stored = restore_results([node.properties for node in first.nodes])
    assert set(stored) == {_ROOT, _NESTED}, (
        f"the first run must store BOTH units, root included — stored {sorted(stored)}"
    )

    judge = _Judge()
    second = await _run(judge=judge, stored=stored)

    asked = [unit.path for call in judge.asked for unit in call.units]
    assert asked == [], f"re-reviewed with nothing moved: {asked}"
    assert second.coverage.reused == 2
    assert second.coverage.rechecked_because == {}


@pytest.mark.asyncio
async def test_the_first_run_signs_the_root_file_rather_than_refusing_it() -> None:
    """The refusal is visible one step earlier than reuse: a unit whose fingerprint was
    refused is re-checked WITH a reason, and the report counts it."""
    report = await _run(judge=_Judge())

    assert report.coverage.rechecked_because == {} or all(
        "anchor" not in reason for reason in report.coverage.rechecked_because
    ), report.coverage.rechecked_because
