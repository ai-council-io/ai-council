"""Unit tests for the T-VMU updater shell machinery (runtime lib + units), RN-D25.

A developer VM installs the host-runtime archive Council serves — the same tree
the Council host's local agent runs — instead of building a venv from PyPI. These
tests drive the shared lib against real archives built here: the manifest it
accepts, the download it verifies, the unpack, the smoke test with the runtime's
own interpreter, the atomic swap and the pruning. The whole road on a VM without
internet is the multipass run and the smoke leg.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "infrastructure" / "scripts"
_LIB = _SCRIPTS / "council-agent-venv-lib.sh"

_SHELL_SCRIPTS = [
    "council-agent-venv-lib.sh",
    "council-agent-update.sh",
    "council-agent-boot-guard.sh",
    "council-agent-rollback-if-unconfirmed.sh",
    "install-council-agent.sh",
]

_PACKAGES = ("council_agent", "ai_council_proto", "claude_bridge")

needs_zstd = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd is not installed")


def _run_lib(snippet: str, prefix: Path, state: Path, link: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a bash snippet with the lib sourced under tmp dirs."""
    runtime_link = link if link is not None else prefix.parent / "ai-council"
    script = (
        f"export INSTALL_PREFIX={prefix} CAV_STATE_BASE={state} CAV_PYTHON=python3 "
        f"CAV_RUNTIME_LINK={runtime_link}\n"
        f". {_LIB}\n{snippet}\n"
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)


def _runtime_archive(tmp_path: Path, *, packages: tuple[str, ...] = _PACKAGES, agent: bool = True) -> Path:
    """An archive shaped like host-runtime.tar.zst: opt/ai-council/{python,venv}.

    The shipped interpreter is the test's own Python, linked in; the venv carries
    stand-ins for the agent's packages, so the smoke test runs the real code path.
    """
    root = tmp_path / "build" / "opt" / "ai-council"
    py_bin = root / "python" / "cpython-3.11.0-linux-x86_64-gnu" / "bin"
    py_bin.mkdir(parents=True)
    (py_bin / "python3").symlink_to(sys.executable)
    site = root / "venv" / "lib" / "python3.11" / "site-packages"
    site.mkdir(parents=True)
    for package in packages:
        (site / package).mkdir()
        (site / package / "__init__.py").write_text("")
    (root / "venv" / "bin").mkdir()
    if agent:
        entry = root / "venv" / "bin" / "council-agent"
        entry.write_text("#!/bin/sh\n")
        entry.chmod(0o755)
    archive = tmp_path / "host-runtime.tar.zst"
    subprocess.run(
        ["tar", "--zstd", "-cf", str(archive), "-C", str(tmp_path / "build"), "opt/ai-council"],
        check=True,
    )
    shutil.rmtree(tmp_path / "build")
    return archive


