"""Every path an image declares as a VOLUME is mounted by the compose file that runs it.

A path an image declares and the compose file leaves unmounted becomes an ANONYMOUS volume.
Compose carries it across an ordinary recreate, but a container that is removed — `down`,
`rm`, a renamed project — leaves it behind with no owner, and the next container starts
on a fresh one. Measured on production 2026-10-08: 24 orphaned Prometheus stores (11.3 GiB,
each a lost metric history) and 8 SonarQube temp directories (2.4 GiB) among 217 dangling
volumes (knowledge/note/67d0119eb6a744f4b607b09ca836df30).

A compose file cannot say what an image declares — the declaration may be inherited from
a base image (pg-migrator is built FROM postgres) — so the population is read from the
daemon with `docker image inspect`. Images that are not on this machine are skipped and
counted, never assumed clean.

WHAT THIS DOES NOT SEE: images absent from this machine, and compose files the kit does not
ship (the dev override, docker-compose.infra.yml). The paid stack's files are judged by the same
walk in the paid build's tests.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SHIPPED = [_REPO / "infrastructure" / "docker-compose.yml"]

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs a Docker daemon")


def _config(files: list[Path]) -> dict:
    argv = ["docker", "compose"]
    for path in files:
        argv += ["-f", str(path)]
    result = subprocess.run(  # noqa: S603
        [*argv, "config", "--format", "json"], capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _declared(image: str) -> list[str] | None:
    result = subprocess.run(  # noqa: S603
        ["docker", "image", "inspect", "--format", "{{json .Config.Volumes}}", image],  # noqa: S607
        capture_output=True, text=True, timeout=60, check=False,
    )
    if result.returncode != 0:
        return None
    return sorted(json.loads(result.stdout) or {})


def unmounted_volumes(files: list[Path]) -> tuple[list[str], dict[str, list[str]]]:
    """The services whose image was inspected, and each one's image-declared paths left unmounted."""
    config = _config(files)
    checked: list[str] = []
    absent: list[str] = []
    unmounted: dict[str, list[str]] = {}
    for name, service in sorted(config["services"].items()):
        image = service.get("image") or f"{config['name']}-{name}"
        declared = _declared(image)
        if declared is None:
            absent.append(name)
            continue
        checked.append(name)
        covered = {mount.get("target") for mount in service.get("volumes") or []}
        covered |= {entry.split(":", 1)[0] for entry in service.get("tmpfs") or []}
        missing = [path for path in declared if path not in covered]
        if missing:
            unmounted[name] = missing
    print(f"checked {len(checked)} services; images not on this machine: {absent}")
    return checked, unmounted


def test_no_declared_volume_is_left_to_become_anonymous() -> None:
    checked, unmounted = unmounted_volumes(_SHIPPED)

    # Positive control: the services whose anonymous volumes were measured on production
    # must be in the population, or this test is reading nothing that matters.
    for expected in ("prometheus", "neo4j", "postgres-bootstrap"):
        if expected not in checked:
            pytest.skip(f"{expected}'s image is not on this machine — the population is incomplete")
    assert not unmounted, (
        "these image-declared paths are unmounted and become anonymous volumes that outlive "
        f"their containers: {unmounted}. Mount a named volume there, or a tmpfs when the path "
        "is not used."
    )
