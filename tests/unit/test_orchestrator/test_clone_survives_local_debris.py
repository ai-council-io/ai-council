"""Nothing on disk in a clone may wedge an analysis.

Council's clone is a CACHE, not a workspace: it never carries a change anybody
needs, so anything in it that gets in the way can be discarded. The working tree
already lives by that rule (``checkout -f -B`` then ``clean -fd`` throws away any
local drift). ``.git`` metadata did not, and a single leftover file stopped
every analysis of a project for nineteen days.

Production, 2026-07-15 → 2026-08-03: ``git fetch`` mirroring 695 branches of an
865 MB repository ran past the 300 s subprocess timeout and was killed with
SIGKILL — which git cannot trap — mid-rewrite of ``.git/shallow``. The orphan
``shallow.lock`` outlived the process, two container lifetimes and a restart.
Every later run met the same disk state and failed identically:
355 failed jobs, the nightly sweep dead every night, and the error classified
"permanent — no retry" so not one of the three attempts was spent.

The same reasoning the slot reclaim already states applies to it: *nobody can
repair a Docker volume by hand, and every retry meets the same disk state.*

Three layers, each tested here, each sufficient on its own for the common case:

1. do not create the debris — SIGTERM first, so git removes its own lock;
2. clear debris that exists — a lock, a half-received pack, a keep-file of a
   fetch that never finished — older than any live git of ours can be;
3. if the clone is still unusable, throw it away and clone again.
"""
from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from orchestrator_service.activities.clone_repo import (
    _clone_or_pull,
    _is_local_state_error,
    clear_git_debris,
)

_HERMETIC_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


@pytest.fixture
def upstream(tmp_path: Path) -> Iterator[tuple[str, str]]:
    repo = tmp_path / "upstream"
    repo.mkdir()
    _run_git(repo, "init", "--initial-branch=main")
    (repo / "README.md").write_text("hello\n")
    _run_git(repo, "add", "README.md")
    _run_git(repo, "commit", "-m", "initial")
    yield f"file://{repo.resolve()}", _run_git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clones_dir(tmp_path: Path) -> Path:
    d = tmp_path / "clones"
    d.mkdir()
    return d


PID = "11111111-1111-1111-1111-111111111111"


async def _clone(clones_dir: Path, url: str) -> object:
    return await _clone_or_pull(
        project_id=PID, canonical_url=url, branch="main",
        clones_dir=clones_dir, depth=1, subdir="repo",
    )


