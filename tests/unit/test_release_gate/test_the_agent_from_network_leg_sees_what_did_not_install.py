"""Leg 17l judges a VM that installs the agent from the network, and goes red where the road breaks.

The leg (`scripts/internal/agent-from-network-leg.sh`) is run here whole, offline: docker is a stub
that records what it was asked, the API is a stub that enrols a machine and reports it seen or not,
and the VM's installer is a stand-in that does what the real one does with the served pieces before
it builds anything — it checks the recipe against the manifest's digest and refuses a Node pin that
does not match the tree's, naming the address, as the recipe's `fetch` does. The origin the leg
serves is made of real pieces: the tree's recipe packed by the real `write_recipe_tarball`, the
tree's root-side scripts, and the manifest emitted by the real `_emit_agent_manifest.py`; the
`recipe` knob runs for real over them.

Mutations that turn these red: drop the manifest-source check (an archive origin would be judged),
judge `installed` on the exit code alone (a wrong bundle passes), judge `agent-online` when the
install failed, skip the cleanup, or let the knob leave the manifest unchanged.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-from-network-leg.sh"
RECIPE = REPO / "infrastructure" / "agent-runtime-recipe"

_STUB_INSTALL = r'''
import hashlib, io, json, os, sys, tarfile
agent, tree_pins, out = sys.argv[1], sys.argv[2], sys.argv[3]
m = json.load(open(os.path.join(agent, "manifest.json")))
recipe = m["from_network"]["recipe"]
data = open(os.path.join(agent, "agent-runtime-recipe.tar.gz"), "rb").read()
if hashlib.sha256(data).hexdigest() != recipe["sha256"]:
    print("refused: the recipe does not match the manifest's sha256"); sys.exit(30)
with tarfile.open(fileobj=io.BytesIO(data)) as tar:
    served = tar.extractfile("agent-runtime-recipe/pins.sh").read().decode()
pin = lambda text: next(l for l in text.splitlines() if l.startswith("NODE_SHA256="))
if pin(served) != pin(open(tree_pins).read()):
    print("recipe: https://nodejs.org/dist/node.tar.xz does not match the pinned sha256 (NODE_SHA256)")
    sys.exit(40)
open(out, "w").write(os.environ.get("STUB_INSTALLED", m["bundle_id"]) + "\n")
sys.exit(int(os.environ.get("STUB_RC", "0")))
'''


def _pieces(where: Path, *, archive: bool = False) -> Path:
    """What an open build's agent-files stage serves, made of the tree's real recipe and scripts."""
    spec = importlib.util.spec_from_file_location(
        "_stage_agent_network_source", REPO / "scripts" / "_stage_agent_network_source.py")
    assert spec is not None and spec.loader is not None
    stager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stager)
    write_recipe_tarball = stager.write_recipe_tarball
    where.mkdir(parents=True)
    for script in (REPO / "infrastructure" / "scripts").glob("council-agent-*"):
        shutil.copy(script, where / script.name)
    (where / "council_agent-0.1.0-py3-none-any.whl").write_bytes(b"wheel")
    (where / "agent-requirements.txt").write_text("grpclib==0.4.7 --hash=sha256:00\n")
    write_recipe_tarball(RECIPE, where / "agent-runtime-recipe.tar.gz")
    if archive:
        (where / "host-runtime.tar.zst").write_bytes(b"archive")
    subprocess.run(  # noqa: S603 — fixed argv
        [sys.executable, str(REPO / "scripts" / "_emit_agent_manifest.py"), "--artifact-dir", str(where),
         "--repo-root", str(REPO)], check=True, capture_output=True,
    )
    return where


def _run(tmp_path: Path, *, archive: bool = False, **env: str) -> tuple[str, int, list[str]]:
    """Run the whole leg; returns its output, its FAIL count and the docker and API calls it made."""
    pieces = _pieces(tmp_path / "pieces", archive=archive)
    calls = tmp_path / "calls.txt"
    stub = tmp_path / "stub_install.py"
    stub.write_text(_STUB_INSTALL)
    seen = env.pop("SEEN", "1700000000")
    vms = {"vms": [{"id": "vm-1", "last_seen_at": int(seen)}]}
    (tmp_path / "vms.json").write_text(json.dumps(vms))
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN $1 — $2"; }}
        PASS=0; FAIL=0; ERRORS=""
        BASE="http://api.invalid"; SCRIPT_DIR="{REPO / 'scripts' / 'internal'}"
        smoke_curl() {{
          echo "curl $*" >> "{calls}"
          case "$*" in
            *"-X POST"*) echo '{{"vm": {{"id": "vm-1"}}, "token": "vm-token"}}' ;;
            *"-X DELETE"*) echo 200 ;;
            *) cat "{tmp_path / 'vms.json'}" ;;
          esac
        }}
        smoke_note_reclaim() {{ echo "reclaimed $1 $2" >> "{calls}"; }}
        source {LEG}
        docker() {{
          echo "docker $*" >> "{calls}"
          case "$1" in
            ps) echo "stand-agent-gateway-1" ;;
            inspect) echo "standnet " ;;
          esac
          return 0
        }}
        _na_stage_origin() {{
          mkdir -p "$1/agent" && cp -a "{pieces}/." "$1/agent/" \\
            && cp "$2/infrastructure/scripts/install-council-agent.sh" "$1/install-council-agent.sh"
        }}
        _na_install() {{
          local rc=0
          python3 "{stub}" "$1/../served/agent" "{RECIPE / 'pins.sh'}" "$1/installed.txt" \\
            > "$1/install.log" 2>&1 || rc=$?
          echo "$rc" > "$1/install.rc"
          echo "install" >> "{calls}"
        }}
        SMOKE_AGENT_FROM_NETWORK_ONLINE_S=0
        agent_from_network_leg
        echo "fail-count=$FAIL pass-count=$PASS"
    """), encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SMOKE_", "AI_COUNCIL_", "STUB_"))}
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=120, check=False, env={**clean, **env},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = " ".join(proc.stdout.split())
    failed = int(out.rsplit("fail-count=", 1)[1].split()[0])
    made = calls.read_text().splitlines() if calls.exists() else []
    return out, failed, made


