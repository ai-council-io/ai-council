"""Lint-style guard for the ui _bootstrap mount invariant, for every hooks loader.

The loaders are the files ``scripts/install-hooks.*`` — ``install-hooks.sh`` for Linux and macOS,
``install-hooks.ps1`` for Windows (HK-D16) — read off the tree, not listed here. Each is served at
``/<its name>`` by the ui container, which nginx answers from ``_bootstrap/<its name>``.

On the dev stand docker-compose.override.yml bind-mounts ``infrastructure/scripts/`` read-only as
``/usr/share/nginx/html/_bootstrap``. A loader lives in the top-level ``scripts/``, so
``infrastructure/scripts/<loader>`` is a relative symlink, ``../../scripts/<loader>``, and the ui
also mounts the top-level ``scripts/`` DIRECTORY at ``/usr/share/nginx/scripts``. The link
resolves the same on the machine (``infrastructure/scripts/../../scripts``) and in the container
(``_bootstrap/../../scripts``), through a directory on every open — so an ``mv`` of a new loader is
served at once (HK-7.27). The single-file mount it replaces kept the old inode until the container
was recreated (defect 494da419); ``test_the_dev_stand_mounts_directories_not_files.py`` forbids it.

So for each loader: the link resolves to it on the machine, resolves in the container into a
directory the ui mounts from ``scripts/``, the image bakes it into ``_bootstrap`` and nginx serves it.
"""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERRIDE_FILE = REPO_ROOT / "infrastructure" / "docker-compose.override.yml"
DOCKERFILE = REPO_ROOT / "ui" / "Dockerfile"
NGINX = REPO_ROOT / "ui" / "nginx-server-common.conf"
BOOTSTRAP_TARGET = "/usr/share/nginx/html/_bootstrap"

LOADERS = sorted((REPO_ROOT / "scripts").glob("install-hooks.*"))


def test_the_loaders_are_the_two_this_test_was_written_for() -> None:
    """A positive control: the glob finds both, so an empty population cannot pass every test."""
    assert [loader.name for loader in LOADERS] == ["install-hooks.ps1", "install-hooks.sh"]


def _ui_volumes() -> list[str]:
    compose = yaml.safe_load(OVERRIDE_FILE.read_text())
    ui = compose.get("services", {}).get("ui", {})
    return [v for v in ui.get("volumes", []) if isinstance(v, str)]


def _link(loader: Path) -> Path:
    return REPO_ROOT / "infrastructure" / "scripts" / loader.name


@pytest.mark.parametrize("loader", LOADERS, ids=lambda p: p.name)
def test_the_bootstrap_entry_is_a_link_to_the_loader_on_the_machine(loader: Path) -> None:
    link = _link(loader)
    assert link.is_symlink(), (
        f"{link} is not a symlink. It must be '../../scripts/{loader.name}': the ui serves "
        f"_bootstrap/{loader.name} out of infrastructure/scripts/, and a copy or a placeholder there "
        f"is not the loader in {loader.parent}."
    )
    assert not Path(os.readlink(link)).is_absolute(), "an absolute link cannot resolve inside the container"
    assert link.resolve() == loader, f"{link} resolves to {link.resolve()}, expected {loader}"


@pytest.mark.parametrize("loader", LOADERS, ids=lambda p: p.name)
def test_the_link_resolves_in_the_container_through_a_directory_mount_of_scripts(loader: Path) -> None:
    volumes = _ui_volumes()
    if not any(v.split(":")[1] == BOOTSTRAP_TARGET for v in volumes):
        return  # no _bootstrap overlay in dev — image-baked files serve
    in_container = posixpath.normpath(posixpath.join(BOOTSTRAP_TARGET, os.readlink(_link(loader))))
    holders = [v for v in volumes if in_container.startswith(v.split(":")[1].rstrip("/") + "/")]
    assert holders, (
        f"_bootstrap/{loader.name} points at {in_container} in the ui container, and no ui mount "
        f"holds that path: nginx would answer 404. Mount the top-level scripts/ directory there."
    )
    holder = max(holders, key=lambda v: len(v.split(":")[1]))
    source, target = holder.split(":")[:2]
    on_machine = (OVERRIDE_FILE.parent / source).resolve() / posixpath.relpath(in_container, target)
    assert on_machine == loader, f"{in_container} is {on_machine} on the machine, expected {loader}"
    assert (OVERRIDE_FILE.parent / source).resolve().is_dir(), f"{holder!r} must mount a directory"


@pytest.mark.parametrize("loader", LOADERS, ids=lambda p: p.name)
def test_the_image_bakes_the_loader_and_nginx_serves_it(loader: Path) -> None:
    dockerfile = DOCKERFILE.read_text()
    baked = rf"COPY scripts/{re.escape(loader.name)} \\\s*\n\s*{BOOTSTRAP_TARGET}/{re.escape(loader.name)}\n"
    assert re.search(baked, dockerfile), f"ui/Dockerfile does not copy {loader.name} into {BOOTSTRAP_TARGET}"
    nginx = NGINX.read_text()
    location = re.search(rf"location = /{re.escape(loader.name)} \{{(.*?)\n\}}", nginx, re.S)
    assert location, f"nginx has no `location = /{loader.name}`: the SPA fallback would serve index.html"
    assert f"alias {BOOTSTRAP_TARGET}/{loader.name};" in location.group(1)


def test_the_windows_loader_is_plain_ascii() -> None:
    """`irm | iex` decodes the script by the charset the answer names, and Windows PowerShell 5.1
    reads a file with no BOM as the ANSI code page: ASCII reads the same either way."""
    text = (REPO_ROOT / "scripts" / "install-hooks.ps1").read_bytes()
    assert all(byte < 128 for byte in text), [chr(b) for b in text if b >= 128][:10]
