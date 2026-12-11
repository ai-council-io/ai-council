"""The measurement runs in the one container that holds git, and returns no diff.

`changed_files` has answered "which files differ, and what is each one's content"
since it was written, and until now nothing in production ever called it. This
activity is the caller: it stands in the review's own clone — the prologue put it
there — and answers the question review-service cannot ask, because review-service
has neither git nor the `/clones` volume.

**What it must NOT answer is the point of the line.** The hunks of a five-hundred
file change are about a megabyte and a half; the file list that describes them is
about thirty kilobytes. Returning the material would put the whole diff on the
return leg of the very hop it was moved off, so the tests below assert the
ABSENCE of hunk text as hard as they assert the presence of the files.

The exact payload ceiling on this stand is NOT measured; the design argues from
the ratio. The probe, if someone wants to refute it::

    docker exec ai-council-temporal-1 temporal operator cluster describe \\
      --address temporal:7233        # and dynamic config limit.blobSize.error
"""

from __future__ import annotations

import dataclasses
import inspect
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS
from ai_council_shared.staging import REVIEW_MATERIAL_AREA
from orchestrator_service.activities import review_change as module
from orchestrator_service.activities.review_change import (
    MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS,
    measure_review_change,
)

_PID = "11111111-1111-4111-8111-111111111111"
_RID = "22222222-2222-4222-8222-222222222222"


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _material(volume: Path) -> Path:
    """A real clone where the prologue would have left one."""
    repo = volume / REVIEW_MATERIAL_AREA / _PID / _RID
    repo.mkdir(parents=True)
    _run(repo, "init", "-q", ".")
    _run(repo, "config", "user.email", "t@example.com")
    _run(repo, "config", "user.name", "T")
    return repo


def _commit(repo: Path, message: str) -> str:
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "HEAD")


@pytest.mark.asyncio
class TestWhatItMeasures:
    async def test_it_names_every_file_and_the_identity_of_its_new_content(
        self, tmp_path: Path,
    ) -> None:
        """The two halves of the answer, checked against git itself.

        The sha is not a digest this codebase invents — it is git's blob, so the
        assertion is made against `git rev-parse`, which knows nothing about
        this module.
        """
        repo = _material(tmp_path)
        (repo / "kept.py").write_text("one\n")
        (repo / "gone.py").write_text("bye\n")
        base = _commit(repo, "base")
        (repo / "kept.py").write_text("two\n")
        (repo / "gone.py").unlink()
        (repo / "new.py").write_text("fresh\n")
        head = _commit(repo, "head")

        with patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change(_PID, _RID, base, head)

        assert out.reason == "", out.reason
        assert out.base_sha == base and out.head_sha == head
        by_path = {f.path: f for f in out.files}
        assert set(by_path) == {"kept.py", "gone.py", "new.py"}
        assert by_path["kept.py"].operation == "modified"
        assert by_path["new.py"].operation == "added"
        assert by_path["gone.py"].operation == "deleted"
        assert by_path["kept.py"].blob_sha == _run(repo, "rev-parse", f"{head}:kept.py")
        assert by_path["new.py"].blob_sha == _run(repo, "rev-parse", f"{head}:new.py")
        assert by_path["gone.py"].blob_sha == "", (
            "a deleted file was signed with a content identity, so every "
            "deletion in the project would reuse one stored review"
        )

    async def test_it_carries_no_hunk_of_the_change_it_measured(
        self, tmp_path: Path,
    ) -> None:
        """The whole reason this hop exists, asserted rather than intended.

        A field carrying diff text would be invisible in every other test here —
        they read the fields they expect — so this one reads the payload as data
        and looks for the file's CONTENT anywhere in it.
        """
        repo = _material(tmp_path)
        (repo / "a.py").write_text("before\n")
        base = _commit(repo, "base")
        (repo / "a.py").write_text("A_VERY_DISTINCTIVE_LINE_OF_CODE\n")
        head = _commit(repo, "head")

        with patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change(_PID, _RID, base, head)

        payload = repr(dataclasses.asdict(out))
        assert "A_VERY_DISTINCTIVE_LINE_OF_CODE" not in payload, (
            "the measurement carries the material it exists to avoid carrying; "
            "the whole diff would cross the boundary on the return leg"
        )
        assert "@@" not in payload, "a hunk header reached the measurement"
        assert [f.path for f in out.files] == ["a.py"]

    async def test_two_ends_that_differ_by_nothing_is_an_answer_not_a_failure(
        self, tmp_path: Path,
    ) -> None:
        """The control that gives the next test its meaning.

        An empty file list is a legitimate run covering zero units. Without this
        case, a version that reported every empty diff as a failure would pass
        the unreadable-range test below and nothing else would notice.
        """
        repo = _material(tmp_path)
        (repo / "a.py").write_text("one\n")
        head = _commit(repo, "only")

        with patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change(_PID, _RID, head, head)

        assert out.files == []
        assert out.reason == "", (
            "a branch that differs by nothing was reported as a failure to read"
        )

    async def test_a_range_git_cannot_read_is_not_a_clean_empty_change(
        self, tmp_path: Path,
    ) -> None:
        """The discriminating input: both answers carry an empty file list.

        A version that dropped the reason answers this identically to the case
        above — no unit reviewed, nothing to say — and the run would record a
        failed read as a clean review of an empty change.
        """
        repo = _material(tmp_path)
        (repo / "a.py").write_text("one\n")
        head = _commit(repo, "only")

        with patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change(_PID, _RID, "f" * 40, head)

        assert out.files == []
        assert out.reason, (
            "a range git refused came back indistinguishable from a branch that "
            "differs by nothing"
        )
        assert out.base_sha == "f" * 40 and out.head_sha == head, (
            "the ends a refusal is about must survive, or the reader cannot say "
            "which read failed"
        )

    async def test_a_clone_the_prologue_never_made_says_so(
        self, tmp_path: Path,
    ) -> None:
        """Nothing on disk, and the answer must still be a named refusal.

        The prologue materialises the clone before this runs, so reaching here
        with no tree means the ordering broke — which must read as a broken run,
        never as a project whose branch changed nothing.
        """
        with patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change(_PID, _RID, "a" * 40, "b" * 40)

        assert out.files == []
        assert out.reason


