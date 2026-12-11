"""scripts/lib/release-images.sh against a REAL Docker daemon.

The unit tests drive the library with a stub `docker` written by the same hand as the
library, so they cannot contradict its belief about what the daemon prints and refuses.
Here the daemon answers: tags are hung on a small image already on this machine under
throwaway repositories, the shipped prune runs, and the test reads back which tags exist.

Nothing outside the throwaway repositories is touched: the prune is handed only their
prefix, and the cleanup removes only the tags the test created.
"""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "lib" / "release-images.sh"
_BASE = "busybox:latest"

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs a Docker daemon")


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=False)  # noqa: S603, S607


@pytest.fixture
def tagged():
    if _docker("image", "inspect", _BASE).returncode != 0:
        pytest.skip(f"{_BASE} is not on this machine; the test does not pull")
    run = uuid.uuid4().hex[:10]
    ours = f"ai-council-prune-test-{run}/ai-council"
    foreign = f"ai-council-prune-foreign-{run}"
    refs = [
        f"{ours}/api-gateway:release-2026-09-15-0948-x86-64-v2",
        f"{ours}/api-gateway:release-2026-09-27-2151-x86-64-v2",
        f"{ours}/api-gateway:release-2026-09-29-2019-x86-64-v2",
        f"{ours}/api-gateway:release-2026-10-10-1200-x86-64-v2",
        f"{ours}/vector-base:models-2",
        f"{foreign}/tool:release-2026-01-01-0000",
    ]
    for ref in refs:
        assert _docker("tag", _BASE, ref).returncode == 0, ref
    try:
        yield ours, foreign
    finally:
        for ref in refs:
            _docker("rmi", ref)


def _present(prefix: str) -> set[str]:
    listing = _docker("images", "--format", "{{.Repository}}:{{.Tag}}").stdout.split()
    return {ref for ref in listing if ref.startswith(prefix)}


def test_the_daemon_removes_exactly_the_releases_outside_the_keep_set(tagged) -> None:
    ours, foreign = tagged
    script = (
        "set -euo pipefail\n"
        'log() { echo "LOG $*"; }\nwarn() { echo "WARN $*" >&2; }\n'
        f'source "{_LIB}"\n'
        "set +e\n"
        'release_images_prune "release-2026-10-10-1200-x86-64-v2 release-2026-09-29-2019-x86-64-v2" '
        f'"{ours}/"\n'
        'echo "rc=$?"\n'
    )
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, check=False,  # noqa: S607
    )

    assert "rc=0" in result.stdout, result.stdout + result.stderr
    assert _present(ours) == {
        f"{ours}/api-gateway:release-2026-10-10-1200-x86-64-v2",
        f"{ours}/api-gateway:release-2026-09-29-2019-x86-64-v2",
        f"{ours}/vector-base:models-2",
    }, result.stdout + result.stderr
    assert _present(foreign) == {f"{foreign}/tool:release-2026-01-01-0000"}, (
        "a repository the prune was not handed lost a tag"
    )
