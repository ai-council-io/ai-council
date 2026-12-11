#!/usr/bin/env python3
"""Emit ``manifest.json`` for the council-agent toolkit bundle (T-VMU, RN-D25).

The manifest sits under ``/agent/`` next to what it describes and is the single
source of truth for "what is the latest toolkit, and how do I verify it":

  * ``runtime`` — the host-runtime archive (``host-runtime.tar.zst``): Python,
    the venv with council-agent, claude, Node, codex, gemini, the browser tool.
    The SAME archive the Council host's local agent runs; a VM downloads it from
    Council instead of building a venv from PyPI and fetching Node and the CLIs
    from the internet (RN-D10). ``sha256`` is the integrity gate the installer
    and the root updater check before unpacking it.
  * ``from_network`` — in place of ``runtime`` when Council serves no archive (the open
    build): the agent's wheels, its pinned third-party requirements and the runtime
    recipe, each with its sha256, from which the VM builds the same layout itself.
    Staged by ``scripts/_stage_agent_network_source.py``. A manifest carries one of
    the two, never both: the archive wins when it is there.
  * ``root_side`` — the ``council-agent-*`` scripts and units a VM installs as
    root (updater, boot guard, reaper), published for inspection.
  * ``bundle_id`` — a CONTENT-DERIVED id (``b`` + 12 hex of sha256 over the
    runtime and the root-side digests). Rebuild with identical inputs → the same
    id; change anything a VM installs → a fresh id, with no version bumping. This
    is what Council compares (installed on the VM vs latest) to show "update
    available".

Called by the ``ui/Dockerfile`` ``agent-files`` stage and by
``scripts/stage-agent-files.sh`` (the dev stand). Git metadata is
best-effort (absent inside a no-.git Docker context) and only feeds the cosmetic
``display_version`` — never the identity.

Pure stdlib; no third-party deps (it runs in minimal build stages).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

RUNTIME_NAME = "host-runtime.tar.zst"
# The release build leaves the Claude Code version the archive carries beside it.
# Named in the manifest so the bundle reads it from the ui image it ships, not from a
# file that exists only where the archive was built. Not part of the identity: it is
# a fact about the archive, already hashed through the archive itself.
CLAUDE_VERSION_NAME = "claude-version.txt"
# Without the archive (the open build) a VM builds the runtime itself from the network, out
# of the pieces scripts/_stage_agent_network_source.py stages under the same names.
REQUIREMENTS_NAME = "agent-requirements.txt"
RECIPE_NAME = "agent-runtime-recipe.tar.gz"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(repo_root: Path, args: list[str]) -> str:
    """Run a git command, returning stripped stdout or "" on any failure.

    Best-effort — a Docker build context without ``.git`` (or a host
    without git) just yields empty strings, and the manifest falls back
    to ``bundle_id`` for display.  Never raises.
    """
    try:
        out = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", "-C", str(repo_root), *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    return out.stdout.strip()


def _derive_bundle_id(digests: list[str]) -> str:
    """Content-address the bundle: ``b`` + 12 hex of sha256 over the SORTED
    digests, so the id does not depend on the order files were found in."""
    joined = "".join(sorted(digests))
    digest = hashlib.sha256(joined.encode("ascii")).hexdigest()
    return "b" + digest[:12]


def _entry(path: Path) -> dict:
    return {
        "filename": path.name,
        "url": f"/agent/{path.name}",
        "sha256": _sha256(path),
        "size": path.stat().st_size,
    }


# Root-side artefacts: the reaper, the updater and its units, the boot guard —
# every regular `council-agent-*` file. A symlink names a file already hashed.
def _root_side_entries(artifact_dir: Path) -> list[dict]:
    return [
        _entry(path)
        for path in sorted(artifact_dir.glob("council-agent-*"))
        if path.is_file() and not path.is_symlink()
    ]


def _runtime_source(runtime_path: Path) -> tuple[str, dict, list[str]]:
    """The archive: ``("runtime", entry, digests)``."""
    entry = _entry(runtime_path)
    version_file = runtime_path.parent / CLAUDE_VERSION_NAME
    entry["claude_code"] = (
        version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else ""
    )
    return "runtime", entry, [entry["sha256"]]


def _network_source(artifact_dir: Path, runtime_path: Path) -> tuple[str, dict, list[str]]:
    """No archive: the pieces ``_stage_agent_network_source.py`` staged, all of them or none."""
    wheels = sorted(p for p in artifact_dir.glob("*.whl") if p.is_file())
    requirements = artifact_dir / REQUIREMENTS_NAME
    recipe = artifact_dir / RECIPE_NAME
    missing = [
        name for name, present in (
            ("wheels (*.whl)", bool(wheels)),
            (REQUIREMENTS_NAME, requirements.is_file()),
            (RECIPE_NAME, recipe.is_file()),
        ) if not present
    ]
    if missing:
        raise FileNotFoundError(
            f"agent runtime not found: {runtime_path}, and the network source is incomplete: "
            f"missing {', '.join(missing)}",
        )
    section = {
        "wheels": [_entry(p) for p in wheels],
        "requirements": _entry(requirements),
        "recipe": _entry(recipe),
    }
    digests = [w["sha256"] for w in section["wheels"]]
    return "from_network", section, [*digests, section["requirements"]["sha256"], section["recipe"]["sha256"]]


def build_manifest(
    artifact_dir: Path,
    *,
    runtime: str = RUNTIME_NAME,
    repo_root: Path,
    built_at: str | None = None,
) -> dict:
    """Build the manifest dict (no I/O beyond reading the files + git).

    The archive wins when it is there; the network source is read only without it.
    """
    runtime_path = artifact_dir / runtime
    source_key, source, source_digests = (
        _runtime_source(runtime_path) if runtime_path.is_file()
        else _network_source(artifact_dir, runtime_path)
    )

    # ``bundle_id`` answers "did anything we install change", so it hashes
    # everything a VM installs: the runtime (or the pieces it is built from) AND
    # the root-side scripts and units. Hashing only the agent's code (as until
    # 2026-07-31) left a fix to the updater or the reaper unshippable.
    root_side = _root_side_entries(artifact_dir)
    bundle_id = _derive_bundle_id(source_digests + [r["sha256"] for r in root_side])

    git = _git_fields(repo_root)
    return {
        "schema_version": 3,
        "bundle_id": bundle_id,
        "display_version": f"{git['describe']} ({bundle_id})" if git["describe"] else bundle_id,
        "git": git,
        "built_at": built_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source_key: source,
        # Published for inspection, not consumed by the updater: it fetches the
        # root-side family by name because it installs each to a different place
        # with different permissions. Listing them makes "what is in this bundle"
        # answerable from the manifest alone, which is how the id can be checked.
        "root_side": root_side,
    }


def _git_fields(repo_root: Path) -> dict:
    describe = _git(repo_root, ["describe", "--tags", "--always", "--dirty"])
    commit = _git(repo_root, ["rev-parse", "HEAD"])
    dirty = describe.endswith("-dirty") or bool(
        _git(repo_root, ["status", "--porcelain"]),
    )
    return {"describe": describe, "commit": commit, "dirty": dirty}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact-dir",
        required=True,
        help="Directory holding the runtime archive; manifest.json is written here.",
    )
    parser.add_argument(
        "--runtime", default=RUNTIME_NAME, help="Basename of the runtime archive.",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repo root for git metadata (default: parent of this script's dir).",
    )
    parser.add_argument(
        "--built-at",
        default=None,
        help="Override the built_at timestamp (ISO-8601); default = now (UTC).",
    )
    args = parser.parse_args(argv)

    artifact_dir = Path(args.artifact_dir).resolve()
    repo_root = (
        Path(args.repo_root).resolve()
        if args.repo_root
        else Path(__file__).resolve().parent.parent
    )
    manifest = build_manifest(
        artifact_dir, runtime=args.runtime, repo_root=repo_root, built_at=args.built_at,
    )
    out_path = artifact_dir / "manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    sys.stderr.write(
        f"[emit-agent-manifest] wrote {out_path} "
        f"(bundle_id={manifest['bundle_id']})\n",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
