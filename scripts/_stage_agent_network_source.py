#!/usr/bin/env python3
"""Stage what a VM needs to build the council-agent runtime from the network.

Used when Council serves no host-runtime archive (the open build). Three pieces go
under ``/agent/`` beside the root-side ``council-agent-*`` family, and
``_emit_agent_manifest.py`` names and hashes them as the manifest's ``from_network``:

  * a wheel of every workspace member in the agent's closure — its own code;
  * ``agent-requirements.txt`` — the third-party rest of that closure, exactly as
    ``uv.lock`` pins it, each pin with its hashes (``--require-hashes`` on the VM);
  * ``agent-runtime-recipe.tar.gz`` — ``infrastructure/agent-runtime-recipe``, the same
    recipe the archive is built with (Python, uv, the vendor CLIs, the browser tool).

The closure is that of the three programs the host-runtime archive carries:
``council-agent`` (what a VM runs), ``claude-bridge`` with its ``service`` extra and
``agent-job-worker``. A Council installed without a checkout builds its own host processes
from these same pieces (``scripts/host_runtime.py``, OC-7.11), as the paid build's host
runs them from the archive. ``uv export`` takes one package at a time, so the closure is
the union of one export per program, preserving the lock's environment markers.

Every piece must be a function of the source, or ``bundle_id`` moves on a rebuild of an
unchanged tree and every VM is offered an update that changes nothing. Hence the export is
rewritten in one spelling, the build backend is pinned, and the tarball carries no time,
owner or umask. It does NOT judge whether the pieces install: that is the VM's road.

Called by the ``agent-files`` stage of ``ui/Dockerfile`` and by ``scripts/stage-agent-files.sh``.
Pure stdlib; needs ``uv`` and, for the build backend, the network.
"""
from __future__ import annotations

import argparse
import gzip
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

AGENT_PACKAGE = "council-agent"
REQUIREMENTS_NAME = "agent-requirements.txt"
RECIPE_NAME = "agent-runtime-recipe.tar.gz"
RECIPE_DIR = "infrastructure/agent-runtime-recipe"
# The generator name and version land in every wheel's metadata, and `requires =
# ["hatchling"]` alone would take whatever is newest on the day of the build.
BUILD_BACKEND = "hatchling==1.33.0"

EXPORT_ARGS = ["export", "--frozen", "--no-dev", "--no-header", "--no-editable"]
# One export per program of the host runtime, with what it runs with (the bridge's server
# deps live behind its `service` extra).
PROGRAMS: tuple[tuple[str, ...], ...] = (
    ("--package", AGENT_PACKAGE),
    ("--package", "claude-bridge", "--extra", "service"),
    ("--package", "agent-job-worker"),
)


def _logical_lines(text: str) -> list[str]:
    """Join backslash continuations; drop comments and blank lines."""
    lines: list[str] = []
    pending = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not pending and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        lines.append(pending + stripped)
        pending = ""
    if pending.strip():
        lines.append(pending)
    return lines


def _render_pin(line: str) -> tuple[str, str]:
    """One pin as ``(requirement, text)`` in the one spelling this stager writes."""
    requirement, _, _ = line.partition("--hash=")
    requirement = " ".join(requirement.split())
    hashes = sorted(token for token in line.split() if token.startswith("--hash="))
    if not hashes:
        raise ValueError(f"{requirement}: pinned without a hash — the VM installs with --require-hashes")
    body = " \\\n".join([requirement, *(f"    {h}" for h in hashes)])
    return requirement.lower(), body


def split_export(text: str) -> tuple[list[str], str]:
    """``uv export --no-editable`` output, one export or several of one lock run together →
    (workspace member paths, requirements text)."""
    members: set[str] = set()
    pins: dict[str, dict[str, tuple[str, str]]] = {}
    for line in _logical_lines(text):
        if line.startswith("./"):
            members.add(line.split()[0])
            continue
        requirement, body = _render_pin(line)
        pin, _, marker = requirement.partition(";")
        name = pin.split("==")[0].strip()
        marker = marker.strip()
        variants = pins.setdefault(name, {})
        for existing_marker, existing in variants.items():
            if existing != (requirement, body) and (not marker or not existing_marker or marker == existing_marker):
                raise ValueError(f"{name} is pinned two ways: {existing[0]!r} and {requirement!r}")
        variants[marker] = (requirement, body)
    if not members:
        raise ValueError(f"the export of {AGENT_PACKAGE} names no workspace member to build")
    all_pins = sorted(pin for variants in pins.values() for pin in variants.values())
    requirements = "".join(body + "\n" for _, body in all_pins)
    return sorted(members), requirements


def _normalised(info: tarfile.TarInfo, executable: bool) -> tarfile.TarInfo:
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o755 if executable else 0o644
    return info


def write_recipe_tarball(recipe_dir: Path, dest: Path) -> None:
    """The recipe as a gzip tar whose bytes depend on file names and contents only."""
    files = sorted(
        p for p in recipe_dir.rglob("*") if p.is_file() and "__pycache__" not in p.parts
    )
    with (
        dest.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        for path in files:
            arcname = f"agent-runtime-recipe/{path.relative_to(recipe_dir).as_posix()}"
            info = _normalised(tar.gettarinfo(str(path), arcname), bool(path.stat().st_mode & 0o100))
            with path.open("rb") as fh:
                tar.addfile(info, fh)


def _run(cmd: list[str], cwd: Path) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        tail = proc.stderr.strip()[-2000:]
        raise RuntimeError(f"{' '.join(cmd)} failed (exit {proc.returncode}): {tail}")
    return proc.stdout


def export_closure(repo_root: Path, *, uv: str = "uv") -> str:
    """Every program's export of ``repo_root``'s lock, run together for ``split_export``."""
    return "".join(_run([uv, *EXPORT_ARGS, *program], repo_root) for program in PROGRAMS)


def stage(out: Path, *, repo_root: Path, uv: str = "uv") -> None:
    """Write the wheels, the requirements and the recipe tarball into ``out``."""
    members, requirements = split_export(export_closure(repo_root, uv=uv))
    (out / REQUIREMENTS_NAME).write_text(requirements)
    # Built aside and only the wheels moved: uv writes a `.gitignore` of its own into the
    # output directory, which would be served under /agent/ and, on the dev stand,
    # overwrite the tracked one of infrastructure/agent-artifacts.
    with tempfile.TemporaryDirectory() as tmp:
        constraint = Path(tmp) / "build-constraints.txt"
        constraint.write_text(BUILD_BACKEND + "\n")
        built = Path(tmp) / "wheels"
        built.mkdir()
        for member in members:
            _run(
                [uv, "build", "--wheel", "--build-constraints", str(constraint),
                 "--out-dir", str(built), member],
                repo_root,
            )
        for wheel in built.glob("*.whl"):
            shutil.move(wheel, out / wheel.name)
    wheels = sorted(out.glob("*.whl"))
    if len(wheels) != len(members):
        raise RuntimeError(f"built {len(wheels)} wheels for {len(members)} members: {members}")
    write_recipe_tarball(repo_root / RECIPE_DIR, out / RECIPE_NAME)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="Directory /agent/ is served from.")
    parser.add_argument(
        "--repo-root", default=str(Path(__file__).resolve().parent.parent),
        help="Workspace root holding uv.lock (default: parent of this script's dir).",
    )
    parser.add_argument("--uv", default="uv", help="The uv to export and build with.")
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    stage(out, repo_root=Path(args.repo_root).resolve(), uv=args.uv)
    sys.stderr.write(f"[stage-agent-network-source] staged {sorted(p.name for p in out.glob('*.whl'))}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
