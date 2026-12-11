"""A VM builds the agent runtime from the network when Council serves no archive (OC-7.3).

The owner's decision of 2026-12-01: one installer and one updater for both builds. A
Council that serves the host-runtime archive hands the VM everything; one that does not
(the open build) serves the agent's wheels, its hashed third-party requirements and the
runtime recipe, and the VM builds the same layout itself — Python, uv, the vendor CLIs and
the browser from the network.

Driven here: the real runtime lib and the real updater, a manifest from the real emitter
over pieces laid out by the real stager's tarball writer, the host's real ``uv`` installing
real (small) wheels offline. Only the recipe is a stand-in — it lays out what the real one
downloads — because the real one needs the internet; its own test runs it on stubs. What a
real VM does with the real recipe is the smoke leg's and the clean VM's to show.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS = _ROOT / "infrastructure" / "scripts"
_LIB = _SCRIPTS / "council-agent-venv-lib.sh"
_UPDATER = _SCRIPTS / "council-agent-update.sh"
_RECIPE = _ROOT / "infrastructure" / "agent-runtime-recipe" / "recipe.sh"

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheel(path: Path, name: str, packages: tuple[str, ...], script: str = "") -> None:
    files = {f"{p}/__init__.py": b"def main():\n    return 0\n" for p in packages}
    info = f"{name}-1.0.dist-info"
    files[f"{info}/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n".encode()
    files[f"{info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if script:
        files[f"{info}/entry_points.txt"] = f"[console_scripts]\n{script}\n".encode()
    record = [
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b'=').decode()},{len(b)}"
        for n, b in files.items()
    ]
    files[f"{info}/RECORD"] = ("\n".join([*record, f"{info}/RECORD,,"]) + "\n").encode()
    with zipfile.ZipFile(path, "w") as archive:
        for n, b in files.items():
            archive.writestr(n, b)


def _real_steps() -> list[str]:
    out = subprocess.run(["bash", str(_RECIPE), "--steps"], capture_output=True, text=True, check=True)
    return out.stdout.split()


# Lays out what the real recipe downloads: uv (the host's), a Python (the test's), node
# (a stub that records its arguments) and the Playwright the browser libraries come from.
_FAKE_RECIPE = """#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == --steps ]]; then printf '%s\\n' STEPS; exit 0; fi
if [[ "${1:-}" == --host-tools ]]; then printf '%s\\n' "${FAKE_HOST_TOOLS:-sh dash}"; exit 0; fi
echo "$*" >> "$FAKE_RECIPE_LOG"
root="$1"
mkdir -p "$root/bin" "$root/python/cpython-3.11.0-linux-x86_64-gnu/bin" "$root/node/bin" \\
    "$root/tools/node_modules/playwright-core"
ln -s "$FAKE_UV" "$root/bin/uv"
ln -s "$FAKE_PYTHON" "$root/python/cpython-3.11.0-linux-x86_64-gnu/bin/python3"
printf '#!/bin/sh\\necho "$*" >> "$FAKE_NODE_LOG"\\nexit "${FAKE_NODE_RC:-0}"\\n' > "$root/node/bin/node"
chmod 755 "$root/node/bin/node"
touch "$root/tools/node_modules/playwright-core/cli.js"
# Late, as the real one fails on a late step: what came before is on disk.
if [[ -n "${FAKE_RECIPE_FAIL:-}" ]]; then
    echo "agent-runtime recipe: could not download https://cdn.playwright.dev/x" >&2; exit 1
