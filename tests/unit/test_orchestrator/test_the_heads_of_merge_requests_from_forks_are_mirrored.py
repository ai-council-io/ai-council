"""The heads of merge requests opened from forks, mirrored into the clone — against a REAL git.

A merge request from a fork has its head in ANOTHER repository, and the branch mirror only ever
fetched ``refs/heads/*`` of this one: measured 2026-09-28 on ``keycloak/keycloak``, 98 of the 100
most recently updated open pull requests could not be reviewed at all ("the graph knows no
branch"). Both forges keep every merge request's head in the TARGET repository under a ref of
their own (``refs/pull/<n>/head``, ``refs/merge-requests/<iid>/head``), and the merge-request
mirror fetches those into ``refs/council/merge-requests/<line>`` (ADR-181).

What these tests hold, each against a real ``file://`` origin:

* every listed head lands on its line, the most recently updated first, in batches whose
  progress is kept, and a head the clone already holds is POINTED at rather than fetched — a
  ``--depth=1`` fetch of a commit the clone already has marks it shallow and cuts the history of
  every branch that runs through it (measured: ``origin/main`` fell from 6 commits to 4);
* a merge request the forge no longer lists leaves the clone — unless the listing was cut at the
  cap, when "not listed" cannot be told from "beyond the cap" and nothing is removed;
* the record the sweep reads (``ai-council-merge-requests.json``) names every line's target and
  what the clone still lacks, measured from the clone after the pass.

The only thing replaced anywhere is the allowance reading, so a pass can be stopped between
batches deterministically.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import list_branches
from orchestrator_service.activities import clone_repo as mod
from orchestrator_service.activities.clone_repo import (
    MERGE_REQUEST_STATE_FILE,
    MergeRequestHead,
    populate_merge_request_heads,
    read_merge_request_state,
)

from tests.scale_profile import HEADROOM, OPEN_MERGE_REQUESTS
from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    _HERMETIC_GIT_ENV,
    _git,
    _Upstream,
    clone,  # noqa: F401 — the fixture
    upstream,  # noqa: F401 — the fixture
)


def _open_from_a_fork(forge: _Upstream, number: int, message: str, *, base: str = "main") -> str:
    """A commit that exists on the forge ONLY as merge request ``number``'s head.

    Never pushed as a branch: that is what a merge request from a fork looks like from the target
    repository — its head is reachable from ``refs/pull/<n>/head`` and from nothing else.
    """
    _git(forge.work, "checkout", "-q", "--detach", base)
    (forge.work / f"pr-{number}.txt").write_text(message + "\n")
    _git(forge.work, "add", "-A")
    _git(forge.work, "commit", "-q", "-m", message)
    sha = _git(forge.work, "rev-parse", "HEAD")
    # Forced: a fork's author rewrites the head as often as a branch's does.
    _git(forge.work, "push", "-q", "origin", f"+HEAD:refs/pull/{number}/head")
    _git(forge.work, "checkout", "-q", "main")
    return sha


def _head(number: int, sha: str, *, target: str = "main") -> MergeRequestHead:
    return MergeRequestHead(
        line=f"pull/{number}", number=number, head_ref=f"refs/pull/{number}/head",
        head_sha=sha, target_branch=target, source_repository=f"someone/fork-{number}",
    )


def _lines(repo: Path) -> dict[str, str]:
    out = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/council/")
    return {
        ref.removeprefix("refs/council/merge-requests/"): sha
        for ref, sha in (line.split(" ") for line in out.splitlines() if line)
    }


def _history_length(repo: Path, ref: str) -> int:
    return len(_git(repo, "rev-list", ref).splitlines())


async def _mirror(
    repo: Path, heads: list[MergeRequestHead], *, complete: bool = True,
) -> mod.MergeRequestMirrorOutcome:
    return await populate_merge_request_heads(
        repo, heads, complete=complete, git_username="", git_token="",
    )


@pytest.mark.asyncio
class TestEveryListedHeadLandsOnItsLine:
    async def test_the_heads_of_two_forks_are_mirrored(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        first = _open_from_a_fork(upstream, 7, "fork seven")
        second = _open_from_a_fork(upstream, 8, "fork eight")

        outcome = await _mirror(clone, [_head(8, second), _head(7, first)])

        assert _lines(clone) == {"pull/7": first, "pull/8": second}
        assert (outcome.listed, outcome.changed, outcome.fetched, outcome.deferred) == (2, 2, 2, 0)
        assert not outcome.failures

    async def test_the_sweep_reads_them_as_lines_with_their_numbers(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        sha = _open_from_a_fork(upstream, 7, "fork seven")

        await _mirror(clone, [_head(7, sha)])

        refs = {ref.name: ref for ref in (await list_branches(clone)).refs}
        assert refs["pull/7"].tip_sha == sha
        assert refs["pull/7"].merge_request == 7
        assert refs["main"].merge_request == 0

    async def test_a_listing_that_did_not_move_fetches_nothing(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 — the fixture's value
    ) -> None:
        sha = _open_from_a_fork(upstream, 7, "fork seven")
        await _mirror(clone, [_head(7, sha)])

        async def _must_not_fetch(*_a: object, **_kw: object) -> tuple[int, str]:
            raise AssertionError("an unchanged listing must not reach the forge")

        monkeypatch.setattr(mod, "_fetch_merge_request_heads", _must_not_fetch)
        outcome = await _mirror(clone, [_head(7, sha)])

        assert (outcome.changed, outcome.fetched, outcome.pointed) == (0, 0, 0)

    async def test_a_force_pushed_head_is_brought_up_to_date(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        old = _open_from_a_fork(upstream, 7, "fork seven")
        await _mirror(clone, [_head(7, old)])
        new = _open_from_a_fork(upstream, 7, "fork seven, rewritten")

        outcome = await _mirror(clone, [_head(7, new)])

        assert _lines(clone) == {"pull/7": new}
        assert outcome.fetched == 1


@pytest.mark.asyncio
class TestAHeadTheCloneHasIsNeverFetchedShallow:
    """``git fetch --depth=1`` of a commit the clone already holds cuts the history of every
    branch through it — measured on this git before the fix: ``origin/main`` 6 commits → 4."""

    async def test_a_head_already_on_a_branch_is_pointed_at_and_the_branch_keeps_its_history(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        for n in range(4):
            upstream.commit("main", f"main {n}")
        _git(clone, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        on_main = _git(clone, "rev-parse", "origin/main~2")
        _git(upstream.bare, "update-ref", "refs/pull/9/head", on_main)
        before = _history_length(clone, "origin/main")

        outcome = await _mirror(clone, [_head(9, on_main)])

        assert _lines(clone) == {"pull/9": on_main}
        assert (outcome.pointed, outcome.fetched) == (1, 0)
        assert _history_length(clone, "origin/main") == before

    async def test_the_same_head_fetched_shallow_would_have_cut_the_branch(
        self, upstream: _Upstream, clone: Path, tmp_path: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """The control: without it the test above cannot tell a guard from an input that was
        never dangerous. Run on a COPY, so the clone under test is not the one it damages."""
        for n in range(4):
            upstream.commit("main", f"main {n}")
        _git(clone, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        on_main = _git(clone, "rev-parse", "origin/main~2")
        _git(upstream.bare, "update-ref", "refs/pull/9/head", on_main)
        copy = tmp_path / "copy"
        shutil.copytree(clone, copy, symlinks=True)
        before = _history_length(copy, "origin/main")

        _git(copy, "fetch", "-q", "--depth=1", "origin", "+refs/pull/9/head:refs/council/x")

        assert _history_length(copy, "origin/main") < before

    async def test_a_new_head_fetched_shallow_leaves_every_branch_whole(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        for n in range(4):
            upstream.commit("main", f"main {n}")
        _git(clone, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        before = _history_length(clone, "origin/main")
        sha = _open_from_a_fork(upstream, 7, "fork seven", base="main~2")

        outcome = await _mirror(clone, [_head(7, sha)])

        assert outcome.fetched == 1
        assert _history_length(clone, "origin/main") == before


@pytest.mark.asyncio
class TestAClosedMergeRequestLeavesTheClone:
    async def test_a_merge_request_no_longer_listed_is_removed(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        eight = _open_from_a_fork(upstream, 8, "fork eight")
        await _mirror(clone, [_head(7, seven), _head(8, eight)])

        outcome = await _mirror(clone, [_head(8, eight)])

        assert _lines(clone) == {"pull/8": eight}
        assert outcome.pruned == 1

    async def test_a_listing_cut_at_the_cap_removes_nothing(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """Beyond the cap and closed look the same from here — so neither is acted on."""
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        eight = _open_from_a_fork(upstream, 8, "fork eight")
        await _mirror(clone, [_head(7, seven), _head(8, eight)])

        outcome = await _mirror(clone, [_head(8, eight)], complete=False)

        assert _lines(clone) == {"pull/7": seven, "pull/8": eight}
        assert (outcome.pruned, outcome.kept_unlisted) == (0, 1)

    async def test_no_open_merge_request_from_a_fork_is_a_fact(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """Unlike a forge listing no BRANCHES, an empty listing of open merge requests is an
        ordinary answer: the listing call succeeded, and there are none."""
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        await _mirror(clone, [_head(7, seven)])

        outcome = await _mirror(clone, [])

        assert _lines(clone) == {}
        assert outcome.pruned == 1


@pytest.mark.asyncio
class TestProgressIsKeptAndTheFreshestComeFirst:
    async def test_a_pass_stopped_after_one_batch_kept_the_most_recent_heads(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 — the fixture's value
    ) -> None:
        shas = {n: _open_from_a_fork(upstream, n, f"fork {n}") for n in (1, 2, 3, 4, 5)}
        # The listing order IS the order of recency (most recently updated first).
        listing = [_head(n, shas[n]) for n in (4, 2, 5, 1, 3)]
        monkeypatch.setattr(mod, "_MERGE_REQUEST_BATCH_REFS", 2)
        readings = iter([600.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))

        outcome = await _mirror(clone, listing)

        assert set(_lines(clone)) == {"pull/4", "pull/2"}
        assert (outcome.fetched, outcome.deferred) == (2, 3)
        state, why = read_merge_request_state(clone)
        assert state is not None, why
        assert set(state.absent) == {"pull/5", "pull/1", "pull/3"}

    async def test_the_next_pass_brings_in_the_rest(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 — the fixture's value
    ) -> None:
        shas = {n: _open_from_a_fork(upstream, n, f"fork {n}") for n in (1, 2, 3)}
        listing = [_head(n, shas[n]) for n in (1, 2, 3)]
        monkeypatch.setattr(mod, "_MERGE_REQUEST_BATCH_REFS", 2)
        readings = iter([600.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))
        await _mirror(clone, listing)
        monkeypatch.setattr(mod, "remaining", lambda: None)

        outcome = await _mirror(clone, listing)

        assert set(_lines(clone)) == {"pull/1", "pull/2", "pull/3"}
        assert (outcome.changed, outcome.fetched, outcome.deferred) == (1, 1, 0)

    async def test_a_head_the_forge_no_longer_serves_does_not_sink_its_batch(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """GitLab removes the head refs of closed merge requests; one closed between the listing
        and the fetch makes git refuse the WHOLE fetch unless it is dropped from the batch."""
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        eight = _open_from_a_fork(upstream, 8, "fork eight")
        _git(upstream.bare, "update-ref", "-d", "refs/pull/8/head")

        outcome = await _mirror(clone, [_head(7, seven), _head(8, eight)])

        assert _lines(clone) == {"pull/7": seven}
        assert outcome.fetched == 1
        assert not outcome.failures
        state, _ = read_merge_request_state(clone)
        assert state is not None
        assert state.absent == ("pull/8",)


@pytest.mark.asyncio
class TestTheRecordTheSweepReads:
    async def test_a_clone_no_merge_request_pass_has_listed_has_no_record_and_says_why(
        self, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        state, why = read_merge_request_state(clone)

        assert state is None
        assert "merge request" in why

    async def test_every_line_is_recorded_with_its_target_and_number(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        upstream.commit("release/26", "a release line")
        seven = _open_from_a_fork(upstream, 7, "fork seven")

        await _mirror(clone, [_head(7, seven, target="release/26")])

        state, why = read_merge_request_state(clone)
        assert state is not None, why
        line = state.lines["pull/7"]
        assert (line.number, line.target_branch, line.source_repository) == (
            7, "release/26", "someone/fork-7",
        )
        assert state.absent == ()
        assert state.complete

    async def test_a_line_kept_past_the_cap_keeps_what_the_last_record_knew_of_it(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        eight = _open_from_a_fork(upstream, 8, "fork eight")
        await _mirror(clone, [_head(7, seven, target="release/26"), _head(8, eight)])

        await _mirror(clone, [_head(8, eight)], complete=False)

        state, _ = read_merge_request_state(clone)
        assert state is not None
        assert state.lines["pull/7"].target_branch == "release/26"
        assert not state.complete

    async def test_a_malformed_record_is_no_record(
        self, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        (clone / ".git" / MERGE_REQUEST_STATE_FILE).write_text("{not json", encoding="utf-8")

        state, why = read_merge_request_state(clone)

        assert state is None
        assert "malformed" in why

    async def test_the_record_is_written_whole_or_not_at_all(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        seven = _open_from_a_fork(upstream, 7, "fork seven")

        await _mirror(clone, [_head(7, seven)])

        raw = json.loads((clone / ".git" / MERGE_REQUEST_STATE_FILE).read_text(encoding="utf-8"))
        assert set(raw) == {"listed_at", "complete", "lines", "absent"}
        assert not list((clone / ".git").glob(f"{MERGE_REQUEST_STATE_FILE}.tmp"))


@pytest.mark.asyncio
class TestTheMirrorNeverBlocks:
    async def test_an_unreachable_forge_is_reported_and_changes_nothing(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        _git(clone, "remote", "set-url", "origin", "file:///nonexistent/forge.git")

        outcome = await _mirror(clone, [_head(7, seven)])

        assert _lines(clone) == {}
        assert outcome.failures
        assert outcome.behind_because == mod.MIRROR_GIT_FAILED
        assert outcome.deferred == 1

    async def test_a_head_git_cannot_name_is_not_fetched(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """A head ref that is not a merge-request ref would put an arbitrary refspec on the
        command line — refused before git runs."""
        seven = _open_from_a_fork(upstream, 7, "fork seven")
        forged = MergeRequestHead(
            line="pull/7", number=7, head_ref="refs/heads/main", head_sha=seven,
            target_branch="main",
        )

        outcome = await _mirror(clone, [forged])

        assert _lines(clone) == {}
        assert outcome.listed == 0


@pytest.mark.asyncio
class TestTenTimesTheMostOpenMergeRequestsMeasured:
    """``OPEN_MERGE_REQUESTS`` × ``HEADROOM``: 5 120 heads of forks on one forge, all new.

    What grows: the heads listed per pass, one per open merge request (keycloak: 512). The pass
    holds by construction — no fetch names more than a batch of heads, so a fetch stopped by the
    allowance loses one batch and never the pass — and this is where that is measured.
    """

    async def test_every_head_arrives_and_no_fetch_names_more_than_a_batch(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 — the fixture's value
    ) -> None:
        count = OPEN_MERGE_REQUESTS * HEADROOM
        heads = _fork_heads_by_fast_import(upstream, count)
        fetches: list[int] = []
        run = mod._run_subprocess

        async def _counting(args: list[str], **kw: object) -> tuple[int, str]:
            if "fetch" in args:
                fetches.append(sum(1 for arg in args if arg.startswith("+refs/pull/")))
            return await run(args, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(mod, "_run_subprocess", _counting)

        outcome = await _mirror(clone, heads)

        assert len(_lines(clone)) == count
        assert (outcome.fetched, outcome.deferred, outcome.failures) == (count, 0, [])
        assert max(fetches) <= mod._MERGE_REQUEST_BATCH_REFS, (
            f"one fetch named {max(fetches)} heads — a fetch is indivisible, so a pass stopped "
            f"inside it keeps none of them"
        )
        assert len(fetches) == -(-count // mod._MERGE_REQUEST_BATCH_REFS)


def _fork_heads_by_fast_import(forge: _Upstream, count: int) -> list[MergeRequestHead]:
    """*count* merge-request heads, each its own commit on ``main``, written in one git process.

    ``git fast-import`` rather than a commit per head: five thousand ``git commit`` processes
    would make the fixture, not the mirror, the thing this test measures.
    """
    base = _git(forge.bare, "rev-parse", "refs/heads/main")
    stream = bytearray()
    for number in range(1, count + 1):
        body = f"fork {number}\n".encode()
        message = f"pull request {number}\n".encode()
        stream += (
            f"commit refs/pull/{number}/head\n"
            f"mark :{number}\n"
            f"committer t <t@t> {1_700_000_000 + number} +0000\n"
            f"data {len(message)}\n"
        ).encode() + message + (
            f"from {base}\n"
            f"M 644 inline pr-{number}.txt\n"
            f"data {len(body)}\n"
        ).encode() + body + b"\n"
    subprocess.run(
        ["git", "fast-import", "--quiet"], cwd=str(forge.bare), input=bytes(stream),
        check=True, capture_output=True, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    refs = _git(forge.bare, "for-each-ref", "--format=%(refname) %(objectname)", "refs/pull/")
    by_number = {
        int(ref.split("/")[2]): sha for ref, sha in (row.split(" ") for row in refs.splitlines())
    }
    # Most recently updated first, as the forge lists them.
    return [_head(number, by_number[number]) for number in sorted(by_number, reverse=True)]


def test_the_hermetic_environment_is_the_branch_mirrors() -> None:
    """One environment for both mirrors' tests: a user gitconfig with an ``insteadOf`` would
    otherwise re-route these fetches and make them pass or fail for a reason of its own."""
    assert _HERMETIC_GIT_ENV["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert os.environ.get("GIT_DIR") is None
    assert subprocess.run(["git", "--version"], capture_output=True, check=False).returncode == 0
