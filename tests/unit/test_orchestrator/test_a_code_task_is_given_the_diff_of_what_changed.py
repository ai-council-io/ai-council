"""A code task is given the diff of what changed since its entry was checked (KC-2.19, R-KR-08, R-KR-50).

`stage_knowledge_review_evidence` against a real git repository in the review clone's place: the only
thing stood in for is the run's commits. What it must not get wrong: a diff carrying hunks of the file
that touch no changed symbol while one does (the reviewer is pointed at code the entry is not about);
a file whose symbol has no place on the line given less than all of its hunks; a hunk cut in half to
fit the cap, or hunks left out without saying which; a task without a diff left without the reason;
a run failed over one task's evidence; a quote of a changed line not found in what was staged.
"""

from __future__ import annotations

import inspect
import re
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.diff_text import DiffHunk
from ai_council_shared.knowledge_review import ground_found
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA, REVIEW_MATERIAL_AREA
from graph_service.domain.claim_review_queue import SYMBOLS_PER_ENTRY
from orchestrator_service.activities import knowledge_review as steps
from orchestrator_service.activities.knowledge_review import EvidenceAsk, EvidenceFile, evidence_text
from orchestrator_service.config import settings
from orchestrator_service.workflows import knowledge_review as flow

pytestmark = pytest.mark.requirement("R-KR-08", "R-KR-50")

PID, REPO, RUN = "11111111-2222-3333-4444-555555555555", "repo-1", "run-1"
#: ``f`` sits at lines 1-2, ``g`` at lines 40-41: a change to each is its own hunk.
BEFORE = "def f(x):\n    return x\n" + "".join(f"# {n}\n" for n in range(37)) + "def g(y):\n    return y\n"
AFTER = BEFORE.replace("    return x\n", "    return x + 1\n").replace("    return y\n", "    return y * 2\n")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """The review clone with two commits: ``f`` and ``g`` both changed, and ``n.py`` added to."""
    repo = tmp_path / REVIEW_MATERIAL_AREA / PID / REPO
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.org")
    _git(repo, "config", "user.name", "t")
    (repo / "m.py").write_text(BEFORE)
    (repo / "n.py").write_text("A = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "one")
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "m.py").write_text(AFTER)
    (repo / "n.py").write_text("A = 1\nB = 2\n")
    _git(repo, "commit", "-q", "-am", "two")
    second = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(settings, "clones_dir", str(tmp_path))
    return first, second


def _staged(tmp_path: Path, name: str) -> str:
    return (tmp_path / KNOWLEDGE_REVIEW_AREA / PID / RUN / name).read_text()


async def _stage(to: str, *asks: EvidenceAsk) -> list[steps.StagedEvidence]:
    return (await steps.stage_knowledge_review_evidence(PID, RUN, REPO, to, list(asks))).evidence


async def test_the_diff_holds_the_hunks_of_the_changed_symbol_and_no_other(
    clone: tuple[str, str], tmp_path: Path,
) -> None:
    first, second = clone
    [staged] = await _stage(second, EvidenceAsk(
        request_fqn="r1", from_commit=first, files=[EvidenceFile(path="m.py", ranges=[[1, 2]])],
    ))

    assert (staged.evidence_ref, staged.note, staged.kind) == ("0.diff", "", steps.EVIDENCE_SHOWN)
    diff = _staged(tmp_path, staged.evidence_ref)
    assert "+    return x + 1" in diff
    assert "return y * 2" not in diff, "g's hunk touches no changed symbol of the task"
    assert f"--- m.py at {first[:12]}" in diff and f"+++ m.py at {second[:12]}" in diff
    # The reviewer may quote a changed line with or without its marker.
    assert ground_found("diff", "return x + 1", diff) and ground_found("diff", "+    return x + 1", diff)


async def test_a_file_whose_symbol_has_no_place_gives_all_its_hunks(
    clone: tuple[str, str], tmp_path: Path,
) -> None:
    first, second = clone
    [staged] = await _stage(second, EvidenceAsk(
        request_fqn="r1", from_commit=first,
        files=[EvidenceFile(path="m.py", ranges=[]), EvidenceFile(path="n.py", ranges=[[1, 1]])],
    ))

    diff = _staged(tmp_path, staged.evidence_ref)
    assert "return x + 1" in diff and "return y * 2" in diff
    assert "+B = 2" in diff, "n.py's only hunk touches none of its ranges: the file is given whole"