fi
"""


class _Council:
    """Council's /agent/ as files: the network pieces and a manifest from the real emitter."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.agent = tmp_path / "served" / "agent"
        self.agent.mkdir(parents=True)
        self.base = f"file://{tmp_path / 'served'}"
        links = tmp_path / "links"
        links.mkdir()
        _wheel(links / "agentdep-1.0-py3-none-any.whl", "agentdep", ("agentdep",))
        self.dep_sha = hashlib.sha256((links / "agentdep-1.0-py3-none-any.whl").read_bytes()).hexdigest()
        self.links = links
        _wheel(self.agent / "ai_council_proto-1.0-py3-none-any.whl", "ai_council_proto", ("ai_council_proto",))
        _wheel(self.agent / "claude_bridge-1.0-py3-none-any.whl", "claude_bridge", ("claude_bridge",))
        _wheel(
            self.agent / "council_agent-1.0-py3-none-any.whl", "council_agent", ("council_agent",),
            "council-agent = council_agent:main",
        )
        self.requirements(f"agentdep==1.0 \\\n    --hash=sha256:{self.dep_sha}\n")
        recipe_dir = tmp_path / "recipe-src"
        recipe_dir.mkdir()
        (recipe_dir / "recipe.sh").write_text(_FAKE_RECIPE.replace("STEPS", " ".join(_real_steps())))
        (recipe_dir / "recipe.sh").chmod(0o755)
        stager = _load(_ROOT / "scripts" / "_stage_agent_network_source.py", "_stage_agent_network_source")
        stager.write_recipe_tarball(recipe_dir, self.agent / stager.RECIPE_NAME)
        (self.agent / "council-agent-update.sh").write_text("#!/bin/sh\n")

    def requirements(self, text: str) -> None:
        (self.agent / "agent-requirements.txt").write_text(text)

    def emit(self) -> dict:
        subprocess.run(
            [sys.executable, str(_ROOT / "scripts" / "_emit_agent_manifest.py"),
             "--artifact-dir", str(self.agent), "--repo-root", str(_ROOT)],
            check=True, capture_output=True,
        )
        return json.loads((self.agent / "manifest.json").read_text())

    def env(self) -> dict[str, str]:
        logs = self.tmp / "logs"
        logs.mkdir(exist_ok=True)
        return {
            **os.environ,
            "FAKE_RECIPE_LOG": str(logs / "recipe"), "FAKE_NODE_LOG": str(logs / "node"),
            "FAKE_UV": shutil.which("uv") or "uv", "FAKE_PYTHON": sys.executable,
            "UV_OFFLINE": "1", "UV_FIND_LINKS": str(self.links),
            "CAV_PYTHON": "python3", "CAV_STATE_BASE": str(self.tmp / "state"),
            "INSTALL_PREFIX": str(self.tmp / "prefix"), "CAV_RUNTIME_LINK": str(self.tmp / "ai-council"),
        }

    def log(self, name: str) -> str:
        path = self.tmp / "logs" / name
        return path.read_text() if path.exists() else ""

    def stage(self, **extra: str) -> subprocess.CompletedProcess[str]:
        """Parse the served manifest and stage its runtime, as the installer does."""
        script = (
            f". {_LIB}\n"
            f'parsed="$(cav_parse_manifest < {self.agent / "manifest.json"})" || exit 90\n'
            'bundle="$(printf "%s\\n" "${parsed}" | sed -n 1p)"\n'
            f'cav_stage_runtime {self.base} "${{bundle}}" "$(printf "%s\\n" "${{parsed}}" | sed 1d)"\n'
            'echo "rc=$?"\n'
        )
        return subprocess.run(
            ["bash", "-c", script], env={**self.env(), **extra}, capture_output=True, text=True, check=False,
        )

    def runtimes(self) -> list[str]:
        root = self.tmp / "prefix" / "runtimes"
        return sorted(p.name for p in root.iterdir()) if root.exists() else []


