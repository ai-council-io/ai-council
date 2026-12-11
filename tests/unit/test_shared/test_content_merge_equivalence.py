"""``content_merged_into`` must answer exactly what ``git cherry`` answers.

The pass exists to catch a squash or rebase merge done by hand, with no merge
request: new commits, so reachability sees nothing, and only patch-id comparison
finds the work. It is also the slowest thing in the branch sweep.

**Where the cost really was (ADR-167, measured on production 2026-09-25).** Not in
the target side, as the first optimisation assumed, but in the CANDIDATES' own
commits: branches share long stretches of history the default branch does not
have, and every candidate re-diffed all of it. ``big-crm`` holds 2 982
distinct commits outside ``acme-develop``, and the candidates' own ranges summed
to 240 566 — the same diffs about eighty times over. ``huge-crm``: 4 754 distinct
against ~2.28 million. One target's check ran past the sweep's ten-minute
heartbeat window on every pass, and Temporal killed it.

So a patch-id is computed once per COMMIT and remembered (:class:`PatchIds`), and
each candidate is asked about with one ``rev-list --left-right`` — exactly the
two sets ``git cherry`` compares, the candidate's own commits and the target's
commits the candidate lacks. That is a change of internals, not of meaning, and
this file is what holds it to that: every verdict here is compared with ``git
cherry`` run directly, on repositories built to contain the shapes that separate
a correct comparison from a plausible one.

**The shape that separated the old index from a naive one** is
``revert_reapply``: ``git cherry`` looks for an equivalent only among commits the
target has AND the branch lacks. The exact symmetric difference cannot widen that
set by construction; the shape stays pinned so that no later speed-up can.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from ai_council_shared.git_branches.content_merges import PatchIds, _diff_patch_ids, content_merged_into
from ai_council_shared.git_branches.refs import BranchRef
from ai_council_shared.git_branches.runner import spawn_git

from tests.git_branches_modules import patch_everywhere

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    ).stdout.strip()


def _write(repo: Path, name: str, body: str) -> None:
    (repo / name).write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"{name}={body}")


def _sha(repo: Path, rev: str) -> str:
    return _git(repo, "rev-parse", rev)


# --------------------------------------------------------------------------
# The reference. This is what the product used to do inline, kept here so the
# equivalence is asserted against git itself rather than against a fixture that
# would have to be re-recorded whenever git changes.
# --------------------------------------------------------------------------
def _cherry_says_merged(repo: Path, target: str, candidate: str) -> bool:
    """``git cherry``'s verdict, in the exact form the pass used to read it."""
    out = _git(repo, "cherry", target, candidate)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("-") for ln in lines)


# --------------------------------------------------------------------------
# Repositories. Each builds ``main`` plus branches, and returns the names that
# SHOULD be reported as content-merged into main.
# --------------------------------------------------------------------------
def _base(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, "f.txt", "1")


def _squash_one(repo: Path) -> set[str]:
    """The ordinary shape of an agent's task branch: one commit, squashed in."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "sq")
    _write(repo, "g.txt", "hello")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", "sq")
    _git(repo, "commit", "-qm", "squashed sq")
    return {"sq"}


def _squash_many(repo: Path) -> set[str]:
    """Several commits collapsed into one: the combined patch has a different
    patch-id from every original, so this is NOT detectable and must not be
    claimed. Documented in ``content_merged_into`` as a deliberate gap."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "sqn")
    _write(repo, "a.txt", "a")
    _write(repo, "b.txt", "b")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", "sqn")
    _git(repo, "commit", "-qm", "squashed sqn")
    return set()


