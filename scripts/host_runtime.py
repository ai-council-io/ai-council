#!/usr/bin/env python3
"""Build the host processes' Python environment from what this Council's stack serves (OC-7.11).

The chat bridge, the agent-job worker and the local workspace agent run on the host, not in
compose. A Council installed without a checkout (scripts/install.sh) has no source to run them
from, so it takes them from its own stack, as a developer VM takes its agent: the ui serves under
/agent/ a manifest whose `from_network` names wheels of the three programs and their third-party
requirements pinned with hashes (scripts/_stage_agent_network_source.py). This program

* reads `<agent-url>/manifest.json` and fetches every wheel and the requirements — only from
  addresses under /agent/ — into DIR, checking each against the manifest's sha256 and size;
* builds `DIR/bundle-<bundle_id>/venv` with uv: the recipe's Python, the requirements with
  `--require-hashes`, then the wheels with `--no-deps`; uv reads no configuration of its own;
* imports the three programs with that venv's python, and only then points `DIR/current` at the
  bundle (one rename);
* keeps the bundle `current` named before (units still run from it until they restart) and removes
  older ones.

It prints the venv the units run (`DIR/current/venv`). A bundle already built is not built again.

What it does NOT do: build the vendor CLIs (the host processes run the person's own `claude`), take
the paid build's archive (that build's installer runs its host processes from it), or restart
anything. The recipe's tarball in the manifest is the VM's and is not fetched.

Usage: host_runtime.py install --agent-url URL --dir DIR [--uv UV]
Pure stdlib: it runs before any environment of ours exists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The recipe's Python (infrastructure/agent-runtime-recipe/pins.sh, PYTHON_VERSION): the VM builds
# the same programs with it.
PYTHON = "3.11"
PROGRAMS = ("claude_bridge.main", "agent_job_worker.main", "council_agent.main")
SERVED_UNDER = "/agent/"
FETCH_SECONDS = 300
BUILD_SECONDS = 1800


class BundleRefusedError(Exception):
    """The stack's bundle cannot be installed; the message says why."""


def _get(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=FETCH_SECONDS) as answer:  # noqa: S310 — the stack's own address
            return answer.read()
    except (urllib.error.URLError, OSError) as exc:
        raise BundleRefusedError(f"could not fetch {url}: {exc}") from exc


def _pieces(manifest: dict[str, object]) -> list[dict[str, object]]:
    """The requirements and the wheels the manifest names, requirements first."""
    source = manifest.get("from_network")
    if not isinstance(source, dict):
        if "runtime" in manifest:
            raise BundleRefusedError(
                "this AI Council serves its agent as the host-runtime archive (the Enterprise build);"
                " its own installer runs the host processes from that archive"
            )
        raise BundleRefusedError("the manifest names no network source (from_network)")
    wheels = source.get("wheels")
    requirements = source.get("requirements")
    if not isinstance(wheels, list) or not wheels or not isinstance(requirements, dict):
        raise BundleRefusedError("the manifest's from_network names no wheels or no requirements")
    return [requirements, *wheels]


def _fetch(base: str, piece: dict[str, object], into: Path) -> Path:
    name, url, digest = str(piece.get("filename", "")), str(piece.get("url", "")), str(piece.get("sha256", ""))
    if not url.startswith(SERVED_UNDER) or "/" in name or name in ("", ".", ".."):
        raise BundleRefusedError(f"the manifest names {url or name!r}, which is not a file under {SERVED_UNDER}")
    body = _get(urllib.parse.urljoin(base, url))
    if hashlib.sha256(body).hexdigest() != digest or len(body) != piece.get("size", len(body)):
        raise BundleRefusedError(f"{name}: its sha256 is not the one the manifest names — nothing was installed")
    path = into / name
    path.write_bytes(body)
    return path


def _run(argv: list[str], what: str) -> None:
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=BUILD_SECONDS)  # noqa: S603
    if done.returncode != 0:
        raise BundleRefusedError(
            f"{what} failed (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-2000:]}"
        )