@pytest.mark.parametrize(("ask", "kind", "said"), [
    (EvidenceAsk(request_fqn="r", from_commit="", files=[EvidenceFile(path="m.py")]),
     steps.EVIDENCE_FIRST_CHECK, "the first check of the entry"),
    (EvidenceAsk(request_fqn="r", from_commit="SAME", files=[EvidenceFile(path="m.py")]),
     steps.EVIDENCE_SAME_COMMIT_OTHER_LINE, "this very commit"),
    (EvidenceAsk(request_fqn="r", from_commit="FIRST", files=[]),
     steps.EVIDENCE_NO_FILES, "name no file"),
    (EvidenceAsk(request_fqn="r", from_commit="f" * 40, files=[EvidenceFile(path="m.py")]),
     steps.EVIDENCE_GIT_UNREADABLE, "git could not diff"),
], ids=["no-commit", "same-commit", "no-file", "commit-not-in-clone"])
async def test_a_task_without_a_diff_names_its_reason_and_the_run_goes_on(
    clone: tuple[str, str], ask: EvidenceAsk, kind: str, said: str,
) -> None:
    first, second = clone
    ask.from_commit = {"SAME": second, "FIRST": first}.get(ask.from_commit, ask.from_commit)
    good = EvidenceAsk(request_fqn="ok", from_commit=first, files=[EvidenceFile(path="m.py", ranges=[[1, 2]])])

    staged, other = await _stage(second, ask, good)

    assert staged.evidence_ref == "" and said in staged.note
    assert staged.kind == kind, "the reason is not named on the request (KR-15)"
    assert other.evidence_ref, "one task's missing evidence fails no other task"