def _rebased(repo: Path) -> set[str]:
    """A rebase that applied cleanly: new commits, identical patches."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "rb")
    _write(repo, "r1.txt", "1")
    _write(repo, "r2.txt", "2")
    _git(repo, "checkout", "-q", "main")
    _write(repo, "unrelated.txt", "x")
    _git(repo, "cherry-pick", _sha(repo, "rb~1"), _sha(repo, "rb"))
    return {"rb"}


def _partially_picked(repo: Path) -> set[str]:
    """Only one of two commits taken: the branch is not merged, and saying it
    is would hide the commit that never landed."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "cp")
    _write(repo, "p1.txt", "1")
    _write(repo, "p2.txt", "2")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "cherry-pick", _sha(repo, "cp~1"))
    return set()


def _plain_merge(repo: Path) -> set[str]:
    """A real merge. The commits ARE ancestors, so this pass reports nothing —
    plain reachability already carries it, and reporting here would double."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "pm")
    _write(repo, "m.txt", "m")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge pm", "pm")
    return set()


def _revert_reapply(repo: Path) -> set[str]:
    """THE case that separates a correct index from a naive one.

    ``main`` changes ``f`` from 1 to 2 and back to 1. The branch then changes it
    from 1 to 2 again — a patch identical to a commit that is already in the
    branch's OWN history, and that ``main`` has not moved past.

    ``git cherry`` looks for equivalents only among commits ``main`` has and the
    branch lacks; there are none, so the branch is NOT merged. An index built
    from everything reachable from ``main`` contains the old commit and would
    match it, inventing a merge.
    """
    _base(repo)
    _write(repo, "f.txt", "2")
    _write(repo, "f.txt", "1")
    _git(repo, "checkout", "-q", "-b", "rr")
    _write(repo, "f.txt", "2")
    return set()


def _same_tip(repo: Path) -> set[str]:
    """Nothing of its own to account for: not a content merge, just the same
    commit. An empty ``git cherry`` answer must never read as 'merged'."""
    _base(repo)
    _git(repo, "branch", "twin")
    return set()


def _behind(repo: Path) -> set[str]:
    """A branch main has moved past. Also an empty answer."""
    _base(repo)
    _git(repo, "branch", "old")
    _write(repo, "later.txt", "later")
    return set()


def _with_merge_commit(repo: Path) -> set[str]:
    """The branch's own history contains a merge. ``git cherry`` ignores merge
    commits — patch-ids are undefined for them — and so must the index.

    ``main`` is moved BEFORE the picks on purpose. Author and committer dates
    are pinned for reproducibility, so a cherry-pick onto the very commit the
    branch was cut from rebuilds an identical commit OBJECT: same tree, same
    parent, same metadata, therefore the same SHA. The branch then becomes a
    plain ancestor and this pass is not the one that reports it. Moving main
    first is what makes the picks genuinely new commits, which is the situation
    the pass exists for.
    """
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "side")
    _write(repo, "s.txt", "s")
    _git(repo, "checkout", "-q", "-b", "wm", "main")
    _write(repo, "w.txt", "w")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    _git(repo, "checkout", "-q", "main")
    _write(repo, "moved.txt", "moved")
    # main takes both real patches, leaving only the merge commit unaccounted.
    _git(repo, "cherry-pick", _sha(repo, "side"))
    _git(repo, "cherry-pick", _sha(repo, "wm^1"))
    return {"side", "wm"}


def _empty_branch(repo: Path) -> set[str]:
    """A branch created and never committed to, off a branch that then moved."""
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "fresh")
    _git(repo, "checkout", "-q", "main")
    _write(repo, "after.txt", "after")
    return set()


def _renamed(repo: Path) -> set[str]:
    """A branch that renames a file and edits it, taken into main afterwards.

    Rename detection is a similarity heuristic that rewrites the diff, and it
    verifiably changes the patch-id — the same commit hashes differently with
    and without it. It does NOT change the verdict here, because both sides are
    computed with the same options; this shape is covered because renames are
    ordinary in real branches and a diff option that alters the hash deserves a
    case that exercises it, not because it discriminates between settings.
    """
    _base(repo)
    _write(repo, "old.txt", "\n".join(f"line {i}" for i in range(12)))
    _git(repo, "checkout", "-q", "-b", "rn")
    _git(repo, "mv", "old.txt", "new.txt")
    (repo / "new.txt").write_text("\n".join(f"line {i}" for i in range(13)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "rename and edit")
    _git(repo, "checkout", "-q", "main")
    _write(repo, "moved.txt", "moved")
    _git(repo, "cherry-pick", _sha(repo, "rn"))
    return {"rn"}


SHAPES: dict[str, Callable[[Path], set[str]]] = {
    "renamed": _renamed,
    "squash_one": _squash_one,
    "squash_many": _squash_many,
    "rebased": _rebased,
    "partially_picked": _partially_picked,
    "plain_merge": _plain_merge,
    "revert_reapply": _revert_reapply,
    "same_tip": _same_tip,
    "behind": _behind,
    "with_merge_commit": _with_merge_commit,
    "empty_branch": _empty_branch,
}


def _refs(repo: Path) -> list[BranchRef]:
    out = _git(repo, "for-each-ref", "--format=%(refname:short)\t%(objectname)",
               "refs/heads")
    rows: list[BranchRef] = []
    for line in out.splitlines():
        name, _, sha = line.partition("\t")
        if name and sha:
            rows.append(BranchRef(name=name, tip_sha=sha))
    return rows


def _shallow_clone(source: Path, dest: Path, depth: int) -> None:
    """A clone that truncates history, the shape production's large mirrors have."""
    subprocess.run(  # noqa: S603
        ["git", "clone", "-q", "--no-local", f"--depth={depth}", "--no-single-branch",  # noqa: S607
         f"file://{source}", str(dest)],
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    )
    for ref in _git(dest, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin").split():
        name = ref.removeprefix("origin/")
        if name not in ("HEAD", "origin") and name != _git(dest, "branch", "--show-current"):
            _git(dest, "branch", "-q", name, ref)


class _DiffSpy:
    """Counts the commits each patch-id pipeline was asked to diff.

    Wraps the ONE function that turns commits into patch-ids, so what it records is what git
    was made to do — not what the caller believed it asked for.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fail_on: str = "") -> None:
        self.asked: list[str] = []
        self._real = _diff_patch_ids  # noqa: SLF001
        self._fail_on = fail_on
        patch_everywhere(monkeypatch, "_diff_patch_ids", self)

    async def __call__(self, repo_dir: Path, commits: Sequence[str]) -> dict[str, str] | None:
        self.asked.extend(commits)
        if self._fail_on and self._fail_on in commits:
            return None
        return await self._real(repo_dir, commits)


def _shared_line(repo: Path, *, branches: int, shared: int = 5) -> None:
    """``main`` plus a long line main never took, and ``branches`` branches cut from its tip.

    Every branch's own range therefore holds the ``shared`` commits of that line: the shape that
    made the old pass re-diff one history once per candidate.
    """
    _base(repo)
    _git(repo, "checkout", "-q", "-b", "line")
    for i in range(shared):
        _write(repo, f"line{i}.txt", str(i))
    for b in range(branches):
        _git(repo, "checkout", "-q", "-b", f"b{b}", "line")
        _write(repo, f"b{b}.txt", str(b))
    _git(repo, "checkout", "-q", "main")
    _write(repo, "moved.txt", "moved")


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
class TestItMatchesGitCherry:
    async def test_the_verdict_is_what_git_cherry_says(
        self, shape: str, tmp_path: Path,
    ) -> None:
        """The differential. Whatever the implementation does inside, the answer
        must be the one git gives for the same pair."""
        repo = tmp_path / shape
        SHAPES[shape](repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        candidates = [r for r in refs if r.name != "main"]

        answer = await content_merged_into(repo, target=target, candidates=candidates)

        reference = {
            c.name for c in candidates
            if _cherry_says_merged(repo, target.tip_sha, c.tip_sha)
        }
        assert set(answer.merged) == reference
        assert answer.unchecked == [], "every candidate here is decidable"

    async def test_the_verdict_is_the_intended_one(
        self, shape: str, tmp_path: Path,
    ) -> None:
        """Agreement with git is not enough on its own — it would also hold if
        both were wrong about what this pass is FOR. Each shape states the
        answer it must produce."""
        repo = tmp_path / shape
        expected = SHAPES[shape](repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")

        answer = await content_merged_into(
            repo, target=target, candidates=[r for r in refs if r.name != "main"],
        )

        assert set(answer.merged) == expected

    async def test_a_shallow_clone_answers_what_git_cherry_answers_there(
        self, shape: str, tmp_path: Path,
    ) -> None:
        """Production's large mirrors are shallow. A commit on the clone's boundary is diffed
        against nothing — git treats it as a root — and the verdict has to be the one git gives
        on the SAME truncated history."""
        source = tmp_path / f"{shape}-source"
        SHAPES[shape](source)
        repo = tmp_path / f"{shape}-shallow"
        _shallow_clone(source, repo, depth=2)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        candidates = [r for r in refs if r.name != "main"]

        answer = await content_merged_into(repo, target=target, candidates=candidates)

        reference = {
            c.name for c in candidates
            if _cherry_says_merged(repo, target.tip_sha, c.tip_sha)
        }
        assert set(answer.merged) == reference


@pytest.mark.asyncio
class TestTheTargetSideIsNotWidened:
    async def test_a_reapplied_own_commit_is_not_a_merge(
        self, tmp_path: Path,
    ) -> None:
        """Stated on its own, because it is the one failure a faster
        implementation is most likely to introduce and the one that does real
        damage — a branch wrongly marked merged publishes its knowledge to every
        reader of the default branch."""
        repo = tmp_path / "rr"
        _revert_reapply(repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        branch = next(r for r in refs if r.name == "rr")

        # The patch IS present in the repository — reachable from both.
        assert _git(repo, "log", "--format=%s", "main") != ""
        answer = await content_merged_into(repo, target=target, candidates=[branch])
        assert answer.merged == []
        assert answer.unchecked == []


@pytest.mark.asyncio
class TestDegenerateInputs:
    async def test_no_candidates_asks_git_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "empty"
        _base(repo)
        target = _refs(repo)[0]
        spawned: list[tuple[str, ...]] = []
        real_spawn = spawn_git

        async def _counting(*args: str, **kwargs: object) -> object:
            spawned.append(args)
            return await real_spawn(*args, **kwargs)  # type: ignore[arg-type]

        patch_everywhere(monkeypatch, "spawn_git", _counting)

        answer = await content_merged_into(repo, target=target, candidates=[])

        assert (answer.merged, answer.unchecked) == ([], [])
        assert spawned == []

    async def test_a_candidate_without_a_tip_is_skipped(
        self, tmp_path: Path,
    ) -> None:
        """``list_branches`` can yield a ref whose object failed to resolve in a
        shallow clone; it must not be reported and must not raise."""
        repo = tmp_path / "notip"
        _squash_one(repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")

        answer = await content_merged_into(
            repo, target=target, candidates=[BranchRef(name="ghost", tip_sha="")],
        )
        assert (answer.merged, answer.unchecked) == ([], [])

    async def test_the_target_itself_is_never_its_own_merge(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "self"
        _squash_one(repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")

        answer = await content_merged_into(repo, target=target, candidates=refs)
        assert "main" not in answer.merged
        assert "main" not in answer.unchecked

    async def test_a_repository_git_cannot_read_leaves_the_question_open(
        self, tmp_path: Path,
    ) -> None:
        """An unreadable clone must cost this pass, not the sweep — and it must not answer
        "not merged" either. Silence here used to read exactly like a branch with nothing to
        account for, so the caller could never tell that the question was never asked."""
        answer = await content_merged_into(
            tmp_path / "nope",
            target=BranchRef(name="main", tip_sha="dead" * 10),
            candidates=[BranchRef(name="x", tip_sha="beef" * 10)],
        )
        assert answer.merged == []
        assert answer.unchecked == ["x"]


@pytest.mark.asyncio
class TestEachCommitIsDiffedOnce:
    """The cost structure, stated as what git is made to do rather than a clock.

    Counting processes cannot express it: both the old pass and this one spawn about one per
    candidate. What differs is how often the SAME commit is diffed, so the assertion is on the
    one function that diffs commits. The wall-clock proof lives where it can be honest — the
    production measurement in this module's docstring and ADR-167.
    """

    async def test_history_shared_by_many_candidates_is_diffed_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "shared"
        _shared_line(repo, branches=6)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        spy = _DiffSpy(monkeypatch)

        answer = await content_merged_into(
            repo, target=target, candidates=[r for r in refs if r.name != "main"],
        )

        assert answer.unchecked == []
        assert len(spy.asked) > 5, "control: the shared line was diffed at all"
        repeated = sorted({sha for sha in spy.asked if spy.asked.count(sha) > 1})
        assert repeated == [], f"diffed more than once: {repeated}"

    async def test_a_memory_carried_into_the_next_call_diffs_nothing_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The next pass, and the vanished-branch rescue within the same one, ask about the
        same commits. A memory handed on must be READ, or it saves nothing."""
        repo = tmp_path / "carried"
        _shared_line(repo, branches=4)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        others = [r for r in refs if r.name != "main"]
        memory = PatchIds()
        first = await content_merged_into(repo, target=target, candidates=others, patch_ids=memory)

        spy = _DiffSpy(monkeypatch)
        second = await content_merged_into(repo, target=target, candidates=others, patch_ids=memory)

        assert second == first
        assert spy.asked == []


def _stop_after(asks: int) -> Callable[[], bool]:
    """A stop that answers no ``asks`` times, then yes for good."""
    seen = [0]

    def _should_stop() -> bool:
        seen[0] += 1
        return seen[0] > asks

    return _should_stop


@pytest.mark.asyncio
class TestItStopsInTime:
    async def test_a_stop_already_called_decides_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "late"
        _shared_line(repo, branches=3)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        others = [r for r in refs if r.name != "main"]
        spy = _DiffSpy(monkeypatch)

        answer = await content_merged_into(
            repo, target=target, candidates=others, should_stop=lambda: True,
        )

        assert answer.merged == []
        assert sorted(answer.unchecked) == sorted(r.name for r in others)
        assert spy.asked == []

    async def test_what_was_decided_before_the_stop_stays_decided(
        self, tmp_path: Path,
    ) -> None:
        """The stop ends the loop, not the answers: every candidate either has a verdict or is
        named unchecked, and none is both."""
        repo = tmp_path / "half"
        _squash_one(repo)
        for i in range(3):
            _git(repo, "branch", f"late{i}", "main~1")
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        others = [r for r in refs if r.name != "main"]

        answer = await content_merged_into(
            repo, target=target, candidates=others, should_stop=_stop_after(2),
        )

        assert answer.unchecked, "control: the stop did end the loop"
        assert set(answer.merged).isdisjoint(answer.unchecked)
        decided = {r.name for r in others} - set(answer.unchecked)
        assert decided, "control: something was decided before the stop"

    async def test_a_stop_between_chunks_diffs_no_further_chunk(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """One candidate's history can run to thousands of commits — every commit the target
        gained since the branch was cut. A stop asked only between CANDIDATES overshoots by all of
        them, which on a cold pass of a large repository is minutes past the phase's end; asked
        between chunks it overshoots by one chunk."""
        repo = tmp_path / "chunks"
        _shared_line(repo, branches=1)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        branch = next(r for r in refs if r.name != "main")
        patch_everywhere(monkeypatch, "_PATCH_ID_CHUNK", 1)
        spy = _DiffSpy(monkeypatch)
        # One no for the candidate itself, one for its first chunk, then yes.
        answer = await content_merged_into(
            repo, target=target, candidates=[branch], should_stop=_stop_after(2),
        )

        assert answer.unchecked == [branch.name], "an interrupted candidate has no verdict"
        assert answer.merged == []
        assert len(spy.asked) == 1, f"diffed after the stop: {spy.asked}"


@pytest.mark.asyncio
class TestWhatGitCouldNotAnswer:
    async def test_a_candidate_whose_commits_could_not_be_diffed_is_unchecked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Never "not merged": a candidate git could not diff has no verdict, and the sweep
        has to know that, or it records a finished pass over a question it never asked."""
        repo = tmp_path / "broken"
        _squash_one(repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        squashed = next(r for r in refs if r.name == "sq")
        _DiffSpy(monkeypatch, fail_on=squashed.tip_sha)

        answer = await content_merged_into(repo, target=target, candidates=[squashed])

        assert answer.merged == []
        assert answer.unchecked == ["sq"]

    async def test_a_failed_diff_is_not_remembered(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "retry"
        _squash_one(repo)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        squashed = next(r for r in refs if r.name == "sq")
        memory = PatchIds()
        with monkeypatch.context() as patched:
            _DiffSpy(patched, fail_on=squashed.tip_sha)
            await content_merged_into(repo, target=target, candidates=[squashed], patch_ids=memory)

        answer = await content_merged_into(repo, target=target, candidates=[squashed], patch_ids=memory)

        assert answer.merged == ["sq"], "the next ask decides what the failed one could not"


@pytest.mark.asyncio
class TestProgressIsSaid:
    async def test_every_candidate_and_every_diff_is_announced_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The sweep beats from this callback. A step with no announcement before it is
        silence Temporal counts against the heartbeat window."""
        repo = tmp_path / "said"
        _shared_line(repo, branches=4)
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        events: list[str] = []
        real = _diff_patch_ids

        async def _diff(repo_dir: Path, commits: Sequence[str]) -> dict[str, str] | None:
            events.append("diff")
            return await real(repo_dir, commits)

        patch_everywhere(monkeypatch, "_diff_patch_ids", _diff)

        await content_merged_into(
            repo, target=target, candidates=[r for r in refs if r.name != "main"],
            on_progress=lambda _what: events.append("said"),
        )

        assert "diff" in events, "control: something was diffed"
        unannounced = [
            i for i, (before, now) in enumerate(zip(["said", *events], events, strict=False))
            if now == "diff" and before != "said"
        ]
        assert unannounced == [], f"a diff with no announcement before it at {unannounced}"


@pytest.mark.asyncio
class TestTheShallowBoundaryIsNotRemembered:
    async def test_a_boundary_commit_is_diffed_but_not_kept(self, tmp_path: Path) -> None:
        """A boundary commit is diffed against nothing because its parent is not in the clone,
        so its patch-id is a property of the clone's DEPTH, not of the commit. Remembering it
        would carry a depth-dependent answer into a pass run at another depth."""
        source = tmp_path / "source"
        _shared_line(source, branches=2)
        repo = tmp_path / "shallow"
        _shallow_clone(source, repo, depth=2)
        boundary = set((repo / ".git" / "shallow").read_text().split())
        assert boundary, "control: the clone is shallow"
        refs = _refs(repo)
        target = next(r for r in refs if r.name == "main")
        memory = PatchIds()

        await content_merged_into(
            repo, target=target, candidates=[r for r in refs if r.name != "main"],
            patch_ids=memory,
        )

        assert len(memory) > 0, "control: interior commits were remembered"
        assert boundary.isdisjoint(memory.commits())