@pytest.mark.asyncio
class TestWhereItIsAllowedToLook:
    async def test_the_path_is_composed_inside_the_review_area(
        self, tmp_path: Path,
    ) -> None:
        """A project id is a SEGMENT here, never a directory.

        The analysis clone lives one level up on the same volume, and a review
        run may not read it: it moves under the reader, and six of the clones on
        this stand are shallow, which answers "absent" for a commit the remote
        plainly has.
        """
        repo = _material(tmp_path)
        (repo / "a.py").write_text("one\n")
        head = _commit(repo, "only")
        seen: dict[str, Path] = {}

        async def _spy(repo_dir: Path, **kwargs: object) -> object:
            seen["repo_dir"] = repo_dir
            raise AssertionError("stop before git runs")

        with patch.object(module, "changed_files", _spy), \
                patch.object(module.settings, "clones_dir", tmp_path), \
                pytest.raises(AssertionError):
            await measure_review_change(_PID, _RID, head, head)

        assert seen["repo_dir"] == tmp_path / REVIEW_MATERIAL_AREA / _PID / _RID

    async def test_a_segment_that_climbs_out_of_the_area_is_refused(
        self, tmp_path: Path,
    ) -> None:
        """Composition alone does not contain: `..` walks out of it.

        **The input has to put a REAL repository where the climb lands**, and
        the first draft did not. It climbed to a directory that does not exist,
        so the tree check refused next and the test stayed green with the
        containment deleted — measured, the mutation survived. What a climb
        actually reaches on the live volume is an analysis clone: a repository
        git will happily answer about, which moves under the reader and is
        shallow on six of the repositories on this stand.
        """
        # The area itself has to exist, or the climb passes THROUGH a missing
        # directory and the tree check refuses next — which is how the first
        # draft of this test survived the containment being deleted.
        (tmp_path / REVIEW_MATERIAL_AREA).mkdir()
        outside = tmp_path / "analysis"
        outside.mkdir()
        _run(outside, "init", "-q", ".")
        _run(outside, "config", "user.email", "t@example.com")
        _run(outside, "config", "user.name", "T")
        (outside / "a.py").write_text("one\n")
        head = _commit(outside, "only")
        called: list[Path] = []

        async def _spy(repo_dir: Path, **kwargs: object) -> object:
            called.append(repo_dir)
            raise AssertionError("git must not be asked about a refused path")

        with patch.object(module, "changed_files", _spy), \
                patch.object(module.settings, "clones_dir", tmp_path):
            out = await measure_review_change("..", "analysis", head, head)

        assert not called, (
            f"git was asked about {called} — a live analysis clone, one level "
            f"up on the same volume, reached by a `..` in a segment"
        )
        assert out.files == []
        assert REVIEW_MATERIAL_AREA in out.reason, (
            f"the refusal does not say which boundary was crossed: {out.reason}"
        )


