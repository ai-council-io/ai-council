"""A hunks read answers in pages its own size can never push past the wall (ADR-169).

Until ADR-169 the late read of a review handed back the material of every file a finding named in
ONE answer — the activity's result, then the workflow's, each refused by Temporal over 2 MiB. At
ten times big-crm's largest run that is ~15 MB (1 010 628 bytes of `git diff` measured on it, a
quarter non-ASCII, three times its UTF-8 bytes on the wire). Now the DOER bounds its answer: it
weighs each file's hunks the way Temporal will carry them (`temporal_wire.wire_bytes`), carries
files while they fit `REVIEW_HUNKS_ANSWER_CAP_BYTES`, says where it stopped (``unread_from``), and
names a file whose material alone is heavier than an answer may be (``too_large``).

The paging is a pure function over git's answer, tested here on inputs where the wrong version
answers differently; the activity around it is driven once with git replaced, to hold that it is
the function the activity answers through.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.changes import DiffHunks
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.temporal_wire import wire_bytes
from ai_council_shared.workflows.review_change import (
    REVIEW_HUNKS_ANSWER_CAP_BYTES,
    ReviewHunksMeasurement,
)
from orchestrator_service.activities import review_hunks
from orchestrator_service.activities.review_hunks import page_of_hunks


def _files(count: int) -> list[ChangedFile]:
    return [ChangedFile(operation="M", path=f"src/f{i:04d}.py") for i in range(count)]


def _hunks_of(file: ChangedFile, *, lines: int, text: str = "x = 1") -> list[DiffHunk]:
    return [DiffHunk(file_path=file.path, new_start=1, lines=(f"+{text}",) * lines)]


class TestThePage:
    def test_a_small_answer_is_whole(self) -> None:
        files = _files(3)
        hunks = [h for f in files for h in _hunks_of(f, lines=3)]

        page = page_of_hunks(files, hunks, cap=REVIEW_HUNKS_ANSWER_CAP_BYTES)

        assert (page.hunks, page.unread_from, page.too_large) == (hunks, 0, {})

    def test_an_answer_over_the_cap_stops_where_it_fills_and_says_where(self) -> None:
        files = _files(10)
        hunks = [h for f in files for h in _hunks_of(f, lines=200)]
        one_file = wire_bytes(_hunks_of(files[0], lines=200))

        page = page_of_hunks(files, hunks, cap=one_file * 4)

        assert 0 < page.unread_from < len(files)
        carried = {h.file_path for h in page.hunks}
        assert carried == {f.path for f in files[:page.unread_from]}
        assert wire_bytes(page) <= one_file * 4

    def test_the_pages_together_carry_every_file_once(self) -> None:
        """Asked again from where it stopped, until it stops stopping."""
        files = _files(25)
        hunks = [h for f in files for h in _hunks_of(f, lines=50 + 10 * (int(f.path[-7:-3]) % 7))]
        cap = wire_bytes(_hunks_of(files[0], lines=120)) * 3
        seen: list[str] = []
        asked = files
        for _ in range(len(files)):
            page = page_of_hunks(asked, [h for h in hunks if h.file_path in {f.path for f in asked}], cap=cap)
            seen.extend(dict.fromkeys(h.file_path for h in page.hunks))
            if not page.unread_from:
                break
            asked = asked[page.unread_from:]
        assert seen == [f.path for f in files]

    def test_a_file_heavier_than_an_answer_is_named_and_the_rest_still_carried(self) -> None:
        files = _files(3)
        heavy = files[1]
        hunks = [
            *_hunks_of(files[0], lines=5),
            *_hunks_of(heavy, lines=5000, text="значение = вычислить()  # кириллица весит втрое"),
            *_hunks_of(files[2], lines=5),
        ]
        cap = 64 * 1024

        page = page_of_hunks(files, hunks, cap=cap)

        assert set(page.too_large) == {heavy.path}
        assert page.too_large[heavy.path] > cap
        assert {h.file_path for h in page.hunks} == {files[0].path, files[2].path}
        assert page.unread_from == 0

    def test_the_weight_is_the_wires_not_the_texts(self) -> None:
        """Cyrillic costs six bytes a character on the wire and two in UTF-8: a page measured by
        ``len(text.encode())`` would carry three times the cap in a Russian-heavy diff."""
        files = _files(40)
        hunks = [h for f in files for h in _hunks_of(f, lines=40, text="русский текст правила " * 3)]
        cap = 256 * 1024

        page = page_of_hunks(files, hunks, cap=cap)

        assert page.unread_from, "this input fits one page; it does not discriminate"
        assert wire_bytes(page) <= cap

    def test_a_file_with_no_hunks_costs_nothing_and_is_not_a_stop(self) -> None:
        """A binary change or a pure rename answers with no lines: carried as nothing, never as
        a reason to stop the page or to call the file too large."""
        files = _files(3)
        hunks = [*_hunks_of(files[0], lines=3), *_hunks_of(files[2], lines=3)]

        page = page_of_hunks(files, hunks, cap=REVIEW_HUNKS_ANSWER_CAP_BYTES)

        assert (page.unread_from, page.too_large) == (0, {})


@pytest.mark.asyncio
async def test_the_activity_answers_through_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = _files(30)
    hunks = [h for f in files for h in _hunks_of(f, lines=6000)]
    assert wire_bytes(hunks) > REVIEW_HUNKS_ANSWER_CAP_BYTES, "the input fits one answer"
    repo = tmp_path / "review-material" / "p" / "r"
    repo.mkdir(parents=True)

    async def _diff(repo_dir: Path, *, base: str, head: str, files: list[ChangedFile]) -> DiffHunks:
        wanted = {f.path for f in files}
        return DiffHunks(hunks=tuple(h for h in hunks if h.file_path in wanted))

    monkeypatch.setattr(review_hunks.settings, "clones_dir", str(tmp_path))
    monkeypatch.setattr(review_hunks, "tree_unreadable_reason", lambda _path: "")
    monkeypatch.setattr(review_hunks, "diff_hunks", _diff)

    answer = await review_hunks.measure_review_hunks("p", "r", "base", "head", files)

    assert isinstance(answer, ReviewHunksMeasurement)
    assert answer.unread_from
    assert wire_bytes(answer) <= REVIEW_HUNKS_ANSWER_CAP_BYTES
