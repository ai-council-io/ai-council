"""stack_carry_prometheus_history against a REAL Docker daemon and a real compose project.

The unit tests drive the step with a fake `docker`; here the daemon answers. A throwaway
compose project runs a stand-in "prometheus" (busybox, already on this machine) with its
store in an anonymous volume, the way every deployment before this change ran. The step
then carries the store into the named volume the new compose file declares, and the new
file is brought up on it — with compose accepting the volume as its own.

Everything the test creates is removed at the end; nothing outside its project is touched.
"""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_STEPS = _REPO / "scripts" / "lib" / "stack-steps.sh"
_IMAGE = "busybox:latest"

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs a Docker daemon")

_OLD = """services:
  prometheus:
    image: busybox:latest
    command: ["sleep", "3600"]
    volumes:
      - /prometheus
"""
_NEW = """services:
  prometheus:
    image: busybox:latest
    command: ["sleep", "3600"]
    volumes:
      - prometheus-data:/prometheus
volumes:
  prometheus-data:
"""


def _run(*argv: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(list(argv), capture_output=True, text=True, timeout=180, check=False)  # noqa: S603
    if check:
        assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result


@pytest.fixture
def project(tmp_path: Path):
    if _run("docker", "image", "inspect", _IMAGE, check=False).returncode != 0:
        pytest.skip(f"{_IMAGE} is not on this machine; the test does not pull")
    name = f"aic-carry-{uuid.uuid4().hex[:10]}"
    old, new = tmp_path / "old.yml", tmp_path / "new.yml"
    old.write_text(_OLD, encoding="utf-8")
    new.write_text(_NEW, encoding="utf-8")
    # An anonymous volume carries no compose project label, so a cleanup by label misses
    # it; the test records the one it made.
    made: list[str] = [f"{name}_prometheus-data"]
    try:
        yield name, old, new, made
    finally:
        for compose in (old, new):
            _run("docker", "compose", "-p", name, "-f", str(compose), "down", check=False)
        for volume in made:
            _run("docker", "volume", "rm", volume, check=False)


def _anonymous_volume(name: str) -> str:
    container = _run("docker", "compose", "-p", name, "-f", "/dev/null", "ps", "-a", "-q", "prometheus",
                     check=False).stdout.strip()
    if not container:
        container = _run(
            "docker", "ps", "-a", "-q", "--filter", f"label=com.docker.compose.project={name}",
        ).stdout.split()[0]
    return _run(
        "docker", "inspect", "--format",
        '{{range .Mounts}}{{if eq .Destination "/prometheus"}}{{.Name}}{{end}}{{end}}', container,
    ).stdout.strip()


def test_the_history_reaches_the_named_volume_and_compose_takes_it(project) -> None:
    name, old, new, made = project
    _run("docker", "compose", "-p", name, "-f", str(old), "up", "-d")
    # A store shaped like a TSDB: a block directory and a WAL, owned by nobody.
    _run("docker", "compose", "-p", name, "-f", str(old), "exec", "-T", "prometheus", "sh", "-c",
         "mkdir -p /prometheus/01M35NJ05FY4WF0RGNMW3YANVH/chunks /prometheus/wal"
         " && head -c 200000 /dev/urandom > /prometheus/01M35NJ05FY4WF0RGNMW3YANVH/chunks/000001"
         " && echo meta > /prometheus/01M35NJ05FY4WF0RGNMW3YANVH/meta.json"
         " && head -c 50000 /dev/urandom > /prometheus/wal/00000001"
         " && chown -R 65534:65534 /prometheus")
    source = _anonymous_volume(name)
    made.append(source)
    assert len(source) == 64, f"the stand-in did not get an anonymous volume: {source!r}"

    script = (
        "set -euo pipefail\n"
        'log() { echo "LOG $*"; }\nwarn() { echo "WARN $*" >&2; }\n'
        f'compose() {{ docker compose -p "{name}" -f "{new}" "$@"; }}\n'
        f'source "{_STEPS}"\n'
        "set +e\nstack_carry_prometheus_history\necho \"rc=$?\"\n"
    )
    result = _run("bash", "-c", script)
    assert "rc=0" in result.stdout, result.stdout + result.stderr
    assert source in result.stdout, "the log does not name the store it came from"

    target = f"{name}_prometheus-data"
    listing = _run("docker", "run", "--rm", "-v", f"{target}:/p:ro", _IMAGE, "sh", "-c",
                   "cd /p && find . -type f | sort && stat -c '%u' . wal/00000001").stdout
    assert "./01M35NJ05FY4WF0RGNMW3YANVH/chunks/000001" in listing, listing
    assert "./wal/00000001" in listing, listing
    assert listing.strip().splitlines()[-2:] == ["65534", "65534"], (
        f"Prometheus runs as nobody and could not write its own store: {listing}"
    )
    assert _run("docker", "volume", "inspect", source, check=False).returncode == 0, (
        "the old store was removed — it is the only copy until the new one is proven"
    )

    # The new compose file comes up on the carried volume and calls it its own.
    up = _run("docker", "compose", "-p", name, "-f", str(new), "up", "-d")
    assert "not created by Docker Compose" not in up.stderr, up.stderr
    mounted = _run("docker", "compose", "-p", name, "-f", str(new), "exec", "-T", "prometheus",
                   "sh", "-c", "ls /prometheus/wal").stdout
    assert "00000001" in mounted

    # Run again: the named volume exists, so the step does nothing at all.
    again = _run("bash", "-c", script)
    assert "rc=0" in again.stdout and "Carrying" not in again.stdout, again.stdout