class TestClearingStaleLocks:
    """Layer 2. A lock older than any live git of ours cannot have an owner."""

    def _repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "r"
        (repo / ".git" / "refs").mkdir(parents=True)
        return repo

    def test_an_old_lock_is_removed(self, tmp_path: Path) -> None:
        """The production shape exactly: ``shallow.lock`` from a killed fetch."""
        repo = self._repo(tmp_path)
        lock = repo / ".git" / "shallow.lock"
        lock.write_text("abc\n")
        os.utime(lock, (time.time() - 86_400, time.time() - 86_400))

        removed = clear_git_debris(repo)

        assert not lock.exists()
        assert [p.name for p in removed] == ["shallow.lock"]

    def test_a_nested_lock_is_removed(self, tmp_path: Path) -> None:
        """``index.lock`` sits at the top, ``refs/heads/main.lock`` does not."""
        repo = self._repo(tmp_path)
        nested = repo / ".git" / "refs" / "heads"
        nested.mkdir(parents=True)
        lock = nested / "main.lock"
        lock.write_text("")
        os.utime(lock, (time.time() - 86_400, time.time() - 86_400))

        clear_git_debris(repo)

        assert not lock.exists()

    def test_a_fresh_lock_is_left_alone(self, tmp_path: Path) -> None:
        """It may belong to a git we started seconds ago. Our own processes
        cannot outlive the subprocess timeout, so age is a FACT about ownership
        rather than a guess — but only past that horizon."""
        repo = self._repo(tmp_path)
        lock = repo / ".git" / "index.lock"
        lock.write_text("")

        removed = clear_git_debris(repo)

        assert lock.exists()
        assert removed == []

    def test_nothing_but_locks_is_touched(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        keep = repo / ".git" / "shallow"
        keep.write_text("real state\n")
        os.utime(keep, (time.time() - 86_400, time.time() - 86_400))

        clear_git_debris(repo)

        assert keep.read_text() == "real state\n"

    def test_a_missing_repository_is_not_an_error(self, tmp_path: Path) -> None:
        """Called before every git operation, including on a path that has no
        clone yet. It must never be the thing that fails."""
        assert clear_git_debris(tmp_path / "nope") == []


def _age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


class TestClearingWhatAKilledFetchLeaves:
    """Layer 2, the disk-filling half (production, 2026-09-20).

    A fetch stopped mid-download leaves ``objects/pack/tmp_pack_*`` — index-pack writes the
    incoming pack there and removes it only on success. Nothing in git removes it afterwards
    either: ``gc --auto`` and ``maintenance run --auto`` (which is all a fetch triggers) do not
    count it towards any threshold and never ran a prune; only an explicit ``git gc`` does.
    Measured on git 2.54, the version in the image. 171 of them, ~300 MB each, filled the host.
    """

    def _pack_dir(self, tmp_path: Path) -> Path:
        pack = tmp_path / "r" / ".git" / "objects" / "pack"
        pack.mkdir(parents=True)
        return pack

    def test_an_old_half_received_pack_is_removed(self, tmp_path: Path) -> None:
        pack = self._pack_dir(tmp_path)
        tmp_pack = pack / "tmp_pack_1KGV1p"
        tmp_pack.write_bytes(b"PACK" + b"\0" * 64)
        _age(tmp_pack, 86_400)
        tmp_idx = pack / "tmp_idx_zK7ezV"
        tmp_idx.write_bytes(b"\0")
        _age(tmp_idx, 86_400)

        removed = clear_git_debris(tmp_path / "r")

        assert not tmp_pack.exists()
        assert not tmp_idx.exists()
        assert sorted(p.name for p in removed) == ["tmp_idx_zK7ezV", "tmp_pack_1KGV1p"]

    def test_a_pack_still_being_received_is_left_alone(self, tmp_path: Path) -> None:
        """The discriminating age: a mirror fetch may legitimately run for
        ``_MIRROR_FETCH_TIMEOUT_SECONDS``, and its pack is written the whole time. A horizon
        shorter than that — the 20 minutes the lock sweep used — deletes a live download."""
        from orchestrator_service.activities import clone_repo as mod

        pack = self._pack_dir(tmp_path)
        live = pack / "tmp_pack_live01"
        live.write_bytes(b"PACK")
        _age(live, mod._MIRROR_FETCH_TIMEOUT_SECONDS)  # noqa: SLF001

        assert clear_git_debris(tmp_path / "r") == []
        assert live.exists()

    def test_a_lock_is_judged_by_the_same_horizon(self, tmp_path: Path) -> None:
        """The same latent defect, older: a lock held by a thirty-minute mirror was
        'ownerless' at twenty."""
        from orchestrator_service.activities import clone_repo as mod

        repo = tmp_path / "r"
        (repo / ".git").mkdir(parents=True)
        lock = repo / ".git" / "shallow.lock"
        lock.write_text("")
        _age(lock, mod._MIRROR_FETCH_TIMEOUT_SECONDS)  # noqa: SLF001

        assert clear_git_debris(repo) == []

    def test_the_keep_file_of_a_fetch_that_never_finished_is_removed(
        self, tmp_path: Path,
    ) -> None:
        """A fetch killed AFTER index-pack but before the ref update leaves its pack pinned by
        ``pack-*.keep`` saying ``fetch-pack <pid> on <host>``: kept packs are skipped by every
        repack, forever. Production had one, 345 MB, from 2026-09-15. The pack itself stays —
        it is valid data; only the pin of a dead fetch goes."""
        pack = self._pack_dir(tmp_path)
        data = pack / "pack-e71a.pack"
        data.write_bytes(b"PACK")
        _age(data, 86_400)
        keep = pack / "pack-e71a.keep"
        keep.write_text("fetch-pack 3226252 on ad201b0d17fd\n")
        _age(keep, 86_400)

        removed = clear_git_debris(tmp_path / "r")

        assert not keep.exists()
        assert data.exists()
        assert [p.name for p in removed] == ["pack-e71a.keep"]

    def test_a_keep_file_somebody_meant_is_left_alone(self, tmp_path: Path) -> None:
        """A keep-file is also how a person pins a pack on purpose. Only the message git
        writes for an in-flight fetch marks one as ours."""
        pack = self._pack_dir(tmp_path)
        keep = pack / "pack-abcd.keep"
        keep.write_text("pinned by hand\n")
        _age(keep, 86_400)
        empty = pack / "pack-ef01.keep"
        empty.write_text("")
        _age(empty, 86_400)

        assert clear_git_debris(tmp_path / "r") == []
        assert keep.exists()
        assert empty.exists()

    def test_real_packs_are_never_touched(self, tmp_path: Path) -> None:
        pack = self._pack_dir(tmp_path)
        names = ["pack-a8af.pack", "pack-a8af.idx", "pack-a8af.rev", "multi-pack-index"]
        for name in names:
            (pack / name).write_bytes(b"x")
            _age(pack / name, 86_400)

        clear_git_debris(tmp_path / "r")

        assert sorted(p.name for p in pack.iterdir()) == sorted(names)

    def test_the_horizon_outlives_every_git_we_start(self) -> None:
        """The relation, not the number: past the horizon no git of ours can still be alive,
        because every one is stopped at its timeout plus the SIGTERM grace. Raising a timeout
        then moves the horizon with it instead of silently re-opening the race."""
        from orchestrator_service.activities import clone_repo as mod

        longest = max(
            mod._GIT_SUBPROCESS_TIMEOUT_SECONDS,  # noqa: SLF001
            mod._MIRROR_FETCH_TIMEOUT_SECONDS,  # noqa: SLF001
        ) + mod._SIGTERM_GRACE_SECONDS  # noqa: SLF001
        assert longest < mod._STALE_DEBRIS_AGE_SECONDS  # noqa: SLF001


class TestRecognisingLocalState:
    """Layer 3's trigger. These say the DISK is wrong, not the network."""

    @pytest.mark.parametrize("stderr", [
        "fatal: Unable to create '/clones/p/r/.git/shallow.lock': File exists.",
        "fatal: Unable to create '/x/.git/index.lock': File exists.",
        "error: could not lock config file .git/config: File exists",
        "fatal: loose object 8d9a1f is corrupt",
        "error: object file .git/objects/ab/cd is empty",
        "fatal: not a git repository: '/clones/p/r/.git'",
        "fatal: bad object HEAD",
    ])
    def test_local_state_errors_are_recognised(self, stderr: str) -> None:
        assert _is_local_state_error(stderr)

    @pytest.mark.parametrize("stderr", [
        "fatal: Authentication failed for 'https://example.test/'",
        "fatal: couldn't find remote ref feat/nope",
        "fatal: unable to access 'https://x/': Connection reset by peer",
        "Operation timed out after 300s: aborted by orchestrator",
        "",
    ])
    def test_remote_and_auth_errors_are_not(self, stderr: str) -> None:
        """Re-cloning cannot fix a wrong password or a missing branch, and
        throwing away an 865 MB clone to find that out is the expensive way to
        learn nothing."""
        assert not _is_local_state_error(stderr)


@pytest.mark.asyncio
class TestAnAnalysisSurvivesTheDebris:
    """End to end against a real git, on the real failure."""

    async def test_a_stale_lock_does_not_stop_a_re_analysis(
        self, clones_dir: Path, upstream: tuple[str, str],
    ) -> None:
        """The production incident, reproduced and then survived."""
        url, head = upstream
        first = await _clone(clones_dir, url)
        assert not first.error  # type: ignore[attr-defined]

        lock = clones_dir / PID / "repo" / ".git" / "shallow.lock"
        lock.write_text("deadbeef\n")
        os.utime(lock, (time.time() - 86_400, time.time() - 86_400))

        second = await _clone(clones_dir, url)

        assert not second.error  # type: ignore[attr-defined]
        assert second.head_sha == head  # type: ignore[attr-defined]
        assert not lock.exists()

    async def test_a_corrupt_clone_is_thrown_away_and_re_cloned(
        self, clones_dir: Path, upstream: tuple[str, str],
    ) -> None:
        """Layer 3. Nothing in the clone is worth keeping, so a clone that
        cannot be repaired is replaced rather than reported."""
        url, head = upstream
        await _clone(clones_dir, url)

        objects = clones_dir / PID / "repo" / ".git" / "objects"
        for obj in objects.rglob("*"):
            if obj.is_file():
                # git writes its object store read-only; a disk that ate a byte
                # does not care about the mode bits.
                obj.chmod(0o644)
                obj.write_bytes(b"corrupt")

        result = await _clone(clones_dir, url)

        assert not result.error  # type: ignore[attr-defined]
        assert result.head_sha == head  # type: ignore[attr-defined]

    async def test_a_clone_with_no_git_dir_at_all_recovers(
        self, clones_dir: Path, upstream: tuple[str, str],
    ) -> None:
        url, head = upstream
        await _clone(clones_dir, url)

        git_dir = clones_dir / PID / "repo" / ".git"
        for child in git_dir.iterdir():
            if child.is_file():
                child.unlink()

        result = await _clone(clones_dir, url)

        assert not result.error  # type: ignore[attr-defined]
        assert result.head_sha == head  # type: ignore[attr-defined]


@pytest.mark.asyncio
class TestATimedOutGitIsAskedBeforeItIsKilled:
    """Layer 1. SIGKILL cannot be trapped, so a killed git keeps its locks."""

    async def test_the_process_gets_a_chance_to_clean_up(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        """Stands in for git removing its own lockfile: the child traps SIGTERM
        and writes a marker. If we went straight to SIGKILL — as the code did,
        against its own docstring — the marker would never appear, which is the
        difference between a slow fetch and a project wedged for nineteen days.
        """
        from orchestrator_service.activities import clone_repo as mod

        monkeypatch.setattr(mod, "_GIT_SUBPROCESS_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(mod, "_SIGTERM_GRACE_SECONDS", 5.0)
        marker = tmp_path / "cleaned-up"

        rc, stderr = await mod._run_subprocess(  # noqa: SLF001
            # ``sleep & wait`` rather than a foreground sleep: a POSIX shell
            # defers a trap until the current foreground command finishes, so
            # the plain form would never run the handler inside the grace
            # window and would be testing the shell, not us. git handles the
            # signal promptly, which is what this stands in for.
            ["sh", "-c", f"trap 'touch {marker}; exit 0' TERM; sleep 30 & wait"],
            env={},
        )

        assert marker.exists()
        assert rc == -1
        assert "timed out" in stderr

    async def test_a_git_that_ignores_sigterm_is_still_killed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Some transports ignore SIGTERM mid-read. The grace window is short
        on purpose: this path exists to abort a hang, not to wait on one."""
        from orchestrator_service.activities import clone_repo as mod

        monkeypatch.setattr(mod, "_GIT_SUBPROCESS_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(mod, "_SIGTERM_GRACE_SECONDS", 0.3)

        rc, stderr = await mod._run_subprocess(  # noqa: SLF001
            ["sh", "-c", "trap '' TERM; sleep 30 & wait"], env={},
        )

        assert rc == -1
        assert "timed out" in stderr
