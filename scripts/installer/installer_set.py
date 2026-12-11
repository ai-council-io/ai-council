#!/usr/bin/env python3
"""The installer set: every file the install engine reads from a checkout, and nothing else.

The engine is scripts/quickstart.sh and what it runs. A machine installed with scripts/install.sh
has no checkout: it gets this set, unpacked from the release's `installer` image, and runs the same
engine on it. So the set is read off the engine, never listed by hand:

* the entry scripts, and every file a shell script of the set names from the checkout's root
  (`$REPO_ROOT/<path>`, `$STACK_DIR/<path>`, `infrastructure/<path>`), followed through every shell
  script it reaches. A script naming a directory (`STACK_DIR="$REPO_ROOT/infrastructure"`) reads
  nothing by that: only a file it names counts;
* the compose files those scripts name, and every file or directory such a compose file mounts
  from the host by a relative path (a directory brings every file under it).

Only files that exist and that git would commit are taken: a checkout's own .env, or a
deploy.conf a deploy wrote, never enters the image.

What it does NOT see: a path built from a variable (`$REPO_ROOT/scripts/$launcher`), a file a
Python program of the set opens by a name it computes, and a mount written as a variable. The gate
tests/unit/test_distribution/test_the_installer_carries_every_file_the_engine_reads.py runs the
engine on the unpacked set and asks compose itself for the mounts; that is what catches those.

Usage: installer_set.py [--root DIR] [--stage DEST | --context -]
  prints the set, one path per line; with --stage, copies it into DEST (an empty or new directory);
  with --context -, writes the installer image's build context to stdout (scripts/installer/build-image.sh).
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import BinaryIO

ENTRIES = ("scripts/install.sh", "scripts/quickstart.sh")
STACK_DIR = "infrastructure"

_PATH = r"([A-Za-z0-9_.][A-Za-z0-9_./-]*)"
_FROM_ROOT = re.compile(r"\$\{?REPO_ROOT\}?/" + _PATH)
_FROM_STACK = re.compile(r"(?:\$\{?STACK_DIR\}?/|(?<![\w/.$-])infrastructure/)" + _PATH)
_COMPOSE_NAME = re.compile(r"(?<![\w.-])(docker-compose[\w.-]*\.ya?ml)\b")
# A bind mount by a relative path: `- ./configs/x:/etc/x:ro`, or `source: ./configs/x` in the long form.
_SHORT_MOUNT = re.compile(r"^\s*-\s*[\"']?(\.{1,2}/[^:\"'\s]*)[:\"']", re.MULTILINE)
_LONG_MOUNT = re.compile(r"^\s*source:\s*[\"']?(\.{1,2}/[^\"'\s]*)", re.MULTILINE)


def _committable(root: Path) -> set[str] | None:
    """The paths git would commit under ``root``; None when ``root`` is not a git work tree."""
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return {entry for entry in result.stdout.decode().split("\0") if entry}


def _code_lines(text: str) -> str:
    """The script without its comment lines: a path named in a comment is not read."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _files_under(root: Path, relative: str) -> list[str]:
    path = root / relative
    if path.is_file():
        return [relative]
    if path.is_dir() and path.resolve() != root.resolve():
        return sorted(
            str(found.relative_to(root))
            for found in path.rglob("*")
            if found.is_file() and "__pycache__" not in found.parts
        )
    return []


def _normal(relative: str) -> str | None:
    """``relative`` without `.` and `..` segments; None when it climbs out of the checkout."""
    parts: list[str] = []
    for part in relative.rstrip(".").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts) or None


def _named_by_script(text: str) -> set[str]:
    code = _code_lines(text)
    named = {match for match in _FROM_ROOT.findall(code)}
    named |= {f"{STACK_DIR}/{match}" for match in _FROM_STACK.findall(code)}
    named |= {f"{STACK_DIR}/{match}" for match in _COMPOSE_NAME.findall(code)}
    return {path for path in (_normal(name) for name in named) if path}


def _mounted_by_compose(text: str) -> set[str]:
    mounted = set(_SHORT_MOUNT.findall(text)) | set(_LONG_MOUNT.findall(text))
    return {path for path in (_normal(f"{STACK_DIR}/{source}") for source in mounted) if path}


def installer_set(root: Path) -> list[str]:
    """Every file of ``root`` the install engine reads, as sorted paths from ``root``."""
    committable = _committable(root)

    def kept(relative: str, *, directory: bool = False) -> list[str]:
        if not directory and not (root / relative).is_file():
            return []
        return [path for path in _files_under(root, relative) if committable is None or path in committable]

    found: set[str] = set()
    pending = [path for entry in ENTRIES for path in kept(entry)]
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found.add(path)
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        if path.endswith(".sh"):
            pending.extend(file for name in sorted(_named_by_script(text)) for file in kept(name))
        elif path.startswith(f"{STACK_DIR}/") and Path(path).name.startswith("docker-compose"):
            mounted = _mounted_by_compose(text)
            pending.extend(file for name in sorted(mounted) for file in kept(name, directory=True))
    return sorted(found)


def stage(root: Path, paths: list[str], dest: Path) -> None:
    """Copy ``paths`` of ``root`` into ``dest``, modes kept: the image carries them as they are."""
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"installer_set: {dest} is not empty")
    for relative in paths:
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)


def write_context(root: Path, paths: list[str], out: BinaryIO) -> None:
    """The installer image's build context, as a gzipped tar stream: scripts/installer/Dockerfile as
    `Dockerfile`, and the set under `ai-council/`. Streamed to `docker build -`, so no directory is
    staged and none is left behind. Gzipped because buildx (0.30) reads a plain tar on stdin as a
    Dockerfile."""
    with tarfile.open(fileobj=out, mode="w|gz") as tar:
        tar.add(root / "scripts" / "installer" / "Dockerfile", arcname="Dockerfile")
        for relative in paths:
            tar.add(root / relative, arcname=f"ai-council/{relative}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--stage", type=Path, help="copy the set into this directory")
    parser.add_argument("--context", choices=["-"], help="write the image's build context, a tar, to stdout")
    args = parser.parse_args(argv)
    paths = installer_set(args.root)
    missing = [entry for entry in ENTRIES if entry not in paths]
    if missing:
        print(f"installer_set: the engine itself is not in {args.root}: {', '.join(missing)}", file=sys.stderr)
        return 1
    if args.stage:
        stage(args.root, paths, args.stage)
    elif args.context:
        write_context(args.root, paths, sys.stdout.buffer)
    else:
        print("\n".join(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
