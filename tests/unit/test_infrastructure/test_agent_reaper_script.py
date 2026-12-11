"""The root reaper finishes what the unprivileged agent cannot.

Three jobs share this timer because they share a reason: each needs root. Job 1
reclaims sysbox stores whose container is gone. Job 2 removes stands Council
condemned whose `rmtree` failed on root-owned files. Job 3 restores the agent's
own `~/.claude` after a task container's root took it over — which locked the
agent out of its own OAuth login on 2026-08-10. None of the three can be retried
AS THE AGENT: they are privilege failures, not transient ones.

Tested by running the script, not by reading it: the shape that matters here is
"does rm -rf reach the right directory and only that one", which no amount of
grepping establishes.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO_ROOT / "infrastructure" / "scripts" / "council-agent-reap.sh"


def _run(work_dir: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(_SCRIPT)],  # noqa: S607
        env={
            "PATH": "/usr/bin:/bin",
            "COUNCIL_AGENT_WORK_DIR": str(work_dir),
            # Absent on purpose: job 1 must not be reachable without docker, and
            # job 2 must run anyway.
            "SYSBOX_DIR": str(tmp_path / "no-sysbox-here"),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
class TestCondemnedStandReclaim:
    def test_a_condemned_stand_is_removed(self, tmp_path: Path) -> None:
        work = tmp_path / "dev"
        stand = work / "task-abc123"
        stand.mkdir(parents=True)
        (stand / "payload").write_text("x")
        (work / ".condemned").mkdir()
        (work / ".condemned" / "abc123").write_text("")

        result = _run(work, tmp_path)
        assert result.returncode == 0, result.stderr
        assert not stand.exists()

    def test_the_task_home_is_reclaimed_with_the_stand(self, tmp_path: Path) -> None:
        """The task's private agent home is a SIBLING of the stand (`task-<id>.claude`,
        ADR-084) and is root-owned for exactly the same reason: the worker wrote it as root
        inside the container. Job 2 took only the stand, so the home stayed on the disk with no
        task row left to name it — and this timer is the only process privileged to take it."""
        work = tmp_path / "dev"
        stand = work / "task-abc123"
        home = work / "task-abc123.claude"
        stand.mkdir(parents=True)
        (home / "projects").mkdir(parents=True)
        (work / ".condemned").mkdir()
        (work / ".condemned" / "abc123").write_text("")

        result = _run(work, tmp_path)

        assert result.returncode == 0, result.stderr
        assert not stand.exists()
        assert not home.exists(), result.stdout

    def test_a_home_without_a_stand_is_still_reclaimed(self, tmp_path: Path) -> None:
        """What the old code left behind: the agent removed the stand, the home outlived it, and
        the marker then found nothing to do because the script only looked at the stand."""
        work = tmp_path / "dev"
        home = work / "task-abc123.claude"
        (home / "plans").mkdir(parents=True)
        (work / ".condemned").mkdir()
        (work / ".condemned" / "abc123").write_text("")

        result = _run(work, tmp_path)

        assert result.returncode == 0, result.stderr
        assert not home.exists(), result.stdout

    def test_the_marker_survives_for_the_agent_to_clear(
        self, tmp_path: Path,
    ) -> None:
        """Two processes remove things here; exactly one decides the instruction
        is finished, and it is the agent. Clearing the marker from both sides
        invites the classic race where the agent re-marks a stand it just saw
        vanish."""
        work = tmp_path / "dev"
        (work / "task-abc123").mkdir(parents=True)
        (work / ".condemned").mkdir()
        marker = work / ".condemned" / "abc123"
        marker.write_text("")

        _run(work, tmp_path)
        assert marker.exists()

    def test_an_unmarked_stand_is_never_touched(self, tmp_path: Path) -> None:
        """The failure this guards is total: every live stand on the VM deleted
        in one sweep."""
        work = tmp_path / "dev"
        live = work / "task-alive"
        live.mkdir(parents=True)
        (live / "payload").write_text("x")
        (work / ".condemned").mkdir()

        _run(work, tmp_path)
        assert (live / "payload").exists()

    @pytest.mark.parametrize("evil", ["..", ".", "a/../../etc", "with space"])
    def test_a_malformed_marker_cannot_aim_rm_at_anything(
        self, tmp_path: Path, evil: str,
    ) -> None:
        """This runs as root with `rm -rf`. A marker named `..` would resolve the
        target to the work dir itself and take every live stand with it."""
        work = tmp_path / "dev"
        live = work / "task-alive"
        live.mkdir(parents=True)
        (live / "payload").write_text("x")
        marker = work / ".condemned" / evil
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            marker.parent.joinpath(evil).parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("")
        except OSError:
            pytest.skip(f"filesystem will not create a marker named {evil!r}")

        _run(work, tmp_path)
        assert work.exists()
        assert (live / "payload").exists()

    def test_a_missing_work_dir_is_not_an_error(self, tmp_path: Path) -> None:
        """A VM whose agent has never cloned anything must not log failures."""
        result = _run(tmp_path / "never-created", tmp_path)
        assert result.returncode == 0, result.stderr


def _run_job1(
    tmp_path: Path,
    *,
    sysbox_dir: Path,
    docker_ids: list[str] | None,
    mountinfo: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the reaper with job 1 reachable: a fake `docker` and a fake /proc.

    `docker_ids=None` makes the fake exit non-zero — the "docker is not
    answering" branch, which must reclaim nothing.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    if docker_ids is None:
        docker.write_text("#!/bin/sh\nexit 1\n")
    else:
        listing = tmp_path / "docker-ids.txt"
        listing.write_text("".join(f"{i}\n" for i in docker_ids))
        docker.write_text(f'#!/bin/sh\ncat "{listing}"\n')
    docker.chmod(0o755)

    proc = tmp_path / "proc" / "1"
    proc.mkdir(parents=True, exist_ok=True)
    (proc / "mountinfo").write_text(mountinfo)

    return subprocess.run(  # noqa: S603
        ["bash", str(_SCRIPT)],  # noqa: S607
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "COUNCIL_AGENT_WORK_DIR": str(tmp_path / "no-work-dir"),
            "SYSBOX_DIR": str(sysbox_dir),
            "MOUNTINFO_ROOT": str(tmp_path / "proc"),
        },
        capture_output=True,
        text=True,
        timeout=120,
    )


def _store(sysbox_dir: Path, container_id: str) -> Path:
    store = sysbox_dir / container_id
    (store / "overlay2").mkdir(parents=True)
    (store / "overlay2" / "layer").write_text("image data")
    return store


def _mountinfo_line(store: Path) -> str:
    """A sysbox store bind-mounted onto a container's /var/lib/docker."""
    return (
        f"3150 3121 8:1 {store} /var/lib/docker rw,relatime shared:407 "
        "- ext4 /dev/sda1 rw,discard,errors=remount-ro\n"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
class TestOrphanedSysboxStoreReclaim:
    """Job 1 decides an `rm -rf` on 4 GB of a possibly-live stand's storage.

    It shipped untested — the suite above deliberately pointed SYSBOX_DIR at
    nothing — and on 2026-08-10 it deleted the inner image store of a LIVE task
    on the laptop VM. The container's /var/lib/docker became a mount whose source
    no longer existed (the kernel marks it `//deleted`), its dockerd could not
    stage a single image layer, and the task was wedged mid-work: every
    `docker pull` failed with `open /var/lib/docker/tmp/GetImageBlob…: no such
    file or directory`.
    """

    _LIVE = "e725fe33ee0781ebee601fd57fc0ef41af377ce8d1342c5d562e6d78a1574583"
    _GONE = "cfe8a1fbd27265c2bf71057db5f04181306854fb050b276c79da76c6c5f09131"

    def test_a_truly_orphaned_store_is_reclaimed(self, tmp_path: Path) -> None:
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._GONE)

        result = _run_job1(tmp_path, sysbox_dir=sysbox, docker_ids=[self._LIVE])
        assert result.returncode == 0, result.stderr
        assert not store.exists(), "the whole point of the reaper"

    def test_a_live_store_survives_a_long_docker_listing(
        self, tmp_path: Path,
    ) -> None:
        """The regression that cost a live task its stand.

        The check was `printf '%s\\n' "$ids" | grep -q "^$id"` under `pipefail`.
        `grep -q` exits on its FIRST match, `printf` then takes EPIPE, and
        `pipefail` promotes that non-zero status to the pipeline's — so a match
        reads as a miss and the live store is removed.

        In production this is a scheduling RACE that fires at any input size
        (measured ~2 per 20 000 runs on a 260-byte listing, which is what the VM
        actually had). A long listing with the match at the front does not create
        the bug — it makes it DETERMINISTIC, which is the only way to pin a
        1-in-10 000 race in a test that must not flake.
        """
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._LIVE)
        # Live container first, then enough others to overflow the pipe buffer.
        ids = [self._LIVE, *(f"{n:064x}" for n in range(50_000))]

        result = _run_job1(tmp_path, sysbox_dir=sysbox, docker_ids=ids)
        assert result.returncode == 0, result.stderr
        assert (store / "overlay2" / "layer").exists(), (
            "the reaper deleted a store whose container docker DOES list"
        )

    def test_a_mounted_store_survives_docker_forgetting_it(
        self, tmp_path: Path,
    ) -> None:
        """The second oracle, and the one that cannot be raced.

        Whatever the docker listing says or fails to say, a store that is
        bind-mounted is in use. This is the guard that makes the failure class
        unreachable rather than just fixing the one arithmetic that caused it.
        """
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._LIVE)

        result = _run_job1(
            tmp_path,
            sysbox_dir=sysbox,
            docker_ids=[],
            mountinfo=_mountinfo_line(store),
        )
        assert result.returncode == 0, result.stderr
        assert (store / "overlay2" / "layer").exists(), (
            "a store mounted onto a running container's /var/lib/docker was "
            "removed — this is the exact wedge the reaper caused live"
        )

    def test_an_abbreviated_docker_id_still_counts_as_live(
        self, tmp_path: Path,
    ) -> None:
        """Store dirs carry the full 64-char id; a listing may abbreviate. The
        prefix has to be honoured in both directions, because guessing wrong in
        this direction deletes a live stand."""
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._LIVE)

        result = _run_job1(
            tmp_path, sysbox_dir=sysbox, docker_ids=[self._LIVE[:12]],
        )
        assert result.returncode == 0, result.stderr
        assert (store / "overlay2" / "layer").exists()

    def test_docker_not_answering_reclaims_nothing(self, tmp_path: Path) -> None:
        """No listing means no evidence. Reaping on no evidence would wipe every
        stand on the VM in one sweep."""
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._GONE)

        result = _run_job1(tmp_path, sysbox_dir=sysbox, docker_ids=None)
        assert result.returncode == 0, result.stderr
        assert (store / "overlay2" / "layer").exists()

    def test_a_deleted_mount_source_does_not_block_reclaim(
        self, tmp_path: Path,
    ) -> None:
        """The wedged stand's mount lingers as `<store>//deleted`. That id must
        not become a permanent reason to keep the NEXT store of the same name
        alive — and the stale entry must not crash the sweep."""
        sysbox = tmp_path / "sysbox"
        store = _store(sysbox, self._GONE)
        stale = _mountinfo_line(sysbox / f"{self._LIVE}//deleted")

        result = _run_job1(
            tmp_path, sysbox_dir=sysbox, docker_ids=[], mountinfo=stale,
        )
        assert result.returncode == 0, result.stderr
        assert not store.exists()