def test_the_activity_offers_no_way_to_name_a_directory() -> None:
    """Derived from the signature, so a later parameter cannot re-open it.

    A `Path` here would let a caller hand `repo_tree(clones_dir, project_id,
    repo_name)` straight in, and the read would land in the analysis clone.
    """
    params = inspect.signature(measure_review_change).parameters
    assert len(params) >= 4, "the signature read as nearly empty"
    directories = [n for n, p in params.items() if "Path" in str(p.annotation)]
    assert not directories, f"{directories} can name a directory"


def test_the_temporal_cap_is_derived_from_the_git_bound_not_restated() -> None:
    """Identity, not arithmetic — the arithmetic form was measured decorative.

    `cap > bound` and `cap - bound == 30` both pass over two independent
    literals that happen to agree today, which is exactly the drift the rule
    exists to stop. So the assertion reads the SOURCE and requires the shared
    bound to appear in the assignment.
    """
    source = Path(module.__file__).read_text()
    assignment = next(
        line for line in source.splitlines()
        if line.startswith("MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS")
    )
    assert "GIT_TIMEOUT_SECONDS" in assignment, (
        f"the Temporal cap is a literal of its own ({assignment.strip()}); two "
        f"numbers that agree today drift on the first change to either"
    )
    assert MEASURE_REVIEW_CHANGE_START_TO_CLOSE_SECONDS > GIT_TIMEOUT_SECONDS, (
        "a Temporal cap at or below git's own bound kills the diff mid-read and "
        "reports a timeout that names Temporal rather than the repository"
    )


def test_the_budget_carries_no_grpc_suffix_it_cannot_honour() -> None:
    """`*_BUDGET_S` is a CONTRACT, not a spelling.

    `test_activity_budget_deadlines.py` derives its roster from that suffix and
    then asserts three things of every carrier: the value is above the generic
    gRPC default, a workflow spends it as `start_to_close_timeout`, and the
    activity opens a stub through `deadline_for_budget` of that same constant.
    This activity opens no stub at all — it spends its budget on git — so the
    suffix would assert two falsehoods. Precedent:
    `RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS`.
    """
    budgets = [n for n in vars(module) if n.endswith("_BUDGET_S")]
    assert not budgets, (
        f"{budgets} puts this module on the gRPC-deadline roster, and it opens "
        f"no gRPC stub for that roster to check"
    )
    assert "create_stub" not in Path(module.__file__).read_text(), (
        "the module grew a gRPC stub, so the reasoning above is stale and the "
        "budget must rejoin the roster"
    )


def test_it_is_registered_with_the_worker() -> None:
    """Wired and not registered stays green in every unit test and fails at
    runtime with 'activity not registered' — the shape that once shipped for
    the branch activities."""
    from orchestrator_service.worker import OPEN_ACTIVITIES

    # The registered OBJECT, not a name in a file: an import of the name alone
    # would pass a text check, and a stale copy of the function would not pass this.
    assert module.measure_review_change in OPEN_ACTIVITIES, (
        "measure_review_change is wired into a workflow but NOT among the worker's activities, "
        "so a caller fails with 'activity not registered' at runtime"
    )