@pytest.mark.parametrize("name", _SHELL_SCRIPTS)
def test_scripts_pass_bash_syntax(name: str) -> None:
    result = subprocess.run(
        ["bash", "-n", str(_SCRIPTS / name)], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_verify_sha256_match_and_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "f"
    target.write_text("hello")
    digest = hashlib.sha256(b"hello").hexdigest()
    out = _run_lib(
        f'cav_verify_sha256 {target} {digest}; echo "match=$?"; '
        f'cav_verify_sha256 {target} deadbeef; echo "mismatch=$?"',
        tmp_path, tmp_path,
    )
    assert "match=0" in out.stdout
    assert "mismatch=1" in out.stdout


class TestTheManifest:
    def test_names_the_bundle_then_the_runtime(self, tmp_path: Path) -> None:
        manifest = {
            "bundle_id": "babc123",
            "runtime": {
                "filename": "host-runtime.tar.zst", "sha256": "s1",
                "url": "/agent/host-runtime.tar.zst", "size": 3,
            },
        }
        mfile = tmp_path / "manifest.json"
        mfile.write_text(json.dumps(manifest))
        out = _run_lib(f"cav_parse_manifest < {mfile}", tmp_path, tmp_path)
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines() == [
            "babc123",
            "runtime\thost-runtime.tar.zst\ts1\t/agent/host-runtime.tar.zst",
        ]

    def test_without_a_runtime_is_refused_in_words(self, tmp_path: Path) -> None:
        """An older Council serves wheels and constraints for PyPI: a VM must stop and say
        why, not install half a toolkit."""
        manifest = {
            "bundle_id": "bold",
            "wheels": [{"role": "proto", "filename": "p.whl", "sha256": "s", "url": "/agent/p.whl"}],
        }
        mfile = tmp_path / "manifest.json"
        mfile.write_text(json.dumps(manifest))
        out = _run_lib(f"cav_parse_manifest < {mfile}", tmp_path, tmp_path)
        assert out.returncode != 0
        assert out.stdout == ""
        assert "names no agent runtime" in out.stderr


class TestTheDownload:
    def _serve(self, tmp_path: Path, body: bytes) -> str:
        agent = tmp_path / "served" / "agent"
        agent.mkdir(parents=True)
        (agent / "host-runtime.tar.zst").write_bytes(body)
        return f"file://{tmp_path / 'served'}"

    def test_a_verified_runtime_is_kept(self, tmp_path: Path) -> None:
        base = self._serve(tmp_path, b"runtime")
        sha = hashlib.sha256(b"runtime").hexdigest()
        dest = tmp_path / "got"
        out = _run_lib(
            f'cav_fetch_piece {base} host-runtime.tar.zst {sha} /agent/host-runtime.tar.zst {dest}; '
            'echo "rc=$?"',
            tmp_path, tmp_path,
        )
        assert "rc=0" in out.stdout, out.stderr
        assert dest.read_bytes() == b"runtime"

    def test_a_runtime_whose_sha256_differs_is_refused(self, tmp_path: Path) -> None:
        base = self._serve(tmp_path, b"tampered")
        sha = hashlib.sha256(b"runtime").hexdigest()
        out = _run_lib(
            f'cav_fetch_piece {base} host-runtime.tar.zst {sha} /agent/host-runtime.tar.zst '
            f'{tmp_path / "got"}; echo "rc=$?"',
            tmp_path, tmp_path,
        )
        assert "rc=1" in out.stdout
        assert "INTEGRITY FAILURE" in out.stderr

    @pytest.mark.parametrize(
        ("filename", "url"),
        [("../x", "/agent/x"), ("host-runtime.tar.zst", "https://example.com/x")],
        ids=["a-path-in-the-name", "a-url-outside-council"],
    )
    def test_a_manifest_pointing_elsewhere_is_not_followed(
        self, tmp_path: Path, filename: str, url: str,
    ) -> None:
        out = _run_lib(
            f'cav_fetch_piece file:///nonexistent {filename} 00 {url} {tmp_path / "got"}; echo "rc=$?"',
            tmp_path, tmp_path,
        )
        assert "rc=1" in out.stdout
        assert "refusing manifest" in out.stderr
        assert not (tmp_path / "got").exists()


@needs_zstd
class TestUnpackSmokeAndSwap:
    def test_the_runtime_unpacks_beside_the_live_one_with_its_bundle_id(self, tmp_path: Path) -> None:
        prefix = tmp_path / "opt"
        archive = _runtime_archive(tmp_path)
        out = _run_lib(f"cav_unpack_runtime bnew {archive}", prefix, tmp_path)
        assert out.returncode == 0, out.stderr
        runtime = prefix / "runtimes" / "bundle-bnew"
        assert (runtime / "venv" / "bin" / "council-agent").is_file()
        assert (runtime / "venv" / "BUNDLE_ID").read_text() == "bnew\n"
        assert not (prefix / "current").exists(), "unpacking must not make the runtime live"

    def test_an_archive_without_the_agent_is_refused(self, tmp_path: Path) -> None:
        prefix = tmp_path / "opt"
        archive = _runtime_archive(tmp_path, agent=False)
        out = _run_lib(f"cav_unpack_runtime bnew {archive}", prefix, tmp_path)
        assert out.returncode != 0
        assert "not an agent runtime" in out.stderr
        assert not (prefix / "runtimes" / "bundle-bnew").exists()

    def test_the_smoke_test_runs_the_runtimes_own_python(self, tmp_path: Path) -> None:
        prefix = tmp_path / "opt"
        archive = _runtime_archive(tmp_path)
        out = _run_lib(f"cav_unpack_runtime bok {archive} && cav_smoke_runtime bok", prefix, tmp_path)
        assert out.returncode == 0, out.stderr

    def test_a_runtime_that_cannot_import_the_agent_fails_the_smoke_with_the_traceback(
        self, tmp_path: Path,
    ) -> None:
        prefix = tmp_path / "opt"
        archive = _runtime_archive(tmp_path, packages=("council_agent", "ai_council_proto"))
        out = _run_lib(f"cav_unpack_runtime bbad {archive} && cav_smoke_runtime bbad", prefix, tmp_path)
        assert out.returncode != 0
        assert "claude_bridge" in out.stderr

    def test_make_current_points_both_links_and_reads_the_bundle_id(self, tmp_path: Path) -> None:
        prefix = tmp_path / "opt"
        link = tmp_path / "ai-council"
        archive = _runtime_archive(tmp_path)
        out = _run_lib(
            f'cav_unpack_runtime bxyz {archive} && cav_make_current bxyz && '
            'echo "cur=$(cav_current_bundle_id)"',
            prefix, tmp_path, link,
        )
        assert "cur=bxyz" in out.stdout, out.stderr
        assert (prefix / "current").resolve() == (prefix / "runtimes" / "bundle-bxyz").resolve()
        # The path the venv was built for leads to the live runtime.
        assert os.readlink(link) == str(prefix / "current")
        assert (link / "venv" / "BUNDLE_ID").read_text() == "bxyz\n"

    def test_a_real_directory_at_the_runtime_path_is_never_replaced(self, tmp_path: Path) -> None:
        """A Council host keeps its own runtime at /opt/ai-council: the VM agent's installer
        must refuse rather than swap that tree for a link."""
        prefix = tmp_path / "opt"
        link = tmp_path / "ai-council"
        (link / "venv").mkdir(parents=True)
        (link / "venv" / "marker").write_text("council host")
        archive = _runtime_archive(tmp_path)
        out = _run_lib(f"cav_unpack_runtime bxyz {archive} && cav_make_current bxyz", prefix, tmp_path, link)
        assert out.returncode != 0
        assert "real directory" in out.stderr
        assert not link.is_symlink()
        assert (link / "venv" / "marker").read_text() == "council host"


def test_prune_keeps_current_and_previous_and_drops_the_pypi_layout(tmp_path: Path) -> None:
    prefix = tmp_path / "opt"
    state = tmp_path / "state"
    (state / "update").mkdir(parents=True)
    for bid in ("bcur", "bprev", "bold"):
        (prefix / "runtimes" / f"bundle-{bid}" / "venv").mkdir(parents=True)
    # What the layout before RN-D25 left behind.
    (prefix / "venvs" / "bundle-bwheels").mkdir(parents=True)
    (prefix / ".venv").symlink_to(prefix / "venvs" / "bundle-bwheels")
    _run_lib("cav_make_current bcur", prefix, state)
    (state / "update" / "previous").write_text(str(prefix / "runtimes" / "bundle-bprev") + "\n")

    _run_lib("cav_prune_runtimes", prefix, state)

    assert (prefix / "runtimes" / "bundle-bcur").exists()
    assert (prefix / "runtimes" / "bundle-bprev").exists()
    assert not (prefix / "runtimes" / "bundle-bold").exists()
    assert not (prefix / "venvs").exists()
    assert not (prefix / ".venv").is_symlink()


def test_write_result_emits_status_schema(tmp_path: Path) -> None:
    state = tmp_path / "state"
    out = _run_lib(
        'cav_write_result rolled_back "boom" bnew1; cat "${CAV_RESULT_FILE}"', tmp_path, state,
    )
    payload = json.loads(out.stdout.strip().splitlines()[-1])
    assert payload == {"status": "rolled_back", "error": "boom", "bundle_id": "bnew1"}


def test_exit_code_and_auth_reject(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "health").mkdir(parents=True)
    # Auth rejection (code 3) newer than the threshold → auth_reject true.
    (state / "health" / "last_exit.json").write_text(
        json.dumps({"code": 3, "at_unix_nanos": 1700000000000000005}),
    )
    out = _run_lib(
        'echo "code=$(cav_exit_code)"; '
        'cav_exit_is_auth_reject 1700000000000000000; echo "fresh=$?"; '
        'cav_exit_is_auth_reject 1700000000000000010; echo "stale=$?"',
        tmp_path, state,
    )
    assert "code=3" in out.stdout
    assert "fresh=0" in out.stdout   # fresh auth exit → rollback suppressed
    assert "stale=1" in out.stdout   # older than threshold → not counted


def test_code1_crash_is_not_auth_reject(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "health").mkdir(parents=True)
    (state / "health" / "last_exit.json").write_text(
        json.dumps({"code": 1, "at_unix_nanos": 1700000000000000005}),
    )
    out = _run_lib('cav_exit_is_auth_reject 1700000000000000000; echo "rc=$?"', tmp_path, state)
    assert "rc=1" in out.stdout   # a genuine code crash IS a bundle fault


def test_the_updater_has_time_to_download_a_runtime() -> None:
    """The unit's budget is the outer cap: it must outlast the lib's download bound, or
    systemd kills a slow but healthy download and the hook reports a rollback."""
    text = (_SCRIPTS / "council-agent-update.service").read_text()
    budget = int(text.split("TimeoutStartSec=")[1].split()[0])
    lib = _LIB.read_text()
    download = int(lib.split('CAV_DOWNLOAD_SECONDS="${CAV_DOWNLOAD_SECONDS:-')[1].split("}")[0])
    assert budget > download + 300  # the download, the unpack and the health gate
    assert "StartLimitBurst=" in text


def test_install_unit_prevents_restart_on_auth_config_exit() -> None:
    text = (_SCRIPTS / "install-council-agent.sh").read_text()
    assert "RestartPreventExitStatus=2 3" in text


def test_rollback_hook_removes_request_on_every_exit() -> None:
    text = (_SCRIPTS / "council-agent-rollback-if-unconfirmed.sh").read_text()
    # A trap guarantees the trigger file is cleared on EVERY exit path, so a
    # killed updater can't leave it behind and re-fire the .path unit.
    assert "trap 'rm -f \"${CAV_REQUEST_FILE}\"' EXIT" in text


def test_update_path_unit_watches_request_file() -> None:
    text = (_SCRIPTS / "council-agent-update.path").read_text()
    assert "PathExists=/var/lib/council-agent/update/request.json" in text
    assert "Unit=council-agent-update.service" in text


def test_update_service_is_root_oneshot_with_rollback_hook() -> None:
    text = (_SCRIPTS / "council-agent-update.service").read_text()
    assert "Type=oneshot" in text
    assert "User=root" in text
    assert "ExecStart=/usr/local/sbin/council-agent-update.sh" in text
    assert "ExecStopPost=/usr/local/sbin/council-agent-rollback-if-unconfirmed.sh" in text


def test_install_script_arms_update_path_and_boot_guard() -> None:
    text = (_SCRIPTS / "install-council-agent.sh").read_text()
    assert "systemctl enable --now council-agent-update.path" in text
    assert "ExecStartPre=+/usr/local/sbin/council-agent-boot-guard.sh" in text
    # The runtime is staged by the lib, which checks every piece before it is used.
    assert "cav_stage_runtime" in text


@pytest.mark.parametrize(
    "script", ["council-agent-boot-guard.sh", "council-agent-rollback-if-unconfirmed.sh"],
)
def test_the_hooks_swap_through_the_lib(script: str) -> None:
    """A rollback that relinks ``current`` by hand would leave /opt/ai-council or the
    refusal of a real directory to whoever remembered them."""
    text = (_SCRIPTS / script).read_text()
    assert "cav_point_current_at" in text
    assert "CAV_DOTVENV" not in text


class TestAVerdictWithoutASwapReachesCouncil:
    """The agent reads the updater's result.json once, at start, and echoes it in its
    AgentHello (council_agent/client.py); the update workflow waits for that echo. A
    verdict the updater reaches WITHOUT swapping — a runtime whose sha256 does not
    match, a manifest it refuses, a VM already on the bundle — therefore reached
    Council only if the agent restarted. It did not: the workflow waited out its
    10-minute deadline and said "may have rolled back — check the VM" for an update
    that was refused and changed nothing (live multipass run, 2026-10-31).

    Driven here: the real council-agent-update.sh, a manifest from the real emitter,
    Council's origin as files, and a systemctl that records what it was asked."""

    _UPDATER = _SCRIPTS / "council-agent-update.sh"
    _EMITTER = _SCRIPTS.parents[1] / "scripts" / "_emit_agent_manifest.py"

    def _council(self, tmp_path: Path) -> tuple[str, str]:
        agent = tmp_path / "served" / "agent"
        agent.mkdir(parents=True)
        (agent / "host-runtime.tar.zst").write_bytes(b"the runtime Council built")
        (agent / "council-agent-update.sh").write_text("#!/bin/sh\n")
        subprocess.run(
            [sys.executable, str(self._EMITTER), "--artifact-dir", str(agent),
             "--repo-root", str(_SCRIPTS.parents[1])],
            check=True, capture_output=True,
        )
        bundle = json.loads((agent / "manifest.json").read_text())["bundle_id"]
        return f"file://{tmp_path / 'served'}", bundle

    def _run(self, tmp_path: Path, base: str, *, current_bundle: str = "") -> tuple[dict, str]:
        prefix, state = tmp_path / "prefix", tmp_path / "state"
        if current_bundle:
            live = prefix / "runtimes" / f"bundle-{current_bundle}" / "venv"
            live.mkdir(parents=True)
            (live / "BUNDLE_ID").write_text(current_bundle + "\n")
            (prefix / "current").symlink_to(live.parent)
        (state / "update").mkdir(parents=True)
        (state / "update" / "request.json").write_text("{}")
        env_file = tmp_path / "update.env"
        env_file.write_text(f"COUNCIL_BASE_URL={base}\n")
        bindir = tmp_path / "bin"
        bindir.mkdir()
        calls = tmp_path / "systemctl.calls"
        (bindir / "systemctl").write_text(f'#!/bin/sh\necho "$*" >> {calls}\n')
        (bindir / "systemctl").chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "VENV_LIB": str(_LIB), "UPDATE_ENV": str(env_file), "INSTALL_PREFIX": str(prefix),
            "CAV_STATE_BASE": str(state), "CAV_RUNTIME_LINK": str(tmp_path / "ai-council"),
            "CAV_PYTHON": "python3",
        }
        proc = subprocess.run(
            ["bash", str(self._UPDATER)], env=env, capture_output=True, text=True, check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert not (state / "update" / "request.json").exists(), "the request must not re-fire"
        result = json.loads((state / "update" / "result.json").read_text())
        return result, calls.read_text() if calls.exists() else ""

    def test_a_runtime_that_fails_its_sha256_is_reported(self, tmp_path: Path) -> None:
        base, bundle = self._council(tmp_path)
        (tmp_path / "served" / "agent" / "host-runtime.tar.zst").write_bytes(b"tampered")
        result, calls = self._run(tmp_path, base, current_bundle="bold")
        assert result["status"] == "failed"
        assert "sha256" in result["error"]
        assert result["bundle_id"] == bundle
        assert "restart council-agent" in calls, (
            "the agent was not restarted, so it never reads this verdict and Council "
            "waits out its deadline"
        )

    def test_a_manifest_without_a_runtime_is_reported(self, tmp_path: Path) -> None:
        """A Council older than RN-D25 serves wheels: its manifest names no runtime."""
        base, _ = self._council(tmp_path)
        manifest = tmp_path / "served" / "agent" / "manifest.json"
        older = json.loads(manifest.read_text())
        del older["runtime"]
        manifest.write_text(json.dumps(older))
        result, calls = self._run(tmp_path, base, current_bundle="bold")
        assert result["status"] == "failed"
        assert result["error"].startswith("manifest refused: manifest names no agent runtime")
        assert "restart council-agent" in calls

    def test_a_vm_already_on_the_bundle_says_so(self, tmp_path: Path) -> None:
        base, bundle = self._council(tmp_path)
        result, calls = self._run(tmp_path, base, current_bundle=bundle)
        assert result["status"] == "noop"
        assert "restart council-agent" in calls


@needs_zstd
def test_a_rollback_s_verdict_is_on_disk_before_the_restart_that_reports_it(tmp_path: Path) -> None:
    """The rolled-back agent reads result.json when it connects; a verdict written after
    its restart reaches Council only by luck. Driven: a runtime that unpacks and passes
    the smoke test, an agent that never opens a stream (no liveness marker), a one-second
    health gate — the updater swaps, times out, rolls back. The recording systemctl keeps
    what result.json said at each restart."""
    archive = _runtime_archive(tmp_path)
    agent = tmp_path / "served" / "agent"
    agent.mkdir(parents=True)
    shutil.move(str(archive), agent / "host-runtime.tar.zst")
    emitter = _SCRIPTS.parents[1] / "scripts" / "_emit_agent_manifest.py"
    subprocess.run(
        [sys.executable, str(emitter), "--artifact-dir", str(agent), "--repo-root", str(_SCRIPTS.parents[1])],
        check=True, capture_output=True,
    )
    bundle = json.loads((agent / "manifest.json").read_text())["bundle_id"]

    prefix, state = tmp_path / "prefix", tmp_path / "state"
    live = prefix / "runtimes" / "bundle-bold" / "venv"
    live.mkdir(parents=True)
    (live / "BUNDLE_ID").write_text("bold\n")
    (prefix / "current").symlink_to(live.parent)
    (state / "update").mkdir(parents=True)
    (state / "update" / "request.json").write_text("{}")
    env_file = tmp_path / "update.env"
    env_file.write_text(f"COUNCIL_BASE_URL=file://{tmp_path / 'served'}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    seen = tmp_path / "restarts"
    result = state / "update" / "result.json"
    (bindir / "systemctl").write_text(
        "#!/bin/sh\n"
        f'[ "$1" = restart ] && {{ echo "restart: $(cat {result} 2>/dev/null)" >> {seen}; }}\n'
        "exit 0\n",
    )
    (bindir / "systemctl").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "VENV_LIB": str(_LIB), "UPDATE_ENV": str(env_file), "INSTALL_PREFIX": str(prefix),
        "CAV_STATE_BASE": str(state), "CAV_RUNTIME_LINK": str(tmp_path / "ai-council"),
        "CAV_PYTHON": "python3", "HEALTH_GATE_SECONDS": "1",
    }
    proc = subprocess.run(
        ["bash", str(_SCRIPTS / "council-agent-update.sh")],
        env=env, capture_output=True, text=True, check=False, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    restarts = seen.read_text().splitlines()
    assert len(restarts) == 2, restarts  # onto the new runtime, then back
    body = restarts[1].removeprefix("restart: ")
    assert body, "the rolled-back agent was restarted before its verdict was on disk"
    rolled = json.loads(body)
    assert rolled["status"] == "rolled_back", restarts
    assert rolled["bundle_id"] == bundle
    assert (prefix / "current").resolve() == live.parent.resolve()


def test_the_stop_hook_s_rollback_verdict_is_on_disk_before_its_restart(tmp_path: Path) -> None:
    """The same duty for the hook that reverts after an updater that died mid-run: the
    agent it restarts must find the verdict when it connects."""
    prefix, state = tmp_path / "prefix", tmp_path / "state"
    old = prefix / "runtimes" / "bundle-bold" / "venv"
    new = prefix / "runtimes" / "bundle-bnew" / "venv"
    for venv, bundle in ((old, "bold"), (new, "bnew")):
        venv.mkdir(parents=True)
        (venv / "BUNDLE_ID").write_text(bundle + "\n")
    (prefix / "current").symlink_to(new.parent)
    (state / "update").mkdir(parents=True)
    (state / "update" / "previous").write_text(f"{old.parent}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    seen = tmp_path / "restarts"
    result = state / "update" / "result.json"
    (bindir / "systemctl").write_text(
        "#!/bin/sh\n"
        '[ "$1" = is-active ] && exit 3\n'
        f'[ "$1" = restart ] && {{ echo "restart: $(cat {result} 2>/dev/null)" >> {seen}; }}\n'
        "exit 0\n",
    )
    (bindir / "systemctl").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "VENV_LIB": str(_LIB), "INSTALL_PREFIX": str(prefix), "CAV_STATE_BASE": str(state),
        "CAV_RUNTIME_LINK": str(tmp_path / "ai-council"), "CAV_PYTHON": "python3",
        "SERVICE_RESULT": "exit-code", "EXIT_STATUS": "1", "GRACE_SECONDS": "1",
    }
    proc = subprocess.run(
        ["bash", str(_SCRIPTS / "council-agent-rollback-if-unconfirmed.sh")],
        env=env, capture_output=True, text=True, check=False, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    body = seen.read_text().strip().removeprefix("restart:").strip()
    assert body, "the agent was restarted before the rollback verdict was on disk"
    assert json.loads(body)["status"] == "rolled_back"
    assert (prefix / "current").resolve() == old.parent.resolve()