async def test_a_diff_cut_by_the_cap_is_named_as_cut_and_says_what_it_left_out(
    clone: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task whose diff was written but does not fit: the kind is its own, because the reviewer was
    given a diff, and the reason a reviewer would otherwise read as "no change" is not true."""
    first, second = clone
    ask = EvidenceAsk(
        request_fqn="r1", from_commit=first, files=[EvidenceFile(path="m.py", ranges=[[1, 2], [40, 41]])],
    )
    [whole] = await _stage(second, ask)
    monkeypatch.setattr(steps, "EVIDENCE_MAX_CHARS", len(_staged(tmp_path, whole.evidence_ref)) - 1)

    [staged] = await _stage(second, ask)

    assert staged.evidence_ref and staged.kind == steps.EVIDENCE_CUT
    assert "hunk(s) are left out" in staged.note
    assert "bodies printed with the task" in staged.note.lower()


async def test_an_unreadable_clone_leaves_every_task_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "clones_dir", str(tmp_path))

    [staged] = await _stage("c9", EvidenceAsk(request_fqn="r", from_commit="c1", files=[EvidenceFile(path="m.py")]))

    assert staged.evidence_ref == "" and "the review clone could not be read" in staged.note
    assert staged.kind == steps.EVIDENCE_CLONE_UNREADABLE


def _piece(path: str, start: int, size: int) -> str:
    """A staged hunk as `evidence_text` writes it — the header of its file, then its lines."""
    header = f"--- {path} at {'a' * 12}\n+++ {path} at {'b' * 12}\n"
    lines = "\n".join(f"+line {n}" for n in range(start, start + size))
    return f"{header}@@ +{start} @@\n{lines}\n"


def test_the_hunks_of_the_changed_symbols_come_first_so_the_cap_cuts_the_tail() -> None:
    """git names the files in its own order; the reviewer's cap must spend itself on the code the
    entry is about first (KR-15). The other file's hunk is first in git order and touches nothing."""
    files = [EvidenceFile(path="m.py", ranges=[[40, 41]])]
    other, changed = _hunk("n.py", 1, 3), _hunk("m.py", 40, 3)
    cap = len(_piece("m.py", 40, 3)) + 5

    text, note = evidence_text([other, changed], files, from_commit="a" * 40, to_commit="b" * 40, cap=cap)

    assert "m.py at" in text and "n.py at" not in text, "the cap spent itself on a file the entry is not about"
    assert "n.py (1)" in note


def _hunk(path: str, start: int, size: int) -> DiffHunk:
    return DiffHunk(file_path=path, new_start=start, lines=tuple(f"+line {n}" for n in range(size)))


def test_the_cap_keeps_whole_hunks_and_names_what_it_left_out() -> None:
    """At ten times the files one task can name: every changed symbol in a file of its own, each
    file's hunk far over its share of the cap."""
    files = [EvidenceFile(path=f"f{n}.py", ranges=[[1, 400]]) for n in range(10 * SYMBOLS_PER_ENTRY)]
    hunks = [_hunk(f"f{n}.py", 1, 400) for n in range(10 * SYMBOLS_PER_ENTRY)]

    text, note = evidence_text(hunks, files, from_commit="a" * 40, to_commit="b" * 40, cap=40_000)

    assert len(text) <= 40_000
    kept = text.count("@@ +1 @@")
    assert 0 < kept < len(hunks)
    assert text.count("+line 399") == kept, "a hunk is never cut in the middle"
    assert f"{len(hunks) - kept} hunk(s) are left out" in note
    assert f"f{len(hunks) - 1}.py (1)" in note, "the left-out hunks are named by file"


# --- a probe asked with a diff whose entry holds (KC-2.30, R-KR-08) ----------------------------


async def test_a_probe_s_diff_is_the_last_change_of_its_files_before_the_entry_was_written(
    clone: tuple[str, str], tmp_path: Path,
) -> None:
    """The entry was written over a later commit that touched only another file: the diff runs from
    the parent of the last change of ITS file, and names that parent as where the entry was checked."""
    first, second = clone
    repo = tmp_path / REVIEW_MATERIAL_AREA / PID / REPO
    (repo / "o.py").write_text("C = 3\n")
    _git(repo, "add", "o.py")
    _git(repo, "commit", "-q", "-m", "three")
    third = _git(repo, "rev-parse", "HEAD")

    [staged] = await _stage(third, EvidenceAsk(
        request_fqn="r1", diff_before=third, files=[EvidenceFile(path="m.py", ranges=[[1, 2]])],
    ))

    assert (staged.evidence_ref, staged.from_commit) == ("0.diff", first), staged.note
    diff = _staged(tmp_path, staged.evidence_ref)
    assert "+    return x + 1" in diff, "the change the entry was written over is not shown"
    assert f"--- m.py at {first[:12]}" in diff
    assert "C = 3" not in diff, "a change to a file the entry is not about was shown"


@pytest.mark.parametrize(("before", "path", "said"), [
    ("FIRST", "m.py", "has no parent"),
    ("SECOND", "z.py", "no commit at or before"),
], ids=["the-first-commit", "a-file-no-commit-changed"])
async def test_a_probe_with_no_change_to_show_says_why_and_shows_none(
    clone: tuple[str, str], before: str, path: str, said: str,
) -> None:
    first, second = clone

    [staged] = await _stage(second, EvidenceAsk(
        request_fqn="r1", diff_before={"FIRST": first, "SECOND": second}[before],
        files=[EvidenceFile(path=path, ranges=[])],
    ))

    assert (staged.evidence_ref, staged.from_commit) == ("", "")
    assert said in staged.note and staged.kind == steps.EVIDENCE_GIT_UNREADABLE


# --- the note is a phrase of the table, true for the tier that has no checkout (KR-15) -----------


def test_the_first_check_and_a_line_that_did_not_move_name_the_bodies() -> None:
    """The two phrases the item writes verbatim: the short call has no checkout, so the sentence that
    tells it what it HAS is what keeps it answering instead of escalating."""
    assert steps.evidence_note(steps.EVIDENCE_FIRST_CHECK) == (
        "This is the first check of the entry against the code: there is no earlier verdict to diff "
        "from, by design. The symbol bodies printed with the task are the code as it is now — judge "
        "the entry against them; a reviewer with a checkout may also read the files."
    )
    assert steps.evidence_note(steps.EVIDENCE_NO_LINE_CHANGE) == (
        "git shows no textual change to the files of these symbols between the two commits. The "
        "bodies printed with the task are the code as it is now; what the graph saw moving is not in "
        "this diff — judge from the bodies."
    )


def test_every_reason_speaks_to_the_tier_that_has_no_checkout() -> None:
    """Read off the table, not a list: a new reason whose phrase sends the reviewer to a checkout
    fails here without anyone remembering to extend the test."""
    for kind in steps.EVIDENCE_KINDS:
        note = steps.evidence_note(kind, "the reason git gave")
        if kind == steps.EVIDENCE_SHOWN:
            assert note == ""
            continue
        assert "bodies printed with the task" in note.lower(), f"{kind} does not name what the reviewer has"
        assert not re.search(r"read\b[^.;]*\bat this checkout", note), f"{kind} sends the reviewer to a checkout"


def test_no_note_in_either_module_makes_the_checkout_the_only_way_out() -> None:
    """The words that told tier 1 to escalate are gone from the code, not only from the table."""
    for module in (steps, flow):
        source_file = inspect.getsourcefile(module)
        assert source_file, f"{module.__name__} has no source file"
        source = Path(source_file).read_text()
        for gone in (
            "read the changed symbols at this checkout",
            "read them at this checkout",
            "read those files at this checkout",
            "read the code it speaks of at this checkout",
        ):
            assert gone not in source, f"{module.__name__} still sends the reviewer to a checkout"