class TestRootSideUnitsShipWithTheToolkit:
    """Root-side ops must reach a VM more than once.

    The reaper is root-side, and root-side ops used to ship ONLY through
    install-council-agent.sh — which needs an enrolment JWT and a full apt pass,
    so in practice a VM gets them at first install and never again. Every later
    fix then sits on the Council host doing nothing while the VM runs the old
    unit. The toolkit updater already runs as root against the same /agent/ base,
    so it carries them too.

    Two callers, one routine: a copied install routine is the drift that already
    shipped a workspace image missing a unit it COPYs.
    """

    _LIB = _REPO_ROOT / "infrastructure" / "scripts" / "council-agent-reap-lib.sh"
    _INSTALLER = _REPO_ROOT / "infrastructure" / "scripts" / "install-council-agent.sh"
    _UPDATER = _REPO_ROOT / "infrastructure" / "scripts" / "council-agent-update.sh"

    def test_the_updater_installs_them_too(self) -> None:
        text = self._UPDATER.read_text(encoding="utf-8")
        assert "council-agent-reap-lib.sh" in text, (
            "the toolkit updater does not refresh root-side units — a fix to them "
            "would reach only VMs that re-run the full installer"
        )
        assert "reap_install_units" in text

    def test_both_callers_source_the_shared_routine(self) -> None:
        for caller in (self._INSTALLER, self._UPDATER):
            text = caller.read_text(encoding="utf-8")
            assert "reap_install_units" in text, f"{caller.name} does not use the lib"
            # A caller that fetches the units itself has forked the routine.
            assert "/etc/systemd/system/council-agent-reap.timer" not in text, (
                f"{caller.name} installs the reaper units by hand instead of "
                "calling reap_install_units — the two copies will drift"
            )

    def test_the_shared_routine_retires_the_old_unit(self) -> None:
        """A rename leaves the superseded timer enabled on every existing VM."""
        text = self._LIB.read_text(encoding="utf-8")
        assert "council-agent-reap-sysbox" in text
        assert "disable --now" in text

    @pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
    def test_the_shared_routine_is_sourceable_on_its_own(self) -> None:
        """Both callers `.` it from scripts with different helpers, different
        error handling and different `set` flags. It must not depend on any."""
        result = subprocess.run(  # noqa: S603
            ["bash", "-euo", "pipefail", "-c",  # noqa: S607
             f". {self._LIB}; declare -F reap_install_units reap_retire_superseded"],
            capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, result.stderr


class TestTheUpdaterUpdatesItself:
    """A frozen updater freezes everything it carries.

    Root-side fixes now ride the toolkit update — but only as far as the updater
    on the VM understands them, and that script arrived with the last full
    install. Left alone it is the one file a fix can never reach without an
    enrolment JWT and an apt pass, which is the dead end the whole arrangement
    exists to remove.
    """

    _UPDATER = _REPO_ROOT / "infrastructure" / "scripts" / "council-agent-update.sh"

    def test_it_replaces_its_own_script(self) -> None:
        text = self._UPDATER.read_text(encoding="utf-8")
        assert "refresh_self" in text
        assert "council-agent-update.sh" in text

    def test_it_swaps_by_rename_not_in_place(self) -> None:
        """This script is running while it does this. `install` and `cp` truncate
        the destination in place, and bash reads its input lazily — the tail of
        the file would change underneath the interpreter mid-pass. Only a rename
        leaves the open inode alone."""
        text = self._UPDATER.read_text(encoding="utf-8")
        start = text.index("refresh_self() {")
        body = text[start:text.index("\n}", start)]
        assert "mv -f" in body
        for unsafe in ("install -m", "cp -f", "cp ", "install "):
            assert unsafe not in body, (
                f"refresh_self uses `{unsafe.strip()}` on a script that is "
                "currently executing — use mv, which is atomic"
            )

    def test_it_takes_its_own_path_from_reality(self) -> None:
        """It wrote to a hardcoded /usr/local/bin while systemd ran the
        /usr/local/sbin copy: the refresh "succeeded" every time and updated a
        file nobody executes. A literal path here is the bug."""
        text = self._UPDATER.read_text(encoding="utf-8")
        start = text.index("refresh_self() {")
        body = text[start:text.index("\n}", start)]
        assert "BASH_SOURCE" in body
        # Comments name both paths to explain the bug; only code is checked.
        code = "\n".join(
            ln for ln in body.splitlines() if not ln.lstrip().startswith("#")
        )
        assert "/usr/local/" not in code, (
            "refresh_self hardcodes an install directory again — derive it from "
            "the running script so it cannot disagree with the unit"
        )


class TestUnitsPointWhereSomethingInstalls:
    """An ExecStart path and an install path that disagree fail silently.

    This is not hypothetical. `refresh_self` was written to replace
    /usr/local/bin/council-agent-update.sh while the unit runs the copy in
    /usr/local/sbin. Everything reported success — the download worked, the
    rename worked, the log said "updater refreshed" — and the updater systemd
    actually executes stayed frozen, with a second unused copy beside it. Only a
    live check on the VM caught it.

    The general property: every privileged agent unit must name a path that some
    installer writes, at that exact directory.
    """

    _SCRIPTS = _REPO_ROOT / "infrastructure" / "scripts"

    @staticmethod
    def _exec_start(unit: Path) -> str | None:
        for line in unit.read_text(encoding="utf-8").splitlines():
            if line.startswith("ExecStart="):
                return line.split("=", 1)[1].split()[0]
        return None

    def test_every_unit_has_an_installer(self) -> None:
        installers = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted(self._SCRIPTS.glob("*.sh"))
        )
        units = sorted(self._SCRIPTS.glob("council-agent-*.service"))
        assert units, "no agent units found — has the layout changed?"

        for unit in units:
            target = self._exec_start(unit)
            assert target, f"{unit.name} has no ExecStart"
            assert target in installers, (
                f"{unit.name} runs {target}, which no script in "
                f"infrastructure/scripts/ installs. systemd will execute a path "
                "that a refresh may never write — the failure is silent."
            )

    def test_the_reaper_follows_the_privileged_script_convention(self) -> None:
        """/usr/local/sbin at 0750, like the boot guard, the rollback hook and the
        updater. The first draft used /usr/local/bin at 0755 — world-readable for
        no reason, and in a directory the rest of the family does not use."""
        lib = (self._SCRIPTS / "council-agent-reap-lib.sh").read_text(encoding="utf-8")
        assert "install -m 0750" in lib
        assert "/usr/local/sbin/council-agent-reap.sh" in lib


