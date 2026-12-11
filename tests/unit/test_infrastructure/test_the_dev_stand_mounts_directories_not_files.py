"""The dev stand bind-mounts directories, never a single file (HK-7.27, defect 494da419).

``infrastructure/docker-compose.override.yml`` exists so that an edit in the working tree is live
on the dev stand without rebuilding an image. A bind mount of ONE FILE breaks that promise for
every atomic edit: Docker resolves the source to an inode when the container is created, and a
replacement by rename — ``mv`` of a checked copy, an editor that saves through a temporary file,
``git checkout`` — gives the path a new inode the container never sees. The stand then keeps
serving the old file, silently, until the container is recreated. Measured twice on the ui
container's hooks loaders: the smoke leg installed with a loader the tree no longer had.

A directory mount resolves the path through the directory on every open, so the same ``mv`` is
visible at once. This gate reads every bind mount of every service of the override, short and
long syntax, and fails on one whose source is a regular file — naming the service and the line.

WHAT THIS DOES NOT SEE: the base ``docker-compose.yml``. Its file mounts (nats.conf,
prometheus.yml) are configuration a process reads at start, ship to customers as they are, and an
edit to them needs a restart either way. Nor a source that does not exist yet: Docker creates a
missing source as a directory, so it is judged as one.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
OVERRIDE = REPO_ROOT / "infrastructure" / "docker-compose.override.yml"


def _bind_sources() -> list[tuple[str, str, Path]]:
    """(service, the volume as written, its host source resolved) for every bind mount."""
    compose = yaml.safe_load(OVERRIDE.read_text(encoding="utf-8"))
    found: list[tuple[str, str, Path]] = []
    for service, spec in (compose.get("services") or {}).items():
        for volume in (spec or {}).get("volumes") or []:
            if isinstance(volume, str):
                source = volume.split(":", 1)[0]
                written = volume
            elif isinstance(volume, dict) and volume.get("type") == "bind":
                source = str(volume.get("source", ""))
                written = repr(volume)
            else:
                continue
            if source.startswith((".", "/", "~")):
                found.append((service, written, (OVERRIDE.parent / Path(source).expanduser()).resolve()))
    return found


def test_the_override_has_bind_mounts_to_judge() -> None:
    """A positive control: a parser that found nothing would let every file mount through."""
    directories = [source for _, _, source in _bind_sources() if source.is_dir()]
    assert len(directories) > 10, directories  # noqa: PLR2004 — every source-mounted service has three


def test_no_service_of_the_dev_stand_mounts_a_single_file() -> None:
    single_files = [f"{service}: {written}" for service, written, source in _bind_sources() if source.is_file()]
    assert not single_files, (
        "these bind mounts of docker-compose.override.yml have a single file as their source; a "
        "replacement of that file by rename (mv, an editor, git checkout) is invisible to the "
        "container until it is recreated. Mount the directory that holds the file instead:\n  "
        + "\n  ".join(single_files)
    )
