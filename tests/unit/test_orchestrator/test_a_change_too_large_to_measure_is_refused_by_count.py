"""A change whose file list is heavier than one answer is refused BY COUNT, not by a wall
(ADR-169).

`measure_review_change` answers with every changed file — the denominator a review is planned
from — and that answer is a Temporal message, refused over 2 MiB. At ten times big-crm's largest
run (2 700 files) it weighs a few hundred kilobytes and is carried; a change several times larger
would cross the wall, and the review would fail with the server's sentence one hop from anyone
who could act on it. So the doer weighs its answer and, over
`REVIEW_CHANGE_ANSWER_CAP_BYTES`, refuses with the number of files and how many one review
carries — a sentence about the CHANGE, which is what the person can do something about.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.changes import ChangedFiles
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import (
    REVIEW_CHANGE_ANSWER_CAP_BYTES,
    ReviewChangeMeasurement,
)
from orchestrator_service.activities import review_change

from tests.scale_profile import BIG_CRM, HEADROOM


def _files(count: int) -> tuple[ChangedFile, ...]:
    return tuple(
        ChangedFile(
            operation="modified",
            path=f"extensions/k3crmExt/app/src/containers/view-widgets/m{i:05d}/component.spec.ts",
            blob_sha=f"{i:040x}", mode="100644",
        )
        for i in range(count)
    )


async def _measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int,
) -> ReviewChangeMeasurement:
    (tmp_path / "review-material" / "p" / "r").mkdir(parents=True)
    files = _files(count)

    async def _changed(_repo: Path, *, base: str, head: str) -> ChangedFiles:
        return ChangedFiles(files=files)

    monkeypatch.setattr(review_change.settings, "clones_dir", str(tmp_path))
    monkeypatch.setattr(review_change, "tree_unreadable_reason", lambda _path: "")
    monkeypatch.setattr(review_change, "changed_files", _changed)
    return await review_change.measure_review_change("p", "r", "a" * 40, "b" * 40)


@pytest.mark.asyncio
async def test_ten_times_the_largest_run_is_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = await _measure(tmp_path, monkeypatch, BIG_CRM.review_files * HEADROOM)

    assert answer.reason == ""
    assert len(answer.files) == BIG_CRM.review_files * HEADROOM
    assert wire_bytes(answer) <= REVIEW_CHANGE_ANSWER_CAP_BYTES


@pytest.mark.asyncio
async def test_a_change_over_the_cap_is_refused_with_its_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    count = 20_000
    answer = await _measure(tmp_path, monkeypatch, count)

    assert answer.files == []
    assert f"{count} files" in answer.reason
    assert "at most" in answer.reason
    assert "Next step" in answer.reason
    assert wire_bytes(answer) <= REVIEW_CHANGE_ANSWER_CAP_BYTES