def test_the_installer_runs_as_the_enrol_vm_one_liner_runs_it(tmp_path: Path) -> None:
    """The one-liner is `sudo bash -c "… bash -c \\"$(curl …)\\""` typed by an ordinary user, so the
    installer and the recipe under it see SUDO_USER. Run as root without sudo, the leg was green while
    every real VM stopped at claude.ai's installer (2026-12-01, a clean multipass VM)."""
    argv_file = tmp_path / "argv"
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        SCRIPT_DIR="{REPO / 'scripts' / 'internal'}"
        source {LEG}
        docker() {{ [ -e "{argv_file}" ] || printf '%s\\0' "$@" > "{argv_file}"; }}
        _na_install "{tmp_path}" vm-container vm-token
    """), encoding="utf-8")
    subprocess.run(["bash", str(driver)], capture_output=True, text=True, timeout=30, check=True)  # noqa: S603

    argv = argv_file.read_text().split("\0")[:-1]
    assert argv[:2] == ["exec", "-u"], argv
    assert argv[2] not in ("root", "0"), f"the installer ran as {argv[2]}"
    script = argv[-1]
    assert "sudo bash -c" in script, script
    assert script.index("sudo bash -c") < script.index("curl -fsSL http://gate/install-council-agent.sh"), (
        "the installer must be fetched by the shell sudo started, as the one-liner does")


def _cleaned_up(calls: list[str]) -> bool:
    return (any(c.startswith("docker rm -f smoke-netagent-vm-") for c in calls)
            and any(c.startswith("docker rm -f smoke-netagent-gate-") for c in calls)
            and any(c.startswith("docker network rm smoke-netagent-") for c in calls)
            and any("-X DELETE" in c and "vm-1" in c for c in calls))


def test_a_vm_that_installs_and_comes_online_passes_both(tmp_path: Path) -> None:
    out, failed, calls = _run(tmp_path)

    assert "PASS netagent[installed]" in out, out
    assert "PASS netagent[agent-online]" in out, out
    assert failed == 0, out
    assert _cleaned_up(calls), calls


def test_an_installer_that_fails_reddens_installed_and_leaves_online_unjudged(tmp_path: Path) -> None:
    out, failed, calls = _run(tmp_path, STUB_RC="40")

    assert "FAIL netagent[installed]" in out, out
    assert "exited 40" in out, out
    assert "netagent[agent-online] was NOT judged" in out, out
    assert "PASS netagent[agent-online]" not in out, "a machine never installed was judged online"
    assert failed == 1, out
    assert _cleaned_up(calls), calls


def test_an_installer_that_exits_0_with_another_bundle_current_is_not_installed(tmp_path: Path) -> None:
    out, failed, _ = _run(tmp_path, STUB_INSTALLED="b0123456789ab")

    assert "FAIL netagent[installed]" in out, out
    assert "not the served bundle" in out, out
    assert failed == 1, out


def test_an_agent_council_never_saw_reddens_online(tmp_path: Path) -> None:
    out, failed, calls = _run(tmp_path, SEEN="0")

    assert "PASS netagent[installed]" in out, out
    assert "FAIL netagent[agent-online]" in out, out
    assert "was never seen" in out, out
    assert failed == 1, out
    assert _cleaned_up(calls), calls


def test_the_broken_recipe_reddens_installed_with_the_address_named(tmp_path: Path) -> None:
    """The knob changes what is served, the manifest follows it, and the install refuses by name."""
    out, failed, _ = _run(tmp_path, SMOKE_AGENT_FROM_NETWORK_BREAK="recipe")

    assert "FAIL netagent[installed]" in out, out
    assert "nodejs.org" in out and "NODE_SHA256" in out, out
    assert failed == 1, out


def test_an_origin_that_serves_the_archive_is_a_fail_before_any_machine(tmp_path: Path) -> None:
    """Control on the instrument: an origin whose manifest names the archive would check the other
    road, so the leg refuses it before it enrols anything."""
    out, failed, calls = _run(tmp_path, archive=True)

    assert "names no network source" in out, out
    assert failed == 1, out
    assert not any("-X POST" in c for c in calls), calls
    assert not any(c == "install" for c in calls), calls


def test_the_switch_skips_the_leg_and_touches_nothing(tmp_path: Path) -> None:
    out, failed, calls = _run(tmp_path, SMOKE_AGENT_FROM_NETWORK_LEG="0")

    assert "SKIP agent-from-network leg" in out, out
    assert failed == 0, out
    assert calls == [], calls