def test_the_manifest_names_every_piece_to_fetch(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    manifest = council.emit()
    out = subprocess.run(
        ["bash", "-c", f". {_LIB}; cav_parse_manifest < {council.agent / 'manifest.json'}"],
        env=council.env(), capture_output=True, text=True, check=False,
    )
    assert out.returncode == 0, out.stderr
    source = manifest["from_network"]
    rows = [
        *(f"wheel\t{w['filename']}\t{w['sha256']}\t{w['url']}" for w in source["wheels"]),
        *(f"{role}\t{source[role]['filename']}\t{source[role]['sha256']}\t{source[role]['url']}"
          for role in ("requirements", "recipe")),
    ]
    assert out.stdout.splitlines() == [manifest["bundle_id"], *rows]


def test_the_runtime_is_built_from_the_pieces(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    bundle = council.emit()["bundle_id"]
    out = council.stage()
    assert "rc=0" in out.stdout, out.stderr
    target = tmp_path / "prefix" / "runtimes" / f"bundle-{bundle}"
    assert (target / "venv" / "bin" / "council-agent").is_file()
    assert (target / "venv" / "BUNDLE_ID").read_text().strip() == bundle
    assert council.log("recipe").split() == [str(target), *_real_steps()], (
        "the recipe runs in the runtime's own directory, every step it names, in its order"
    )
    assert council.log("node").split() == [
        str(target / "tools" / "node_modules" / "playwright-core" / "cli.js"), "install-deps", "chromium",
    ], "chromium's system libraries come from the distribution, through this runtime's Playwright"
    assert council.runtimes() == [f"bundle-{bundle}"], "the downloaded pieces are not left behind"


def test_a_wheel_whose_sha256_differs_is_refused_before_anything_runs(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    council.emit()
    with (council.agent / "council_agent-1.0-py3-none-any.whl").open("ab") as wheel:
        wheel.write(b"tampered")
    out = council.stage()
    assert "rc=1" in out.stdout
    assert "INTEGRITY FAILURE" in out.stderr
    assert council.log("recipe") == ""
    assert council.runtimes() == []


def test_a_piece_outside_council_is_not_followed(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    manifest = council.emit()
    manifest["from_network"]["recipe"]["url"] = "https://example.com/agent-runtime-recipe.tar.gz"
    (council.agent / "manifest.json").write_text(json.dumps(manifest))
    out = council.stage()
    assert "rc=1" in out.stdout
    assert "refusing manifest url" in out.stderr
    assert council.runtimes() == []


def test_a_recipe_that_fails_leaves_nothing_and_names_the_address(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(FAKE_RECIPE_FAIL="1")
    assert "rc=2" in out.stdout
    assert "https://cdn.playwright.dev/x" in out.stderr
    assert council.runtimes() == []


def test_wheels_without_the_agent_s_entry_point_fail_the_build(tmp_path: Path) -> None:
    """The unit runs venv/bin/council-agent; a runtime without it would pass the import
    smoke and then never start."""
    council = _Council(tmp_path)
    _wheel(council.agent / "council_agent-1.0-py3-none-any.whl", "council_agent", ("council_agent",))
    council.emit()
    out = council.stage()
    assert "rc=2" in out.stdout
    assert "entry point" in out.stderr
    assert council.runtimes() == []


def test_a_requirement_without_a_hash_is_not_installed(tmp_path: Path) -> None:
    """The third-party closure is installed by hash: a pin without one is refused, not taken
    from whatever the index serves today."""
    council = _Council(tmp_path)
    council.requirements("agentdep==1.0\n")
    council.emit()
    out = council.stage()
    assert "rc=2" in out.stdout
    assert council.runtimes() == []


def test_a_browser_without_its_system_libraries_fails_the_build(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(FAKE_NODE_RC="1")
    assert "rc=2" in out.stdout
    assert council.runtimes() == []


def test_a_built_runtime_that_cannot_import_the_agent_is_discarded(tmp_path: Path) -> None:
    """A build that went through is still smoke-tested with its own Python before
    anything may point at it."""
    council = _Council(tmp_path)
    (council.agent / "claude_bridge-1.0-py3-none-any.whl").unlink()
    council.emit()
    out = council.stage()
    assert "rc=3" in out.stdout, out.stderr
    assert "claude_bridge" in out.stderr, "the traceback names what is missing"
    assert council.runtimes() == []


def test_the_updater_installs_a_manifest_without_an_archive(tmp_path: Path) -> None:
    """The Update button on an open-build VM: the real updater, from the manifest to a
    healthy swap. The stub systemctl stands in for the agent that, restarted, reports the
    bundle it runs."""
    council = _Council(tmp_path)
    bundle = council.emit()["bundle_id"]
    prefix, state = tmp_path / "prefix", tmp_path / "state"
    live = prefix / "runtimes" / "bundle-bold"
    (live / "venv" / "bin").mkdir(parents=True)
    (live / "venv" / "BUNDLE_ID").write_text("bold\n")
    (prefix / "current").symlink_to(live)
    (state / "update").mkdir(parents=True)
    (state / "health").mkdir(parents=True)
    (state / "update" / "request.json").write_text("{}")
    env_file = tmp_path / "update.env"
    env_file.write_text(f"COUNCIL_BASE_URL={council.base}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemctl").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = restart ]; then\n'
        f'  printf \'{{"bundle_id": "%s", "at_unix_nanos": %s}}\' "$(cat {prefix}/current/venv/BUNDLE_ID)" '
        f'"$(date +%s%N)" > {state}/health/connected.json\n'
        "fi\n",
    )
    (bindir / "systemctl").chmod(0o755)
    env = {
        **council.env(), "PATH": f"{bindir}:{os.environ['PATH']}",
        "VENV_LIB": str(_LIB), "UPDATE_ENV": str(env_file), "HEALTH_GATE_SECONDS": "10",
    }
    proc = subprocess.run(["bash", str(_UPDATER)], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    result = json.loads((state / "update" / "result.json").read_text())
    assert result == {"status": "succeeded", "error": "", "bundle_id": bundle}, proc.stderr
    assert (prefix / "current").resolve() == (prefix / "runtimes" / f"bundle-{bundle}").resolve()


def _apt(tmp_path: Path, rc: int = 0) -> dict[str, str]:
    """An apt-get that records its call and, when it succeeds, leaves the programs it was asked for."""
    bindir = tmp_path / "apt-bin"
    bindir.mkdir()
    (bindir / "apt-get").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {tmp_path / "apt.log"}\n'
        f"[ {rc} -eq 0 ] || exit {rc}\n"
        'for a in "$@"; do case "$a" in pkg-*) '
        f'printf "#!/bin/sh\\n" > {bindir}/tool-${{a#pkg-}}; chmod 755 {bindir}/tool-${{a#pkg-}};; esac; done\n',
    )
    (bindir / "apt-get").chmod(0o755)
    return {"PATH": f"{bindir}:{os.environ['PATH']}"}


def test_a_program_the_recipe_needs_and_the_machine_lacks_is_installed_first(tmp_path: Path) -> None:
    """Seen live on a clean ubuntu:24.04: no xz, and Node's .tar.xz could not be unpacked."""
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(FAKE_HOST_TOOLS="tool-xz pkg-xz", **_apt(tmp_path))

    assert "rc=0" in out.stdout, out.stderr
    calls = (tmp_path / "apt.log").read_text().splitlines()
    assert "install" in calls[-1].split() and "pkg-xz" in calls[-1].split(), calls
    assert council.log("recipe"), "the recipe ran after the program was installed"


def test_a_machine_that_has_what_the_recipe_needs_installs_nothing(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(**_apt(tmp_path))

    assert "rc=0" in out.stdout, out.stderr
    assert not (tmp_path / "apt.log").exists(), "apt-get was asked for programs the machine has"


def test_a_program_that_could_not_be_installed_stops_the_build_by_name(tmp_path: Path) -> None:
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(FAKE_HOST_TOOLS="tool-xz pkg-xz", **_apt(tmp_path, rc=100))

    assert "rc=2" in out.stdout, out.stdout + out.stderr
    assert "could not install pkg-xz (for tool-xz)" in out.stderr, out.stderr
    assert not council.log("recipe"), "the recipe ran on a machine that lacks what it needs"
    assert council.runtimes() == []


def test_a_package_that_installs_but_brings_no_program_stops_the_build(tmp_path: Path) -> None:
    """apt can succeed and still leave the program missing (a package named wrong for this
    distribution): the recipe would then fail late, after downloads, on a missing program."""
    council = _Council(tmp_path)
    council.emit()
    out = council.stage(FAKE_HOST_TOOLS="tool-xz renamed-xz", **_apt(tmp_path))

    assert "rc=2" in out.stdout, out.stdout + out.stderr
    assert "tool-xz is still missing after installing renamed-xz" in out.stderr, out.stderr
    assert not council.log("recipe")

