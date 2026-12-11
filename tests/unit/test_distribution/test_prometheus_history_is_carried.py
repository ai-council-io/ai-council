"""stack_carry_prometheus_history — Prometheus's history moves once into its named volume.

Prometheus kept its TSDB in the anonymous volume its image declares. Every time the
container was removed rather than recreated, Prometheus started empty and the old store
stayed on disk with no owner: 24 such stores, 11.3 GiB, on production between April and
September 2026 (knowledge/note/67d0119eb6a744f4b607b09ca836df30). The compose file now
mounts a named volume; on an existing deployment the history it holds is carried into it
once, by the shared deploy step, before the general `up` recreates the container.

The step is EXECUTED here against a fake `docker` that plays the running stack. The live
road — a real anonymous volume copied by a real container — is
tests/integration/test_prometheus_history_carry_docker.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
line = " " + " ".join(argv) + " "
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(" ".join(argv) + "\n")
env = os.environ.get
if " config --format json " in line:
    volumes = {"prometheus-data": {"name": "ai-council_prometheus-data"}} if env("FAKE_HAS_NAMED") == "1" else {}
    print(json.dumps({"name": "ai-council", "volumes": volumes}))
elif argv[:2] == ["volume", "inspect"]:
    sys.exit(0 if env("FAKE_TARGET_EXISTS") == "1" else 1)
elif " ps -a -q prometheus " in line:
    if env("FAKE_CONTAINER", ""):
        print(env("FAKE_CONTAINER"))
elif argv[:1] == ["inspect"]:
    fmt = argv[2] if len(argv) > 2 else ""
    if "Mounts" in fmt:
        print(env("FAKE_MOUNT", ""))
    elif "com.docker.compose.project" in fmt:
        print("ai-council")
    elif ".Config.Image" in fmt:
        print("prom/prometheus:v3.13.2")
elif " stop prometheus " in line:
    sys.exit(int(env("FAKE_STOP_RC", "0")))
elif argv[:2] == ["volume", "create"]:
    sys.exit(0)
elif argv[:1] == ["run"]:
    script = argv[-1]
    if "cp -a" in script:
        sys.exit(int(env("FAKE_COPY_RC", "0")))
    print(env("FAKE_COUNTS", "120 2300000 120 2300000"))
sys.exit(0)
"""


@pytest.fixture
def carry(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(_FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    lib = tmp_path / "stack-steps.sh"
    shutil.copy(_REPO / "scripts" / "lib" / "stack-steps.sh", lib)

    def run(**env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        log.write_text("", encoding="utf-8")
        script = (
            "set -euo pipefail\n"
            'log() { echo "LOG $*"; }\nwarn() { echo "WARN $*" >&2; }\n'
            'compose() { docker compose --project-directory /stack -f docker-compose.yml "$@"; }\n'
            f'source "{lib}"\n'
            "set +e\n"
            "stack_carry_prometheus_history\n"
            'echo "rc=$?"\n'
        )
        result = subprocess.run(  # noqa: S603 — fixed argv
            ["bash", "-c", script],  # noqa: S607
            capture_output=True, text=True, timeout=60, check=False,
            env={
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "FAKE_DOCKER_LOG": str(log),
                "FAKE_HAS_NAMED": "1",
                "FAKE_CONTAINER": "prom-container-id",
                "FAKE_MOUNT": "volume 3fc41fd66cd0b0f70a7c299406aeb84d",
                **env,
            },
        )
        return result, log.read_text(encoding="utf-8").splitlines()

    return run


def _did(calls: list[str], fragment: str) -> bool:
    return any(fragment in call for call in calls)


def test_an_anonymous_store_is_carried_into_the_named_volume(carry) -> None:
    result, calls = carry()

    assert "rc=0" in result.stdout, result.stdout + result.stderr
    assert _did(calls, "stop prometheus"), "copied a TSDB the server was still writing"
    create = next(call for call in calls if call.startswith("volume create"))
    assert "com.docker.compose.project=ai-council" in create, "compose would not own the volume it mounts"
    assert "com.docker.compose.volume=prometheus-data" in create
    copy = next(call for call in calls if call.startswith("run") and "cp -a" in call)
    assert "3fc41fd66cd0b0f70a7c299406aeb84d:/from:ro" in copy, "the source must be mounted read-only"
    assert "ai-council_prometheus-data:/to" in copy
    assert "--network none" in copy
    assert "left in place" in result.stdout, "the operator is not told where the old store is"


def test_the_copy_is_verified_and_a_mismatch_is_named(carry) -> None:
    result, _ = carry(FAKE_COUNTS="120 2300000 97 1800000")

    assert "rc=1" in result.stdout, result.stdout + result.stderr
    assert "3fc41fd66cd0b0f70a7c299406aeb84d" in result.stderr, "the warning does not name the old store"


def test_a_failed_copy_says_so_and_names_the_store(carry) -> None:
    result, _ = carry(FAKE_COPY_RC="1")

    assert "rc=1" in result.stdout
    assert "3fc41fd66cd0b0f70a7c299406aeb84d" in result.stderr


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({"FAKE_HAS_NAMED": "0"}, "this compose set has no named Prometheus volume"),
        ({"FAKE_TARGET_EXISTS": "1"}, "already carried (or created by an earlier up)"),
        ({"FAKE_CONTAINER": ""}, "a fresh install: nothing ran before"),
        ({"FAKE_MOUNT": "bind /srv/prometheus"}, "the store is not an anonymous volume"),
    ],
)
def test_nothing_is_touched_when_there_is_nothing_to_carry(carry, env: dict, why: str) -> None:
    result, calls = carry(**env)

    assert "rc=0" in result.stdout, f"{why}: {result.stdout}{result.stderr}"
    for forbidden in ("stop prometheus", "volume create", "run "):
        assert not _did(calls, forbidden), f"{why}: the step ran `{forbidden}`"


@pytest.mark.parametrize("env", [{}, {"FAKE_COUNTS": "1 1 0 0"}, {"FAKE_COPY_RC": "1"}])
def test_the_old_store_is_never_removed(carry, env: dict) -> None:
    """The anonymous volume is the only copy until the new one is proven — and the
    convention on stateful images forbids `docker volume rm` in a deploy script."""
    _, calls = carry(**env)

    assert not [c for c in calls if c.startswith(("volume rm", "volume prune", "rm ", "system prune"))], calls
