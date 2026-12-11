"""scripts/install.sh: unpacks the release's installer set into the install directory and hands
over to the engine there; a later run updates and keeps what the install wrote.

The script is RUN by `sh` — read from a pipe (`sh -s --`, as `curl … | sh -s --` does) or from its
file in an unpacked set. docker is a fake on PATH: `create` + `cp` copy a directory standing in
for the image's content, and every call is recorded. The image carries a recording stand-in for
scripts/quickstart.sh: the engine has its own tests; what is asserted here is what install.sh
does before it, and what it hands over.

What is asserted is what the person sees and what the next run finds:
* the first run pulls REGISTRY/installer:TAG, unpacks it into the install directory through a
  created (never started) container, removes the container, and runs the unpacked engine with the
  registry, the tag and every option install.sh does not take;
* a second run reads the registry and the release from the install's .env, takes a new --tag,
  and leaves .env to the engine;
* without a registry, with a pull that fails, or into a checkout, nothing is unpacked and the
  engine is not run;
* --host-workers goes to the engine, which builds the host processes from what the stack serves
  (OC-7.11);
* --no-pull takes the image already on the host and tells the engine the same;
* without arguments it installs the recommended release — the default registry, the tag `stable`
  (OC-D34) — and a --tag pins another one;
* --verify names the release the images belong to (the image's `ai.council.release` label) and
  deploys nothing;
* a `stable` that is not in the registry is refused by name, not as "manifest unknown".
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_INSTALL = _REPO / "scripts" / "install.sh"

_FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
case "$1" in
  info) exit 0 ;;
  pull) exit "${FAKE_PULL_RC:-0}" ;;
  image)
    # As docker prints the value of a label: an empty line for a missing key, <no value> for an
    # image that carries no labels at all.
    [[ "$*" == *--format* ]] && printf '%s\n' "${FAKE_RELEASE_LABEL:-<no value>}"
    exit "${FAKE_INSPECT_RC:-0}" ;;
  create) [[ "$3" == none ]] || exit 9; echo fake-container ;;
  cp) [[ "$2" == fake-container:/ai-council/. ]] || exit 9; cp -a "$FAKE_IMAGE_ROOT/." "$3" ;;
  rm) exit 0 ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 1 ;;
esac
"""

# Records its arguments; on a first run writes .env the way the engine does, with one line the
# next run must find untouched.
_RECORDING_ENGINE = r"""#!/usr/bin/env bash
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "ENGINE:$root:$*" >> "$DOCKER_LOG"
env_file="$root/infrastructure/.env"
mkdir -p "$root/infrastructure"
[[ -f "$env_file" ]] || echo "AI_COUNCIL_SEED_ADMIN_PASSWORD=first-run-secret" > "$env_file"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --registry) echo "AI_COUNCIL_IMAGE_REGISTRY=$2" >> "$env_file"; shift 2 ;;
    --tag) echo "AI_COUNCIL_IMAGE_TAG=$2" >> "$env_file"; shift 2 ;;
    *) shift ;;
  esac
done
"""


@pytest.fixture
def machine(tmp_path: Path) -> dict:
    image = tmp_path / "image"
    (image / "scripts").mkdir(parents=True)
    shutil.copy(_INSTALL, image / "scripts" / "install.sh")
    engine = image / "scripts" / "quickstart.sh"
    engine.write_text(_RECORDING_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIC_", "AI_COUNCIL_"))}
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        HOME=str(home),
        DOCKER_LOG=str(tmp_path / "docker.log"),
        FAKE_IMAGE_ROOT=str(image),
    )
    return {"env": env, "home": home, "log": tmp_path / "docker.log", "dir": home / "ai-council"}