def _build(bundle: Path, files: list[Path], uv: str) -> None:
    venv = bundle / "venv"
    requirements, wheels = files[0], files[1:]
    _run([uv, "venv", "--no-config", "--python", PYTHON, str(venv)], "creating the venv")
    python = str(venv / "bin" / "python")
    _run(
        [uv, "pip", "install", "--no-config", "--python", python, "--require-hashes", "-r", str(requirements)],
        "installing the pinned requirements",
    )
    _run(
        [uv, "pip", "install", "--no-config", "--python", python, "--no-deps", *map(str, wheels)],
        "installing the programs' wheels",
    )
    _run([python, "-I", "-c", "; ".join(f"import {program}" for program in PROGRAMS)], "the import check")


def _point_current(target: Path, bundle: Path) -> Path | None:
    """Point `current` at ``bundle`` in one rename; return the bundle it named before."""
    current = target / "current"
    before = current.resolve() if current.is_symlink() else None
    staged = target / ".current.new"
    staged.unlink(missing_ok=True)
    staged.symlink_to(bundle.name)
    os.replace(staged, current)
    return before


def _read_manifest(base: str) -> tuple[str, list[dict[str, object]]]:
    """The bundle id and the pieces of the stack's manifest."""
    manifest_url = urllib.parse.urljoin(base, "manifest.json")
    try:
        manifest = json.loads(_get(manifest_url))
    except json.JSONDecodeError as exc:
        raise BundleRefusedError(f"{manifest_url} is not a manifest: {exc}") from exc
    bundle_id = str(manifest.get("bundle_id", ""))
    if not bundle_id or not bundle_id.isalnum():
        raise BundleRefusedError(f"{manifest_url} names no bundle_id")
    return bundle_id, _pieces(manifest)


def _fetch_and_build(base: str, pieces: list[dict[str, object]], target: Path, bundle: Path, uv: str) -> None:
    """Fetch and build into ``bundle``; on any failure neither it nor the downloads are left."""
    incoming = target / f".incoming-{bundle.name.removeprefix('bundle-')}"
    for leftover in (incoming, bundle):
        shutil.rmtree(leftover, ignore_errors=True)
    incoming.mkdir()
    try:
        files = [_fetch(base, piece, incoming) for piece in pieces]
        _build(bundle, files, uv)
    except BaseException:
        shutil.rmtree(bundle, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(incoming, ignore_errors=True)


def install(agent_url: str, target: Path, uv: str = "uv") -> Path:
    base = agent_url if agent_url.endswith("/") else agent_url + "/"
    bundle_id, pieces = _read_manifest(base)
    target.mkdir(parents=True, exist_ok=True)
    bundle = target / f"bundle-{bundle_id}"
    if (bundle / "BUNDLE_ID").is_file():
        _point_current(target, bundle)
        return target / "current" / "venv"
    _fetch_and_build(base, pieces, target, bundle, uv)
    (bundle / "BUNDLE_ID").write_text(bundle_id + "\n")
    before = _point_current(target, bundle)
    for old in target.glob("bundle-*"):
        if old.resolve() not in (bundle.resolve(), before):
            shutil.rmtree(old, ignore_errors=True)
    return target / "current" / "venv"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("install", help="build the bundle the stack serves and point current at it")
    run.add_argument("--agent-url", required=True, help="the stack's /agent/ address, e.g. http://127.0.0.1/agent/")
    run.add_argument("--dir", required=True, type=Path, help="where the bundles and `current` live")
    run.add_argument("--uv", default="uv", help="the uv to build with")
    args = parser.parse_args(argv)
    try:
        venv = install(args.agent_url, args.dir.resolve(), uv=args.uv)
    except BundleRefusedError as exc:
        print(f"host runtime: {exc}", file=sys.stderr)
        return 1
    print(venv)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