def _run_job3(
    tmp_path: Path, *, claude_home: Path, agent_user: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the reaper with only job 3 reachable."""
    return subprocess.run(  # noqa: S603
        ["bash", str(_SCRIPT)],  # noqa: S607
        env={
            "PATH": "/usr/bin:/bin",
            "COUNCIL_AGENT_WORK_DIR": str(tmp_path / "no-work-dir"),
            "SYSBOX_DIR": str(tmp_path / "no-sysbox"),
            "CLAUDE_HOME": str(claude_home),
            # Whose files these should be. Empty = use the built-in default, which
            # a test must never rely on (it would chown to a real system user).
            "AGENT_USER": agent_user or "",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
class TestAgentHomeOwnershipRepair:
    """The agent must be able to read its own credentials.

    2026-08-10, council-vm-laptop: `Generate Message` failed with
    `Not logged in · Please run /login` while the OAuth token was perfectly valid
    (expiring next morning, refresh token present). The file was simply
    `-rw------- root root`, and the service runs as `council-agent`:

        sudo -u council-agent cat ~/.claude/.credentials.json  →  Permission denied

    A task container's processes run as root inside, and `~/.claude` is bind-mounted
    RW so OAuth refresh can be seen live (that mount is load-bearing — see the
    single-file-vs-directory convention). So the container's root rewrote the host's
    credential file and locked the agent out of its own login. 2635 entries under
    `~/.claude` had drifted to root by the time it was noticed.

    The agent cannot fix this itself: chowning a root-owned file needs root, which
    is exactly this timer's remit — "do what the unprivileged agent cannot".
    """

    def _claude_home(self, tmp_path: Path) -> Path:
        home = tmp_path / ".claude"
        (home / "tasks").mkdir(parents=True)
        (home / ".credentials.json").write_text("{}")
        (home / "tasks" / "1.json").write_text("{}")
        return home

    def test_a_denied_chown_is_reported_and_not_fatal(self, tmp_path: Path) -> None:
        """Runs as an unprivileged test user, so the chown is refused — which is
        the fail-open path worth pinning.

        It must SAY so (a silent no-op here means the agent stays locked out of its
        own login with nothing in the journal) and it must not abort: the storage
        jobs after it still matter, and the next pass retries.

        The success path cannot be exercised without root; it was verified live on
        council-vm-laptop, where 2635 root-owned entries went to 0 and
        `sudo -u council-agent cat .credentials.json` started working.
        """
        home = self._claude_home(tmp_path)

        result = _run_job3(tmp_path, claude_home=home, agent_user="nobody")

        assert result.returncode == 0, result.stderr
        assert "could not restore ownership" in result.stderr

    def test_a_home_with_no_drift_says_nothing(self, tmp_path: Path) -> None:
        """Every pass runs this. A line per quarter-hour about files that are
        already correct is noise that hides the pass that mattered."""
        import getpass

        home = self._claude_home(tmp_path)

        result = _run_job3(
            tmp_path, claude_home=home, agent_user=getpass.getuser(),
        )

        assert result.returncode == 0, result.stderr
        assert "ownership" not in result.stderr
        assert "restored" not in result.stdout

    def test_an_unknown_agent_user_is_refused_not_guessed(
        self, tmp_path: Path,
    ) -> None:
        """chown to a name that does not resolve would either fail per-file or,
        worse, hit a numeric id nobody owns."""
        home = self._claude_home(tmp_path)

        result = _run_job3(
            tmp_path, claude_home=home, agent_user="definitely-no-such-user-42",
        )

        assert result.returncode == 0, result.stderr
        assert "no such user" in result.stderr

    def test_a_missing_claude_home_is_not_an_error(self, tmp_path: Path) -> None:
        """A VM whose agent has never logged in must not log failures."""
        result = _run_job3(
            tmp_path, claude_home=tmp_path / "never-created", agent_user="nobody",
        )

        assert result.returncode == 0, result.stderr

    def test_it_never_leaves_the_agent_home(self, tmp_path: Path) -> None:
        """A symlink inside `~/.claude` points wherever the CONTAINER's root chose
        to point it. Following one would hand `chown` an arbitrary path — a
        privilege-escalation primitive handed to the very process we are repairing
        after. The target's ownership must be untouched.
        """
        home = self._claude_home(tmp_path)
        outsider = tmp_path / "outsider"
        outsider.write_text("do not touch me")
        before = outsider.stat().st_uid
        (home / "escape").symlink_to(outsider)

        _run_job3(tmp_path, claude_home=home, agent_user="nobody")

        assert outsider.stat().st_uid == before
        assert outsider.read_text() == "do not touch me"

    def test_the_repair_is_scoped_by_a_configurable_home(self) -> None:
        """The path is a variable, not a literal, so the test above can aim it at a
        tmp dir instead of a real ``/home/council-agent``."""
        text = _SCRIPT.read_text(encoding="utf-8")

        assert "CLAUDE_HOME" in text
        assert "AGENT_USER" in text

    def test_it_uses_no_dereference_chown(self) -> None:
        """Belt and braces on the symlink case: grep the actual flag, because the
        behaviour test above passes trivially when the script does nothing at all.
        """
        text = _SCRIPT.read_text(encoding="utf-8")

        assert "chown -h" in text
        assert "-xdev" in text
