"""The installer set (scripts/installer/installer_set.py) carries every file the install engine reads.

A machine installed by scripts/install.sh has no checkout: it has the set, unpacked from the
release's `installer` image, and nothing else. A file the engine reads that the set left out is a
first install that fails on a person's machine and nowhere here. So the set is judged by what the
engine DOES with it, not by a second reading of the same scripts:

* the set is staged into an empty directory, and the real engine — scripts/quickstart.sh, then
  scripts/deploy-stack.sh — runs a whole first install in it. docker is a fake for everything that
  would touch containers; every `compose … config` is answered by the real docker compose, on the
  staged files. The install must end with "AI Council is up" and no line may say that a file of the
  staged set is missing (that also catches a silent read such as `sed FILE | head`);
* compose itself names the host paths the staged stack mounts, from the merged files the engine
  deploys with: each one inside the install directory must be in the set.

Positive controls: the set names the engine and a mounted config, and leaves out what git would
not commit. The program is run as the image build runs it, from the root of a checkout.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_PROGRAM = _REPO / "scripts" / "installer" / "installer_set.py"
_DOCKER = shutil.which("docker")

pytestmark = pytest.mark.skipif(_DOCKER is None, reason="the gate asks the real docker compose")

# Containers are never touched: only `compose … config` reaches the real docker, which reads files.
_FAKE_DOCKER = r"""#!/usr/bin/env python3
import os, subprocess, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(" ".join(argv) + "\n")
touches = {"up", "exec", "ps", "pull", "down", "run", "rm", "stop", "start", "logs", "create", "kill"}
if argv[:1] == ["compose"] and "config" in argv and not touches & set(argv):
    sys.exit(subprocess.run([os.environ["REAL_DOCKER"], *argv]).returncode)
if argv[:2] == ["compose", "version"]:
    sys.exit(subprocess.run([os.environ["REAL_DOCKER"], *argv]).returncode)
if argv[:1] == ["info"]:
    print("/var/lib/docker")
    sys.exit(0)
# A first install: no volume, no container, no image of the stack on the machine yet.
if argv[:2] in (["volume", "inspect"], ["image", "inspect"]) or argv[:1] == ["inspect"]:
    sys.exit(1)
sys.exit(0)
"""


def _installer_set(root: Path) -> list[str]:
    result = subprocess.run(
        [sys.executable, str(_PROGRAM), "--root", str(root)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.fixture(scope="module")
def staged(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dest = tmp_path_factory.mktemp("installer") / "ai-council"
    result = subprocess.run(
        [sys.executable, str(_PROGRAM), "--root", str(_REPO), "--stage", str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return dest


def test_the_set_names_the_engine_and_what_its_stack_mounts() -> None:
    paths = _installer_set(_REPO)

    for path in (
        "scripts/install.sh",
        "scripts/quickstart.sh",
        "scripts/deploy-stack.sh",
        "scripts/lib/stack-steps.sh",
        "scripts/lib/release-images.sh",
        "scripts/env_reconcile.py",
        "infrastructure/env-manifest.json",
        "infrastructure/docker-compose.yml",
        "infrastructure/docker-compose.images.yml",
        "infrastructure/configs/nats.conf",
        "infrastructure/configs/grafana/datasources/datasources.yml",
    ):
        assert path in paths, f"{path} is not in the installer set"
    assert not [path for path in paths if path.startswith(("services/", "tests/", "ui/", "ee/"))]


def test_what_git_would_not_commit_never_enters_the_set(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "infrastructure").mkdir()
    shutil.copy(_REPO / "scripts" / "install.sh", root / "scripts" / "install.sh")
    (root / "scripts" / "quickstart.sh").write_text('ENV_FILE="$STACK_DIR/.env"\nsource "$STACK_DIR/notes"\n')
    (root / "infrastructure" / ".env").write_text("AI_COUNCIL_SEED_ADMIN_PASSWORD=secret\n")
    (root / "infrastructure" / "notes").write_text("x\n")
    (root / ".gitignore").write_text("infrastructure/.env\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)

    paths = _installer_set(root)

    assert "infrastructure/notes" in paths  # the control: named and committable
    assert "infrastructure/.env" not in paths


def test_the_engine_installs_from_the_set_alone(staged: Path, tmp_path: Path) -> None:
    assert _DOCKER is not None
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (bin_dir / "sleep").chmod(0o755)
    install = tmp_path / "install"
    shutil.copytree(staged, install)
    home = tmp_path / "home"
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIC_", "AI_COUNCIL_"))}
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        HOME=str(home),
        REAL_DOCKER=_DOCKER,
        # The compose plugin is found through the docker CLI's config, which follows HOME.
        DOCKER_CONFIG=os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker")),
        FAKE_DOCKER_LOG=str(tmp_path / "docker.log"),
        AIC_PROJECTS_DIR=str(home / "projects"),
    )

    result = subprocess.run(
        [
            "bash",
            str(install / "scripts" / "quickstart.sh"),
            "--registry",
            "r.example/x",
            "--tag",
            "t1",
            "--no-pull",
            "--no-host-workers",
        ],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        start_new_session=True,
    )

    output = result.stdout + result.stderr
    missing = [line for line in output.splitlines() if str(install) in line and "No such file" in line]
    assert not missing, "the engine read files the installer set does not carry:\n" + "\n".join(missing)
    assert result.returncode == 0, output
    assert "AI Council is up." in result.stdout


def test_every_host_path_the_stack_mounts_from_the_install_is_in_the_set(staged: Path) -> None:
    assert _DOCKER is not None
    stack = staged / "infrastructure"
    env = {
        **os.environ,
        "AI_COUNCIL_IMAGE_REGISTRY": "r.example/x",
        "AI_COUNCIL_IMAGE_TAG": "t1",
        "AI_COUNCIL_PROJECTS_DIR": "/srv/projects",
        "AI_COUNCIL_UI_TLS_CERT": "/srv/tls/cert.pem",
        "AI_COUNCIL_UI_TLS_KEY": "/srv/tls/key.pem",
    }
    files = sorted(name.name for name in stack.glob("docker-compose*.yml"))
    assert "docker-compose.yml" in files and "docker-compose.images.yml" in files
    arguments = [arg for name in files for arg in ("-f", str(stack / name))]
    result = subprocess.run(
        [_DOCKER, "compose", "--project-directory", str(stack), *arguments, "config", "--format", "json"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    sources = {
        Path(volume["source"])
        for service in json.loads(result.stdout)["services"].values()
        for volume in service.get("volumes", [])
        if volume.get("type") == "bind"
    }
    inside = sorted(source for source in sources if source.is_relative_to(staged))
    assert inside, "compose named no mount inside the install directory — the check would judge nothing"
    absent = [str(source.relative_to(staged)) for source in inside if not source.exists()]
    assert not absent, f"the stack mounts these from the install, and the installer set does not carry them: {absent}"
