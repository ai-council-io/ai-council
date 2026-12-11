"""Heads of merge requests from forks whose target keeps no ref for them — fetched from the fork.

Bitbucket keeps no documented ref for a pull request's head in the repository it targets
(ADR-213): Cloud has none at all, and Data Center's ``refs/pull-requests/<n>/from`` is documented
as an internal detail. So the merge-request mirror fetches such a head from the FORK, by its
source branch there, onto the same ``refs/council/merge-requests/<line>`` every other forge's head
lands on — and only from a fork on the repository's own host: the credential is the repository's,
and sent anywhere else it would be handed to whoever answers there.

Each test runs against a real git: a ``file://`` target and ``file://`` forks cloned from it. The
only thing replaced is the allowance reading, so a pass can be stopped between fetches.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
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


class _Fork:
    """A fork of the target: a bare copy of it, and a working copy that pushes branches into it."""

    def __init__(self, root: Path, target: _Upstream, name: str) -> None:
        self.bare = root / f"{name}.git"
        self.work = root / f"{name}-work"
        _git(root, "clone", "-q", "--bare", str(target.bare), str(self.bare))
        _git(root, "clone", "-q", str(self.bare), str(self.work))

    @property
    def url(self) -> str:
        return f"file://{self.bare.resolve()}"

    def push(self, branch: str, message: str) -> str:
        """A commit on ``branch`` of the FORK only — the target never sees it."""
        _git(self.work, "checkout", "-q", "-B", branch, "origin/main")
        (self.work / f"{branch.replace('/', '_')}.txt").write_text(message + "\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", message)
        _git(self.work, "push", "-q", "-f", "origin", f"{branch}:refs/heads/{branch}")
        return _git(self.work, "rev-parse", "HEAD")


def _head(number: int, sha: str, *, branch: str, url: str) -> MergeRequestHead:
    return MergeRequestHead(
        line=f"pull-requests/{number}", number=number, head_ref="", head_sha=sha,
        target_branch="main", source_repository=f"someone/fork-{number}",
        source_branch=branch, source_clone_url=url,
    )


def _lines(repo: Path) -> dict[str, str]:
    out = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/council/")
    return {
        ref.removeprefix("refs/council/merge-requests/"): sha
        for ref, sha in (row.split(" ") for row in out.splitlines() if row)
    }


def _holds(repo: Path, sha: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
        capture_output=True, check=False, env={**os.environ, **_HERMETIC_GIT_ENV},
    ).returncode == 0


async def _mirror(repo: Path, heads: list[MergeRequestHead]) -> mod.MergeRequestMirrorOutcome:
    return await populate_merge_request_heads(
        repo, heads, complete=True, git_username="", git_token="",
    )


def _counting_fetches(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every fetch argv the mirror runs, recorded and then run for real."""
    fetches: list[list[str]] = []
    run = mod._run_subprocess

    async def _counting(args: list[str], **kw: object) -> tuple[int, str]:
        if "fetch" in args:
            fetches.append(list(args))
        return await run(args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(mod, "_run_subprocess", _counting)
    return fetches


@pytest.mark.asyncio
class TestAForkHeadLandsOnItsLine:
    async def test_the_head_is_fetched_from_the_fork_the_target_never_held(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        fork = _Fork(tmp_path, upstream, "alice")
        sha = fork.push("feature", "fork work")
        assert not _holds(upstream.bare, sha), "control: the target must not hold the fork's head"

        outcome = await _mirror(clone, [_head(7, sha, branch="feature", url=fork.url)])

        assert _lines(clone) == {"pull-requests/7": sha}
        assert (outcome.fetched, outcome.unserved, outcome.foreign, outcome.failures) == (1, 0, 0, [])

    async def test_each_fork_is_asked_once_for_all_of_its_heads(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        alice, bob = _Fork(tmp_path, upstream, "alice"), _Fork(tmp_path, upstream, "bob")
        heads = [
            _head(9, alice.push("one", "a1"), branch="one", url=alice.url),
            _head(8, bob.push("two", "b2"), branch="two", url=bob.url),
            _head(7, alice.push("three", "a3"), branch="three", url=alice.url),
        ]
        fetches = _counting_fetches(monkeypatch)

        outcome = await _mirror(clone, heads)

        assert set(_lines(clone)) == {"pull-requests/9", "pull-requests/8", "pull-requests/7"}
        assert outcome.fetched == 3
        asked = sorted(next(arg for arg in argv if arg.startswith("file://")) for argv in fetches)
        assert asked == sorted([alice.url, bob.url])

    async def test_a_fork_head_the_clone_holds_is_pointed_at_not_fetched(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A ``--depth=1`` fetch of a commit the clone has would cut every branch through it."""
        fork = _Fork(tmp_path, upstream, "alice")
        tip = _git(clone, "rev-parse", "origin/main")
        fetches = _counting_fetches(monkeypatch)

        outcome = await _mirror(clone, [_head(7, tip, branch="main", url=fork.url)])

        assert _lines(clone) == {"pull-requests/7": tip}
        assert (outcome.pointed, outcome.fetched, fetches) == (1, 0, [])


@pytest.mark.asyncio
class TestTheCredentialStaysOnTheRepositorysHost:
    async def test_a_fork_on_another_host_is_never_asked(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        elsewhere = "https://elsewhere.example.test/alice/widgets.git"
        fetches = _counting_fetches(monkeypatch)

        outcome = await _mirror(clone, [_head(7, "c" * 40, branch="feature", url=elsewhere)])

        assert not any(elsewhere in argv for argv in fetches)
        assert _lines(clone) == {}
        assert (outcome.foreign, outcome.fetched, outcome.failures) == (1, 0, [])
        assert "another host" in outcome.summary()
        state, _ = read_merge_request_state(clone)
        assert state is not None
        assert state.absent == ("pull-requests/7",), "listed and not in the clone: still open"


@pytest.mark.asyncio
class TestAForkThatServesNothingStopsNoOther:
    async def test_a_branch_gone_since_the_listing_costs_only_its_own_head(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        fork = _Fork(tmp_path, upstream, "alice")
        kept = fork.push("kept", "kept work")
        gone = fork.push("gone", "gone work")
        _git(fork.bare, "update-ref", "-d", "refs/heads/gone")

        outcome = await _mirror(clone, [
            _head(8, gone, branch="gone", url=fork.url), _head(7, kept, branch="kept", url=fork.url),
        ])

        assert _lines(clone) == {"pull-requests/7": kept}
        assert (outcome.fetched, outcome.unserved, outcome.failures) == (1, 1, [])

    async def test_a_fork_that_is_gone_does_not_fail_the_pass_or_stop_the_next_fork(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """A fork deleted, or private to this connection, refuses every time: that is the forge
        not serving its heads, not a failure the next pass could repair."""
        live = _Fork(tmp_path, upstream, "bob")
        sha = live.push("feature", "bob's work")
        gone_url = f"file://{(tmp_path / 'no-such-fork.git').resolve()}"

        outcome = await _mirror(clone, [
            _head(8, "d" * 40, branch="feature", url=gone_url),
            _head(7, sha, branch="feature", url=live.url),
        ])

        assert _lines(clone) == {"pull-requests/7": sha}
        assert (outcome.fetched, outcome.unserved, outcome.failures) == (1, 1, [])
        assert outcome.behind_because == ""


@pytest.mark.asyncio
class TestAHeadIsRefusedRatherThanRepaired:
    @pytest.mark.parametrize(
        "branch",
        ["feature:refs/heads/main", "-feature", "a..b", "a b", "a\nb", "", "x.lock", "a@{1}"],
    )
    async def test_a_source_branch_that_would_be_more_than_a_branch_name_is_refused(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
        monkeypatch: pytest.MonkeyPatch, branch: str,
    ) -> None:
        """The branch becomes half of a refspec on git's command line: a name of the sender's
        choosing must not become a refspec, or an option, of the sender's choosing."""
        fork = _Fork(tmp_path, upstream, "alice")
        fetches = _counting_fetches(monkeypatch)

        outcome = await _mirror(clone, [_head(7, "c" * 40, branch=branch, url=fork.url)])

        assert (outcome.listed, fetches, _lines(clone)) == (0, [], {})

    async def test_a_head_with_neither_a_head_ref_nor_a_fork_is_refused(
        self, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        outcome = await _mirror(clone, [_head(7, "c" * 40, branch="feature", url="")])

        assert outcome.listed == 0


@pytest.mark.asyncio
class TestTheRecordSaysWhereEachHeadCameFrom:
    async def test_the_record_keeps_the_fork_a_line_s_head_is_fetched_from(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """The review clone reads it to fetch the same head — and its history — from the fork."""
        fork = _Fork(tmp_path, upstream, "alice")
        sha = fork.push("feature", "fork work")

        await _mirror(clone, [_head(7, sha, branch="feature", url=fork.url)])

        state, why = read_merge_request_state(clone)
        assert state is not None, why
        assert state.lines["pull-requests/7"].source_clone_url == fork.url
        raw = json.loads((clone / ".git" / MERGE_REQUEST_STATE_FILE).read_text())
        assert raw["lines"]["pull-requests/7"]["source_clone_url"] == fork.url


@pytest.mark.asyncio
class TestTenTimesTheMostOpenMergeRequestsMeasured:
    """``OPEN_MERGE_REQUESTS`` × ``HEADROOM`` heads, every one from a fork of its own.

    What grows: one fetch per fork, because a fork's heads can only be named in that fork — the
    worst case is a fork per pull request (keycloak 2026-09-28: 98 of 100 from forks). A pass
    holds by construction: it never starts a fetch it has no allowance for, a fetch names at most
    one batch, what landed stays, and the next pass takes up exactly what is left.
    """

    async def test_a_pass_stops_between_forks_and_the_next_takes_up_what_is_left(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        count = OPEN_MERGE_REQUESTS * HEADROOM
        heads = _heads_each_from_its_own_fork(tmp_path, upstream, count)
        fetches = _counting_fetches(monkeypatch)
        per_pass = 12

        def _allowance_for(batches: int) -> None:
            readings = iter([600.0] * batches)
            monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))

        _allowance_for(per_pass)
        first = await _mirror(clone, heads)
        landed_first = set(_lines(clone))
        _allowance_for(per_pass)
        second = await _mirror(clone, heads)

        assert (first.fetched, first.deferred, first.failures) == (per_pass, count - per_pass, []), first.summary()
        assert landed_first == {head.line for head in heads[:per_pass]}, "the freshest first"
        assert (second.fetched, second.deferred) == (per_pass, count - 2 * per_pass)
        assert len(_lines(clone)) == 2 * per_pass
        assert len(fetches) == 2 * per_pass
        assert max(sum(1 for arg in argv if arg.startswith("+refs/heads/")) for argv in fetches) == 1


def _heads_each_from_its_own_fork(root: Path, target: _Upstream, count: int) -> list[MergeRequestHead]:
    """*count* heads, each a branch of a fork reached by a URL of its own.

    One bare fork written in one ``git fast-import``, and *count* symbolic links to it: git
    treats each link as a repository of its own, and five thousand clones would make the fixture,
    not the mirror, the thing this test measures.
    """
    fork = root / "fork.git"
    _git(root, "clone", "-q", "--bare", str(target.bare), str(fork))
    base = _git(fork, "rev-parse", "refs/heads/main")
    stream = bytearray()
    for number in range(1, count + 1):
        body, message = f"fork {number}\n".encode(), f"pull request {number}\n".encode()
        stream += (
            f"commit refs/heads/pr-{number}\nmark :{number}\n"
            f"committer t <t@t> {1_700_000_000 + number} +0000\ndata {len(message)}\n"
        ).encode() + message + (
            f"from {base}\nM 644 inline pr-{number}.txt\ndata {len(body)}\n"
        ).encode() + body + b"\n"
    subprocess.run(
        ["git", "fast-import", "--quiet"], cwd=str(fork), input=bytes(stream),
        check=True, capture_output=True, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    links = root / "forks"
    links.mkdir()
    refs = _git(fork, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/pr-*")
    by_number = {int(name.removeprefix("pr-")): sha for name, sha in (row.split(" ") for row in refs.splitlines())}
    assert len(by_number) == count, "the fixture must hold every head it was asked for"
    heads = []
    for number in sorted(by_number, reverse=True):
        link = links / f"fork-{number}.git"
        link.symlink_to(fork)
        heads.append(_head(number, by_number[number], branch=f"pr-{number}", url=f"file://{link}"))
    return heads