def _piped(machine: dict, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """As `curl … | sh -s -- ARGS`: the script arrives on stdin. No terminal: a new session."""
    return subprocess.run(
        ["sh", "-s", "--", *args],
        input=_INSTALL.read_text(encoding="utf-8"),
        env={**machine["env"], **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        start_new_session=True,
    )


def _from_file(script: Path, machine: dict, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(script), *args],
        env=machine["env"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        start_new_session=True,
    )


def _calls(machine: dict) -> list[str]:
    log = machine["log"]
    return log.read_text().splitlines() if log.exists() else []


def _env(machine: dict) -> list[str]:
    return (machine["dir"] / "infrastructure" / ".env").read_text().splitlines()


def test_the_first_run_unpacks_the_release_and_runs_its_engine(machine: dict) -> None:
    result = _piped(machine, "--registry", "registry.example/ai-council", "--tag", "r1", "--tls-cert", "c.pem")
    assert result.returncode == 0, result.stdout + result.stderr

    image = "registry.example/ai-council/installer:r1"
    assert _calls(machine) == [
        "info",
        f"pull {image}",
        f"create {image} none",
        f"cp fake-container:/ai-council/. {machine['dir']}/",
        "rm fake-container",
        f"ENGINE:{machine['dir']}:--registry registry.example/ai-council --tag r1 --tls-cert c.pem",
    ]
    assert (machine["dir"] / "scripts" / "install.sh").is_file()


def test_a_second_run_reads_the_install_and_takes_a_new_tag(machine: dict) -> None:
    assert _piped(machine, "--registry", "registry.example/ai-council", "--tag", "r1").returncode == 0
    machine["log"].unlink()

    result = _piped(machine, "--tag", "r2")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = _calls(machine)
    assert "pull registry.example/ai-council/installer:r2" in calls
    assert calls[-1] == f"ENGINE:{machine['dir']}:--registry registry.example/ai-council --tag r2"
    assert _env(machine)[0] == "AI_COUNCIL_SEED_ADMIN_PASSWORD=first-run-secret"


def test_a_run_from_the_unpacked_set_updates_that_set(machine: dict) -> None:
    other = machine["home"] / "elsewhere"
    assert _piped(machine, "--registry", "r.example/x", "--tag", "r1", "--dir", str(other)).returncode == 0
    machine["log"].unlink()

    result = _from_file(other / "scripts" / "install.sh", machine)
    assert result.returncode == 0, result.stdout + result.stderr

    calls = _calls(machine)
    assert f"cp fake-container:/ai-council/. {other}/" in calls
    assert calls[-1] == f"ENGINE:{other}:--registry r.example/x --tag r1"
    assert not machine["dir"].exists()


def test_nothing_is_unpacked_when_the_release_cannot_be_had(machine: dict) -> None:
    result = _piped(machine, "--registry", "r.example/x", "--tag", "r1", FAKE_PULL_RC="1")

    assert result.returncode != 0
    assert "could not pull" in result.stderr
    assert not [call for call in _calls(machine) if call.startswith(("create", "cp", "ENGINE"))]
    assert not (machine["dir"] / "scripts").exists()


def test_a_checkout_is_not_overwritten(machine: dict) -> None:
    (machine["dir"] / ".git").mkdir(parents=True)

    result = _piped(machine, "--registry", "r.example/x", "--tag", "r1")

    assert result.returncode != 0
    assert "is a checkout" in result.stderr
    assert _calls(machine) == []


def test_no_pull_takes_the_image_on_the_host_and_says_so_to_the_engine(machine: dict) -> None:
    result = _piped(machine, "--registry", "r.example/x", "--tag", "r1", "--no-pull")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = _calls(machine)
    assert not [call for call in calls if call.startswith("pull")]
    assert "image inspect r.example/x/installer:r1" in calls
    assert calls[-1] == f"ENGINE:{machine['dir']}:--registry r.example/x --tag r1 --no-pull"

    missing = _piped(machine, "--registry", "r.example/x", "--tag", "r2", "--no-pull", FAKE_INSPECT_RC="1")
    assert missing.returncode != 0
    assert "is not on this host" in missing.stderr


def test_the_host_processes_are_asked_of_the_unpacked_engine(machine: dict) -> None:
    result = _piped(machine, "--registry", "r.example/x", "--tag", "r1", "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _calls(machine)[-1] == f"ENGINE:{machine['dir']}:--registry r.example/x --tag r1 --host-workers"


_DEFAULT_REGISTRY = "ghcr.io/ai-council-io/ai-council"


def test_install_without_flags_takes_the_recommended_release(machine: dict) -> None:
    """One command, no flags: the default registry and the moving `stable` tag (OC-D34)."""
    result = _piped(machine)
    assert result.returncode == 0, result.stdout + result.stderr

    calls = _calls(machine)
    assert f"pull {_DEFAULT_REGISTRY}/installer:stable" in calls
    assert calls[-1] == f"ENGINE:{machine['dir']}:--registry {_DEFAULT_REGISTRY} --tag stable"


def test_a_pinned_tag_wins_over_the_recommended_release(machine: dict) -> None:
    result = _piped(machine, "--tag", "release-2026-12-11-1126")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = _calls(machine)
    assert f"pull {_DEFAULT_REGISTRY}/installer:release-2026-12-11-1126" in calls
    assert calls[-1] == (
        f"ENGINE:{machine['dir']}:--registry {_DEFAULT_REGISTRY} --tag release-2026-12-11-1126"
    )


def test_verify_names_the_release_and_deploys_nothing(machine: dict) -> None:
    result = _piped(machine, "--verify", FAKE_RELEASE_LABEL="release-2026-12-11-1126")
    assert result.returncode == 0, result.stdout + result.stderr

    assert "release-2026-12-11-1126" in result.stdout
    assert _DEFAULT_REGISTRY in result.stdout and "stable" in result.stdout
    calls = _calls(machine)
    assert f"pull {_DEFAULT_REGISTRY}/installer:stable" in calls
    assert not [call for call in calls if call.startswith(("create", "cp", "ENGINE"))]
    assert not (machine["dir"] / "scripts").exists()


def test_verify_says_the_release_name_is_unknown_when_the_image_carries_no_label(machine: dict) -> None:
    result = _piped(machine, "--verify")
    assert result.returncode == 0, result.stdout + result.stderr

    assert "stable" in result.stdout
    assert "unknown" in result.stdout
    assert "<no value>" not in result.stdout, "the template's empty answer reached the person"
    assert not [call for call in _calls(machine) if call.startswith(("create", "cp", "ENGINE"))]


def test_verify_names_the_install_that_is_already_here(machine: dict) -> None:
    assert _piped(machine, "--registry", "r.example/x", "--tag", "r1").returncode == 0

    result = _piped(machine, "--verify", "--tag", "r2", FAKE_RELEASE_LABEL="release-2")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "r2" in result.stdout and "release-2" in result.stdout
    assert "r1" in result.stdout, "the install already on this machine was not named"


def test_a_recommended_release_that_is_not_published_is_refused_by_name(machine: dict) -> None:
    result = _piped(machine, FAKE_PULL_RC="1")

    assert result.returncode != 0
    assert _DEFAULT_REGISTRY in result.stderr
    assert "stable" in result.stderr
    assert "--tag" in result.stderr
    assert "could not pull" not in result.stderr, "the generic message hides what is missing"
