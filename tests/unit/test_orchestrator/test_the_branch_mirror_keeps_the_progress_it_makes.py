"""The all-heads mirror, against a REAL git with a ``file://`` origin.

The mirror keeps ``refs/remotes/origin/*`` of a Council clone equal to the forge's heads: the
branch sweep reads it, and so does the read-only AI Chat. It used to be ONE fetch of
``+refs/heads/*:refs/remotes/origin/*`` — indivisible, so a fetch stopped at 99 % had brought in
nothing, and the next one started from zero.

Production, 2026-09-20: some hourly passes needed ~330 MB — one pack left behind held 9 663
commits dated 2016–2025 — and could not finish inside the activity's ten minutes. Every such pass
was cancelled mid-download and left a ``tmp_pack_*`` behind; 171 of them filled the disk. The
heavy passes were the IDLE ones: with thousands of heads, a shallow wildcard fetch re-downloads
every branch's depth window when nothing moved (``TestAnIdleForgeCostsNothing`` reproduces it and
uses it as its control). So the work of one fetch is now bounded, what a fetch brings in is kept,
and an idle pass fetches nothing.

So the mirror now asks the forge for its heads (``ls-remote``), compares them with the clone, and
fetches only what is new or moved, in batches — each batch that finishes is kept, and when the
activity's allowance runs out the rest waits for the next pass. A head gone upstream is removed
from the clone (the job ``--prune`` did, D5 of 2026-08-02) — unless the forge listed NO heads at
all, which is a failure to be told about, not an instruction to delete every branch.

Every test drives the real function against a real repository; the only thing replaced anywhere
is the allowance reading, so a pass can be stopped between batches deterministically.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from orchestrator_service.activities import clone_repo as mod
from orchestrator_service.activities.clone_repo import _clone_or_pull, populate_remote_branches

_HERMETIC_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}

PID = "22222222-2222-2222-2222-222222222222"


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


class _Upstream:
    """A bare forge repository plus a working copy that pushes into it."""

    def __init__(self, root: Path) -> None:
        self.bare = root / "forge.git"
        self.work = root / "work"
        _git(root, "init", "--bare", "--initial-branch=main", str(self.bare))
        _git(root, "init", "--initial-branch=main", str(self.work))
        _git(self.work, "remote", "add", "origin", str(self.bare))
        self.commit("main", "initial")

    @property
    def url(self) -> str:
        return f"file://{self.bare.resolve()}"

    def commit(self, branch: str, message: str, *, base: str = "main") -> str:
        """Commit on ``branch`` (created from ``base`` if new) and push it to the forge."""
        if self._has_head():
            if _git(self.work, "branch", "--list", branch):
                _git(self.work, "checkout", "-q", branch)
            else:
                _git(self.work, "checkout", "-q", "-b", branch, base)
        (self.work / f"{branch.replace('/', '_')}.txt").write_text(message + "\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", message)
        _git(self.work, "push", "-q", "origin", f"{branch}:refs/heads/{branch}")
        return _git(self.work, "rev-parse", "HEAD")

    def delete(self, branch: str) -> None:
        _git(self.bare, "update-ref", "-d", f"refs/heads/{branch}")

    def tag(self, name: str) -> None:
        _git(self.work, "tag", name)
        _git(self.work, "push", "-q", "origin", f"refs/tags/{name}")

    def heads(self) -> dict[str, str]:
        out = _git(self.bare, "for-each-ref", "--format=%(refname:strip=2) %(objectname)",
                   "refs/heads")
        return dict(line.split(" ", 1) for line in out.splitlines() if line)

    def _has_head(self) -> bool:
        return subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=str(self.work),
            capture_output=True, check=False, env={**os.environ, **_HERMETIC_GIT_ENV},
        ).returncode == 0


def _origin(repo: Path) -> dict[str, str]:
    """The clone's ``origin/*`` refs as ``{branch: sha}``, without the ``origin/HEAD`` symref."""
    out = _git(
        repo, "for-each-ref",
        "--format=%(refname:strip=3) %(objectname) %(symref)", "refs/remotes/origin",
    )
    found: dict[str, str] = {}
    for line in out.splitlines():
        name, sha, *symref = line.split(" ")
        if symref and symref[0]:
            continue
        found[name] = sha
    return found


