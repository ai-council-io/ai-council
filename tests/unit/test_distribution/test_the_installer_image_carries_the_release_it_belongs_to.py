"""scripts/installer/build-image.sh: the installer image names the release it belongs to, so
`scripts/install.sh --verify` can say which release a tag stands for (OC-8.6, OC-D34).

The image is `FROM scratch` and the set is built from this checkout: the real installer_set.py
writes the build context, and `docker` is a fake on PATH that records the command and drains the
context. What is asserted is the build command install.sh's label read depends on:

* `--release NAME` puts `ai.council.release=NAME` on the image;
* without it the image is built exactly as before — a checkout that does not know its release
  name still builds an installer image;
* `--release` without a name is refused rather than building an image nobody can identify.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_BUILD = _REPO / "scripts" / "installer" / "build-image.sh"
_IMAGE = "registry.example/ai-council/installer:check"

_FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
cat > /dev/null
"""


def _build(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "DOCKER_LOG": str(log)}
    result = subprocess.run(
        ["bash", str(_BUILD), _IMAGE, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    return result, log.read_text().splitlines() if log.exists() else []


def test_the_image_names_the_release_it_belongs_to(tmp_path: Path) -> None:
    result, calls = _build(tmp_path, "--release", "release-2026-12-11-1126")

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"build --quiet --tag {_IMAGE} --label ai.council.release=release-2026-12-11-1126 -"]


def test_an_image_of_a_checkout_that_names_no_release_is_built_without_the_label(tmp_path: Path) -> None:
    result, calls = _build(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"build --quiet --tag {_IMAGE} -"]


def test_a_release_flag_without_a_name_is_refused(tmp_path: Path) -> None:
    result, calls = _build(tmp_path, "--release")

    assert result.returncode != 0
    assert calls == [], "an image was built without the release name asked for"