@pytest.fixture
def upstream(tmp_path: Path) -> _Upstream:
    return _Upstream(tmp_path)


@pytest.fixture
async def clone(tmp_path: Path, upstream: _Upstream) -> Path:
    clones_dir = tmp_path / "clones"
    clones_dir.mkdir()
    result = await _clone_or_pull(
        project_id=PID, canonical_url=upstream.url, branch="main",
        clones_dir=clones_dir, depth=5, subdir="repo",
    )
    assert not result.error, result.error
    return clones_dir / PID / "repo"


async def _mirror(repo: Path, depth: int = 5) -> mod.MirrorOutcome:
    return await populate_remote_branches(repo, git_username="", git_token="", depth=depth)


@pytest.mark.asyncio
class TestTheMirrorFollowsTheForge:
    async def test_every_head_is_mirrored(self, upstream: _Upstream, clone: Path) -> None:
        for name in ("feat/a", "feat/b", "fix/c"):
            upstream.commit(name, f"work on {name}")

        outcome = await _mirror(clone)

        assert _origin(clone) == upstream.heads()
        assert outcome.changed == 3
        assert outcome.fetched == 3
        assert outcome.deferred == 0
        assert outcome.failures == []

    async def test_a_moved_head_is_brought_up_to_date(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        upstream.commit("feat/a", "one")
        await _mirror(clone)
        moved = upstream.commit("feat/a", "two")

        outcome = await _mirror(clone)

        assert _origin(clone)["feat/a"] == moved
        assert outcome.changed == 1

    async def test_an_unchanged_forge_costs_no_fetch(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        """The control for the two above: nothing new, nothing fetched."""
        upstream.commit("feat/a", "one")
        await _mirror(clone)

        outcome = await _mirror(clone)

        assert outcome.changed == 0
        assert outcome.fetched == 0
        assert outcome.listed == len(upstream.heads())

    async def test_a_head_deleted_upstream_leaves_the_clone(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        """D5 (2026-08-02): without this a deleted branch stays `active` in the graph forever
        and ADR-061 §12 — archive the knowledge of a branch abandoned without a merge — never
        fires for a forge project."""
        upstream.commit("feat/gone", "soon deleted")
        upstream.commit("feat/stays", "kept")
        await _mirror(clone)
        assert "feat/gone" in _origin(clone)

        upstream.delete("feat/gone")
        outcome = await _mirror(clone)

        assert "feat/gone" not in _origin(clone)
        assert "feat/stays" in _origin(clone)
        assert outcome.pruned == 1

    async def test_a_forge_listing_no_heads_deletes_nothing(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        """An empty answer is a failure to be told about, never an instruction to delete every
        branch: deleting refs is what archives branch knowledge downstream, and one empty
        listing is not evidence enough for that."""
        upstream.commit("feat/a", "one")
        await _mirror(clone)
        before = _origin(clone)
        for name in list(upstream.heads()):
            upstream.delete(name)

        outcome = await _mirror(clone)

        assert _origin(clone) == before
        assert outcome.pruned == 0
        assert outcome.failures, "an empty listing must be reported, not treated as success"

    async def test_depth_is_honoured(self, upstream: _Upstream, clone: Path) -> None:
        for i in range(8):
            upstream.commit("feat/long", f"step {i}")

        await _mirror(clone, depth=2)

        assert _git(clone, "rev-list", "--count", "origin/feat/long") == "2"

    async def test_tags_are_not_downloaded(self, upstream: _Upstream, clone: Path) -> None:
        """Nothing in Council reads a tag; the repository that wedged the pipeline carried 498
        and production's heaviest carries 1 715, all fetched for nobody."""
        upstream.commit("feat/tagged", "release")
        upstream.tag("v9.9.9")

        await _mirror(clone)

        assert _git(clone, "tag", "--list") == ""


def _name_a_branch_head(upstream: _Upstream, clone: Path) -> str:
    """A forge branch literally named ``HEAD``, on work the default branch never took.

    Production's ``huge-crm`` has one (``refs/heads/HEAD``). Modern git will not create such a branch
    (``git branch HEAD`` is refused) but a forge still holds one pushed long ago, and ``ls-remote
    --heads`` lists it like any other. The clone carries ``origin/HEAD`` as a SYMBOLIC ref to the
    default branch — what a full ``git clone`` leaves, and what the stand's and production's
    ``huge-crm`` clones both hold — so a fetch into ``refs/remotes/origin/HEAD`` writes through it.
    """
    line = upstream.commit("line", "work the default branch never took")
    _git(upstream.bare, "update-ref", "refs/heads/HEAD", line)
    _git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return line


@pytest.mark.asyncio
class TestABranchNamedHEADOnTheForge:
    """Measured on the stand's and production's ``huge-crm`` clones, 2026-09-25: every pass that
    fetched the forge's ``HEAD`` branch alone wrote it THROUGH the ``origin/HEAD`` symref onto
    ``origin/develop`` (reflog: ``+refs/heads/HEAD:refs/remotes/origin/HEAD: forced-update``), and
    the next pass fetched develop back — the default branch pointed at foreign work every other
    hour, for everything that reads ``origin/<default>``, and both heads were fetched every pass.
    """

    async def test_the_default_branch_is_never_moved_by_it(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        line = _name_a_branch_head(upstream, clone)
        default = upstream.heads()["main"]
        assert line != default, "control: the HEAD branch must point elsewhere to be seen"

        for _ in range(2):
            outcome = await _mirror(clone)

            assert _git(clone, "rev-parse", "refs/remotes/origin/main") == default
            assert (
                _git(clone, "symbolic-ref", "refs/remotes/origin/HEAD")
                == "refs/remotes/origin/main"
            )
            assert outcome.failures == []

    async def test_once_the_rest_is_mirrored_nothing_is_fetched(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        _name_a_branch_head(upstream, clone)
        await _mirror(clone)

        outcome = await _mirror(clone)

        assert (outcome.changed, outcome.fetched) == (0, 0)
        forge = {name: sha for name, sha in upstream.heads().items() if name != "HEAD"}
        assert _origin(clone) == forge

    async def test_a_clone_it_already_moved_is_put_back(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        """The state the old mirror left on every other hour: the fix has to heal it, not only
        stop making more of it."""
        line = _name_a_branch_head(upstream, clone)
        await _mirror(clone)
        _git(clone, "update-ref", "refs/remotes/origin/main", line)

        await _mirror(clone)

        assert _git(clone, "rev-parse", "refs/remotes/origin/main") == upstream.heads()["main"]


def _many_branch_forge(root: Path, branches: int) -> str:
    """A bare forge with a 300-commit main line and ``branches`` one-commit branches off it."""
    bare = root / "many.git"
    _git(root, "init", "--bare", "--initial-branch=main", str(bare))
    lines: list[str] = []
    commits = 300
    for i in range(1, commits + 1):
        body = f"line {i}\n" * 20
        lines += ["commit refs/heads/main", f"mark :{i}", f"committer t <t@t> {1_600_000_000 + i} +0000",
                  "data 1", "c", *([f"from :{i - 1}"] if i > 1 else []),
                  f"M 644 inline f{i % 50}.txt", f"data {len(body)}", body, ""]
    for b in range(branches):
        body = f"branch {b}\n"
        lines += [f"commit refs/heads/b{b}", f"committer t <t@t> {1_700_000_000 + b} +0000", "data 1", "b",
                  f"from :{50 + (b * 7) % (commits - 50)}",
                  f"M 644 inline br{b % 20}.txt", f"data {len(body)}", body, ""]
    subprocess.run(
        ["git", "-C", str(bare), "fast-import", "--quiet"], input="\n".join(lines),
        text=True, check=True, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    return f"file://{bare.resolve()}"


def _pack_bytes(repo: Path) -> int:
    return sum(p.stat().st_size for p in (repo / ".git" / "objects" / "pack").glob("*.pack"))


@pytest.mark.asyncio
class TestAnIdleForgeCostsNothing:
    """The production cause, reproduced (2026-09-21).

    With many heads, ``git fetch --depth=N +refs/heads/*:refs/remotes/origin/*`` re-downloads the
    depth windows of EVERY branch when NOTHING moved: measured 0 bytes at 400 branches and 178 KB
    at 800 on this model, 6.8 MB at 2 600 — and ~300 MB an hour on production's 2 597-head
    ``huge-crm``, where the refresh reported ``refreshed refs for 0/1`` after eight minutes of
    download. That is the "two hundred branches at once" a pack left behind looked like: not new
    work, the idle hour. The mirror now names only heads that moved, so an idle hour runs no
    fetch at all.
    """

    async def test_an_idle_pass_downloads_nothing_where_the_wildcard_refetches(
        self, tmp_path: Path,
    ) -> None:
        url = _many_branch_forge(tmp_path, branches=800)
        clones_dir = tmp_path / "clones-many"
        clones_dir.mkdir()
        cloned = await _clone_or_pull(
            project_id=PID, canonical_url=url, branch="main",
            clones_dir=clones_dir, depth=50, subdir="repo",
        )
        assert not cloned.error, cloned.error
        repo = clones_dir / PID / "repo"
        # Every fetch keeps its own pack, so bytes received are bytes on disk — without this a
        # small fetch is unpacked into loose objects and the measurement reads zero regardless.
        _git(repo, "config", "fetch.unpackLimit", "1")
        assert len(_origin(repo)) == 801, "the first mirror must have brought every head in"

        # CONTROL: on this very clone, the old single wildcard fetch re-downloads on an idle pass.
        # If it did not, this input could not tell the old mirror from the new one.
        before = _pack_bytes(repo)
        _git(repo, "fetch", "-q", "--depth=50", "--prune", "--no-tags", "origin",
             "+refs/heads/*:refs/remotes/origin/*")
        assert _pack_bytes(repo) > before, "the model no longer reproduces the idle re-download"

        before = _pack_bytes(repo)
        outcome = await _mirror(repo, depth=50)

        # Bytes first: the downloaded pack IS the production cost; the count explains it.
        assert _pack_bytes(repo) == before
        assert outcome.changed == 0


@pytest.mark.asyncio
class TestProgressIsKept:
    async def test_a_pass_stopped_between_batches_keeps_what_it_fetched(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The production failure, bounded: the allowance runs out partway. What finished is in
        the clone; what did not is counted as deferred — not lost, not failed."""
        names = [f"feat/b{i}" for i in range(7)]
        for name in names:
            upstream.commit(name, name)
        monkeypatch.setattr(mod, "_MIRROR_BATCH_REFS", 2)
        readings = iter([1_000.0, 1_000.0, 0.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))

        outcome = await _mirror(clone)

        assert outcome.changed == 7
        assert outcome.fetched == 4
        assert outcome.deferred == 3
        assert outcome.failures == []
        assert len(set(_origin(clone)) & set(names)) == 4

    async def test_the_next_pass_brings_in_the_rest(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Convergence: the second pass starts from what the first KEPT, not from zero."""
        names = [f"feat/b{i}" for i in range(7)]
        for name in names:
            upstream.commit(name, name)
        monkeypatch.setattr(mod, "_MIRROR_BATCH_REFS", 2)
        readings = iter([1_000.0, 0.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))
        first = await _mirror(clone)
        assert first.fetched == 2

        monkeypatch.setattr(mod, "remaining", lambda: None)
        second = await _mirror(clone)

        assert second.changed == 5
        assert second.fetched == 5
        assert _origin(clone) == upstream.heads()

    async def test_a_head_deleted_between_listing_and_fetch_does_not_sink_its_batch(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A forge with 2 600 branches deletes some while a pass runs. git refuses a whole
        fetch when one named source is missing; the rest of the batch must still arrive."""
        upstream.commit("feat/doomed", "x")
        upstream.commit("feat/survivor", "y")
        real_ls_remote = mod._list_remote_heads  # noqa: SLF001

        async def _listed_then_deleted(*args: object, **kwargs: object) -> object:
            listing = await real_ls_remote(*args, **kwargs)  # type: ignore[arg-type]
            upstream.delete("feat/doomed")
            return listing

        monkeypatch.setattr(mod, "_list_remote_heads", _listed_then_deleted)

        outcome = await _mirror(clone)

        assert "feat/survivor" in _origin(clone)
        assert "feat/doomed" not in _origin(clone)
        assert outcome.fetched == 1


@pytest.mark.asyncio
class TestTheMirrorRunsUnderTheHeartbeat:
    async def test_the_heartbeat_is_alive_while_the_mirror_runs(
        self, upstream: _Upstream, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``clone_or_pull_repo`` runs under a 30 s heartbeat timeout, and the mirror is its
        longest git. The heartbeat used to be cancelled BEFORE the mirror started, so a mirror
        longer than thirty seconds let Temporal declare the attempt dead and start another on
        the same clone while this git was still writing into it."""
        import asyncio

        heartbeat_alive: list[bool] = []
        beats: list[asyncio.Task[None]] = []

        def _spawn(_project_id: str) -> asyncio.Task[None]:
            task = asyncio.create_task(asyncio.sleep(3_600))
            beats.append(task)
            return task

        async def _mirror_probe(*_a: object, **_k: object) -> mod.MirrorOutcome:
            # `cancelling()`, not `done()`: `cancel()` only REQUESTS cancellation, and a task
            # stays not-done until the loop runs it — `done()` read a cancelled heartbeat as
            # alive, and the first version of this test passed against the old code.
            heartbeat_alive.append(not beats[-1].done() and not beats[-1].cancelling())
            return mod.MirrorOutcome()

        monkeypatch.setattr(mod, "_spawn_heartbeat", _spawn)
        # The clone step mirrors through the UNLOCKED variant: it already holds the clone
        # (`clone_writer`), and the public `populate_remote_branches` would queue behind itself.
        monkeypatch.setattr(mod, "_mirror_remote_branches", _mirror_probe)
        clones_dir = tmp_path / "clones-hb"
        clones_dir.mkdir()

        result = await _clone_or_pull(
            project_id=PID, canonical_url=upstream.url, branch="main",
            clones_dir=clones_dir, depth=5, subdir="repo",
        )
        await asyncio.sleep(0)

        assert not result.error
        assert heartbeat_alive == [True]
        assert beats[-1].cancelled(), "the heartbeat must still stop once the work is done"


@pytest.mark.asyncio
class TestTheMirrorNeverBlocks:
    async def test_an_unreachable_forge_is_reported_and_changes_nothing(
        self, upstream: _Upstream, clone: Path, tmp_path: Path,
    ) -> None:
        """An enhancement, never a blocker: the checkout already succeeded."""
        upstream.commit("feat/a", "one")
        await _mirror(clone)
        before = _origin(clone)
        _git(clone, "config", "remote.origin.url", f"file://{tmp_path / 'nowhere.git'}")

        outcome = await _mirror(clone)

        assert _origin(clone) == before
        assert outcome.failures
        assert outcome.fetched == 0

    async def test_debris_is_cleared_before_the_mirror_adds_to_it(
        self, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A ``shallow.lock`` from a previous stop blocks this fetch dead, and this fetch is the
        thing most likely to have left one."""
        cleared: list[Path] = []

        def _clear(repo: Path) -> list[Path]:
            cleared.append(repo)
            return []

        monkeypatch.setattr(mod, "clear_git_debris", _clear)

        await _mirror(clone)

        assert cleared == [clone]


@pytest.mark.asyncio
class TestTheMirrorRecordsWhatTheCloneLacks:
    """ADR-167: the sweep reads the clone, and a head the mirror has not fetched yet is absent
    from it without being gone from the forge. The mirror is the only party that knows the
    difference, so it writes it down; a sweep that finds no record cannot vouch for anything.
    """

    async def test_a_clone_no_mirror_pass_has_listed_has_no_record_and_says_why(
        self, upstream: _Upstream, tmp_path: Path,
    ) -> None:
        """A clone made by a release before this record existed — or one whose every mirror pass
        failed to list the forge. The analysis clone path mirrors at once, so this is the shape
        a sweep meets only then, and it must not read as "nothing is missing"."""
        older = tmp_path / "older-release-clone"
        _git(tmp_path, "clone", "-q", upstream.url, str(older))

        state, why = mod.read_mirror_state(older)

        assert state is None
        assert "has not listed" in why

    async def test_the_analysis_clone_path_records_at_once(self, clone: Path) -> None:
        """Control for the test above: through the product's own clone path the record exists
        from the first moment, so "no record" really is the older-clone case."""
        state, why = mod.read_mirror_state(clone)

        assert why == ""
        assert state is not None

    async def test_a_complete_pass_records_that_nothing_is_missing(
        self, upstream: _Upstream, clone: Path,
    ) -> None:
        for name in ("feat/a", "feat/b"):
            upstream.commit(name, name)

        await _mirror(clone)
        state, why = mod.read_mirror_state(clone)

        assert why == ""
        assert state is not None
        assert state.forge_heads == len(upstream.heads())
        assert state.absent == ()

    async def test_a_pass_stopped_between_batches_names_the_heads_it_did_not_bring(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The production population: new heads a pass had no allowance left to fetch."""
        names = [f"feat/b{i}" for i in range(7)]
        for name in names:
            upstream.commit(name, name)
        monkeypatch.setattr(mod, "_MIRROR_BATCH_REFS", 2)
        readings = iter([1_000.0, 1_000.0, 0.0])
        monkeypatch.setattr(mod, "remaining", lambda: next(readings, 0.0))

        outcome = await _mirror(clone)
        state, _ = mod.read_mirror_state(clone)

        assert outcome.deferred == 3
        assert state is not None
        assert set(state.absent) == set(names) - set(_origin(clone))
        assert len(state.absent) == 3

    async def test_the_record_is_measured_from_the_clone_not_from_the_pass(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A fetch that CLAIMS success and brought nothing must not read as a complete mirror.

        Control for the measurement: the pass's own bookkeeping says every head was fetched,
        so a record derived from it would say nothing is missing — and a sweep would mark both
        branches deleted.
        """
        upstream.commit("feat/a", "a")
        upstream.commit("feat/b", "b")

        async def _claims_success(_repo: Path, batch: list[str], **_: object) -> tuple[int, str]:
            return len(batch), ""

        monkeypatch.setattr(mod, "_fetch_heads", _claims_success)

        outcome = await _mirror(clone)
        state, _ = mod.read_mirror_state(clone)

        assert outcome.fetched == 2 and outcome.deferred == 0
        assert state is not None
        assert set(state.absent) == {"feat/a", "feat/b"}

    async def test_a_forge_that_listed_no_heads_leaves_the_last_record_alone(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """"The forge said nothing" cannot vouch for anything, so it must not overwrite what a
        pass that could list the forge measured."""
        upstream.commit("feat/a", "a")
        await _mirror(clone)
        before, _ = mod.read_mirror_state(clone)

        async def _lists_nothing(*_: object, **__: object) -> tuple[dict[str, str], str]:
            return {}, ""

        monkeypatch.setattr(mod, "_list_remote_heads", _lists_nothing)
        await _mirror(clone)
        after, _ = mod.read_mirror_state(clone)

        assert after == before

    async def test_a_malformed_record_is_no_record(self, clone: Path) -> None:
        (clone / ".git" / mod.MIRROR_STATE_FILE).write_text("{not json", encoding="utf-8")

        state, why = mod.read_mirror_state(clone)

        assert state is None
        assert "malformed" in why
