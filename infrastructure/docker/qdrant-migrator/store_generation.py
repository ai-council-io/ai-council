#!/usr/bin/env python3
"""Carry the Qdrant store across an incompatible server version, from inside `compose up`.

WHY THIS EXISTS
---------------
Qdrant guarantees storage compatibility across ONE minor version. Start a newer
server on an older store and it panics during collection load and crash-loops,
taking vector-service and every analysis with it. Postgres migrates itself on
boot (Alembic); Qdrant has no such mechanism, so the stack has to move the data.

That logic used to live only in the distribution installer, which meant the
`docker compose pull && up -d` path — how the production host actually deploys —
was protected by nothing but a comment. On 2026-08-16 it wasn't.

THE MECHANISM: A VERSIONED STORAGE PATH
---------------------------------------
`QDRANT__STORAGE__STORAGE_PATH` points at `/qdrant/storage/<generation>`. A
server version that cannot read the previous layout is given an EMPTY generation
directory beside it, and the points are carried over logically by
``qdrant_migrate.py`` (export from the old server → import into the new one →
verify by SHA-256 over every point).

Nothing is ever deleted. The previous generation IS the rollback point: it costs
no extra disk, no copy, and no `rm -rf` racing a container that is still running.
Rolling back is one variable — put `AI_COUNCIL_QDRANT_STORE_GEN` back and bring
the stack up.

WHEN THE EXPORT CAN BE TAKEN — AND WHY THE ORDER IS NOT COSMETIC
----------------------------------------------------------------
Only the OLD server can read its own store, so the export has to happen while it
is still running. That rules out one obvious wiring, and it was MEASURED rather
than reasoned about: a `qdrant-preflight` declared only as a dependency of
`qdrant` runs with the old container already destroyed, because compose removes
a container whose image changed during its CREATE phase, before it starts
anything at all. Observed directly:

    Container qdrant-preflight  Created
    Container qdrant            Recreate      <-- old server dies here
    Container qdrant            Recreated
    Container qdrant-preflight  Starting      <-- gate runs; nothing to export from

So the deploy brings the preflight up BY NAME first, while the previous stack is
untouched. EVERY channel that starts the stack does it — `scripts/deploy-stack.sh`,
and the offline bundle's installer, on an upgrade AND on a plain install (a "fresh"
install is a statement about the installer's bookkeeping, never about the disk):

    compose up --exit-code-from qdrant-preflight ... qdrant-preflight
    compose up -d                      # qdrant on the empty generation, then restore

`--exit-code-from`, never `up -d` for the gate itself: detached returns the moment
the container starts, so the stack comes up on top of an export still running, and
the refusal never reaches the operator's terminal.

The dependency edge stays anyway, and earns its keep as the SAFETY NET: a bare
`docker compose up -d` on a store this version cannot open makes the gate refuse,
so compose never recreates qdrant and the old container goes on serving. A missed
step becomes a stopped deploy instead of a crash-loop.

TWO ENTRY POINTS
    store_generation.py preflight   # decide, and export if needed
    store_generation.py restore     # after qdrant is healthy: import, verify, stamp

Standard library only, like ``qdrant_migrate.py`` next to it: this image is
deliberately thin and an air-gapped host is not asked for pip.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# The tool that does the actual data movement. Copied in beside this file so the
# two always ship together; there is no second copy anywhere.
MIGRATE_TOOL = Path(__file__).resolve().parent / "qdrant_migrate.py"

# Written into a generation directory by `restore` once a server has actually
# opened it. This is what lets a later deploy know who owns the store without a
# running server to ask — the difference between a precise refusal and a guess.
STAMP_FILENAME = ".ai-council-qdrant-version"

PENDING_FILENAME = "pending.json"

NOOP = "noop"
EXPORT = "export"
REFUSE = "refuse"

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")


@dataclass(frozen=True)
class GenerationState:
    """Everything the decision depends on, and nothing else.

    Kept separate from the filesystem and the network so the decision table is a
    pure function — the branches below are the ones an operator meets at 2am, and
    they are worth testing without a docker daemon.
    """

    target_version: str
    target_generation: str
    target_has_data: bool
    target_stamp: str | None
    other_generations_with_data: tuple[str, ...]
    running_version: str | None


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str


def say(message: str) -> None:
    """Unbuffered progress: this runs for minutes with its output going to `compose logs`."""
    print(message, flush=True)


# ---------------------------------------------------------------------------
# version arithmetic
# ---------------------------------------------------------------------------

def _parse(version: str) -> tuple[int, int] | None:
    match = _VERSION_RE.match((version or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def within_one_minor(current: str, target: str) -> bool:
    """Can a `target` server open a store written by `current`?

    Qdrant's own rule (https://qdrant.tech/documentation/upgrades/): same major,
    at most one minor forward. A version that will not parse answers False — an
    unreadable version is not evidence of compatibility, and guessing wrong here
    is the crash-loop this whole module exists to prevent.
    """
    left, right = _parse(current), _parse(target)
    if left is None or right is None:
        return False
    if left[0] != right[0]:
        return False
    return 0 <= right[1] - left[1] <= 1


# ---------------------------------------------------------------------------
# reading the store off disk
# ---------------------------------------------------------------------------

def generation_has_data(generation_dir: Path) -> bool:
    """True when a generation holds at least one collection.

    An empty ``collections/`` is what qdrant leaves behind on a fresh boot, so
    the directory existing proves nothing — its contents do.
    """
    collections = generation_dir / "collections"
    if not collections.is_dir():
        return False
    return any(collections.iterdir())


def populated_generations(storage_root: Path, target_generation: str) -> tuple[str, ...]:
    """Generations holding data, excluding the target. `""` is the legacy layout.

    Deployments that predate this gate keep their store directly at the storage
    root, so that has to be discovered as a generation too — it is precisely the
    case that needs migrating.

    A directory counts as a generation only if it looks like one (it has its own
    ``collections/``), which is why ``storage/collections`` itself is never
    mistaken for a sibling generation.
    """
    found: list[str] = []
    if target_generation != "" and generation_has_data(storage_root):
        found.append("")
    for child in sorted(storage_root.iterdir()) if storage_root.is_dir() else []:
        if not child.is_dir() or child.name == target_generation:
            continue
        if generation_has_data(child):
            found.append(child.name)
    return tuple(found)


def read_stamp(generation_dir: Path) -> str | None:
    """The version that last opened this generation, or None if we cannot tell.

    Anything unreadable — missing, truncated, hand-edited, not a version — reads
    as None so the caller falls through to asking a live server rather than
    acting on a wrong answer.
    """
    path = generation_dir / STAMP_FILENAME
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return raw if _parse(raw) else None


def write_stamp(generation_dir: Path, version: str) -> None:
    generation_dir.mkdir(parents=True, exist_ok=True)
    (generation_dir / STAMP_FILENAME).write_text(version + "\n", encoding="utf-8")


def _tree_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


# ---------------------------------------------------------------------------
# asking the live server
# ---------------------------------------------------------------------------

def probe_version(url: str, attempts: int = 3, delay_s: float = 2.0) -> str | None:
    """The version of whatever answers `url`, or None if nothing does.

    A few short attempts rather than one: on an upgrade the old container is
    already up and answers immediately, but a stack that is mid-start deserves a
    moment. Kept short on purpose — a fresh install has nothing to answer and
    must not pay for the wait twice.
    """
    root = url.rstrip("/") + "/"
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(root, method="GET")  # noqa: S310 — operator-supplied
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
                version = str(json.loads(response.read()).get("version", "")).strip()
                return version or None
        except (OSError, urllib.error.HTTPError, ValueError):
            if attempt + 1 < attempts:
                time.sleep(delay_s)
    return None


# ---------------------------------------------------------------------------
# the decision
# ---------------------------------------------------------------------------

def decide(state: GenerationState) -> Decision:
    """What `compose up` should do about the store, given what we can observe."""
    if state.target_has_data:
        # Someone already owns this generation. The stamp is authoritative; a
        # live server is the fallback for stores written before stamps existed.
        owner = state.target_stamp or state.running_version
        if owner is None:
            return Decision(NOOP, (
                f"generation '{state.target_generation}' holds data written by an unknown "
                f"version and nothing is answering to ask. Proceeding — this is how the "
                f"stack behaved before the gate existed, and qdrant-restore will stamp the "
                f"generation on the next healthy boot."
            ))
        if within_one_minor(owner, state.target_version):
            return Decision(NOOP, (
                f"generation '{state.target_generation}' was written by qdrant {owner}; "
                f"{state.target_version} opens it directly."
            ))
        return Decision(REFUSE, (
            f"generation '{state.target_generation}' was written by qdrant {owner} and "
            f"qdrant {state.target_version} CANNOT open it — it would panic during collection "
            f"load and crash-loop.\n"
            f"\n"
            f"Give the new version its own generation so the data can be carried across:\n"
            f"  set AI_COUNCIL_QDRANT_STORE_GEN to a new value (e.g. the next g<N>) in .env,\n"
            f"  then `docker compose up -d` again with the OLD stack still running.\n"
            f"\n"
            f"The existing store is untouched and stays exactly where it is.\n"
            f"Do NOT edit shard_key_mapping.json to get past the panic: it makes qdrant "
            f"start, report every collection green, and serve a store that has silently "
            f"lost 99% of its points."
        ))

    if not state.other_generations_with_data:
        return Decision(NOOP, (
            f"generation '{state.target_generation}' is empty and there is no earlier store — "
            f"fresh install, nothing to carry over."
        ))

    if state.running_version is None:
        return Decision(REFUSE, (
            f"generation '{state.target_generation}' is empty, but an earlier store exists "
            f"({', '.join(g or '<legacy layout>' for g in state.other_generations_with_data)}) "
            f"and no qdrant is answering — the old server is the only thing that can read it.\n"
            f"\n"
            f"Bring the PREVIOUS release up once so the store can be exported, then deploy "
            f"again. Failing that, move the data by hand with qdrant_migrate.py "
            f"(export --url <old server> --out DIR, then import/verify against the new one).\n"
            f"\n"
            f"Starting empty was not chosen for you: an empty new generation beside an intact "
            f"old one looks healthy and answers every query with nothing."
        ))

    return Decision(EXPORT, (
        f"generation '{state.target_generation}' is empty and qdrant {state.running_version} "
        f"is still serving an earlier store "
        f"({', '.join(g or '<legacy layout>' for g in state.other_generations_with_data)}). "
        f"Exporting now, while the only server that can read it is still up."
    ))


# ---------------------------------------------------------------------------
# runtime
# ---------------------------------------------------------------------------

def _env() -> tuple[str, str, Path, Path]:
    url = os.environ.get("AI_COUNCIL_QDRANT_URL", "http://qdrant:6333")
    target_version = os.environ.get("AI_COUNCIL_QDRANT_TARGET_VERSION", "").strip()
    storage_root = Path(os.environ.get("AI_COUNCIL_QDRANT_STORAGE_ROOT", "/storage"))
    migration_dir = Path(os.environ.get("AI_COUNCIL_QDRANT_MIGRATION_DIR", "/migration"))
    return url, target_version, storage_root, migration_dir


def _generation() -> str:
    return os.environ.get("AI_COUNCIL_QDRANT_STORE_GEN", "").strip()


def _run_tool(*args: str) -> int:
    """Run qdrant_migrate.py with its output going straight to `compose logs`."""
    return subprocess.run([sys.executable, str(MIGRATE_TOOL), *args], check=False).returncode


def _pending_path(migration_dir: Path) -> Path:
    return migration_dir / PENDING_FILENAME


def _read_pending(migration_dir: Path) -> dict[str, str] | None:
    try:
        loaded = json.loads(_pending_path(migration_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _staged_dump(migration_dir: Path, generation: str) -> Path | None:
    """A COMPLETE dump waiting for this generation, or None.

    Completeness is the manifest: qdrant_migrate.py writes it last, after it has
    checked every collection's scrolled count against an exact count. A dump
    directory without one is a dump that did not finish.
    """
    pending = _read_pending(migration_dir)
    if not pending or pending.get("generation") != generation:
        return None
    dump = Path(pending.get("dump", ""))
    return dump if (dump / "manifest.json").exists() else None


def cmd_preflight() -> int:
    url, target_version, storage_root, migration_dir = _env()
    generation = _generation()
    if not target_version:
        say("! AI_COUNCIL_QDRANT_TARGET_VERSION is unset — cannot reason about the store. "
            "Letting the stack start; set it beside the qdrant image pin.")
        return 0

    target_dir = storage_root / generation if generation else storage_root
    state = GenerationState(
        target_version=target_version,
        target_generation=generation,
        target_has_data=generation_has_data(target_dir),
        target_stamp=read_stamp(target_dir),
        other_generations_with_data=populated_generations(storage_root, generation),
        running_version=probe_version(url),
    )

    say(f"qdrant store gate: target {target_version} in generation "
        f"'{generation or '<legacy layout>'}'; "
        f"running server: {state.running_version or 'none'}")

    # Checked BEFORE the decision, not after, and this ordering is load-bearing.
    #
    # A deploy runs this twice: once on its own (`compose up -d qdrant-preflight`,
    # while the old server still lives and the dump is taken) and once more as
    # `qdrant`'s dependency during the full `compose up`. By that second run the
    # old container is gone — compose removes a container whose image changed in
    # its CREATE phase, before it starts anything — so `decide` would see a
    # populated old generation with nothing answering and refuse the very deploy
    # that is already correctly under way.
    #
    # A marker can only exist once an export finished whole: qdrant_migrate.py
    # aborts an incomplete dump rather than writing one. So this is also what
    # makes a retried deploy cheap instead of re-exporting.
    staged = _staged_dump(migration_dir, generation)
    if staged is not None:
        say(f"OK — a complete dump for this generation is already staged at {staged}; "
            f"qdrant-restore will load it once the new server is healthy")
        return 0

    decision = decide(state)
    if decision.action == NOOP:
        say(f"OK — {decision.reason}")
        return 0
    if decision.action == REFUSE:
        print(f"\nQDRANT STORE GATE REFUSED THE UPGRADE\n\n{decision.reason}\n", file=sys.stderr)
        return 1

    say(decision.reason)

    needed = sum(_tree_size(storage_root / g if g else storage_root)
                 for g in state.other_generations_with_data)
    migration_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(migration_dir).free
    if free < needed:
        print(
            f"\nQDRANT STORE GATE REFUSED THE UPGRADE\n\n"
            f"not enough room to stage the dump: the existing store is {needed // 1024 // 1024} MB "
            f"and {migration_dir} has {free // 1024 // 1024} MB free.\n"
            f"Free space (or point AI_COUNCIL_QDRANT_MIGRATION_DIR at a larger filesystem) and "
            f"deploy again. Nothing has been touched.\n",
            file=sys.stderr,
        )
        return 1

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    dump = migration_dir / f"dump-{generation or 'legacy'}-{stamp}"
    rc = _run_tool("export", "--url", url, "--out", str(dump))
    if rc != 0:
        print(
            f"\nQDRANT STORE GATE REFUSED THE UPGRADE\n\n"
            f"the export failed (exit {rc}). The stack has NOT been touched and the old "
            f"store is exactly as it was — the old server is still the one running.\n",
            file=sys.stderr,
        )
        return 1

    _pending_path(migration_dir).write_text(
        json.dumps({"generation": generation, "dump": str(dump),
                    "source_version": state.running_version or "unknown",
                    "target_version": target_version}, indent=2),
        encoding="utf-8",
    )
    say(f"\nEXPORT STAGED at {dump} — qdrant {target_version} will start on an empty "
        f"generation and qdrant-restore will load it back in.")
    return 0


def cmd_restore() -> int:
    url, target_version, storage_root, migration_dir = _env()
    generation = _generation()
    target_dir = storage_root / generation if generation else storage_root

    live = probe_version(url, attempts=10, delay_s=3.0)
    if live is None:
        print("\nQDRANT RESTORE FAILED\n\nqdrant is not answering — cannot import or stamp.\n",
              file=sys.stderr)
        return 1

    pending = _read_pending(migration_dir)
    if pending and pending.get("generation") == generation:
        dump = Path(pending.get("dump", ""))
        say(f"restoring the staged dump from qdrant {pending.get('source_version')} "
            f"into qdrant {live}: {dump}")
        if _run_tool("import", "--url", url, "--in", str(dump)) != 0:
            print(
                "\nQDRANT RESTORE FAILED\n\n"
                "the import did not complete. vector-service is held down on purpose — a "
                "half-loaded store that answers queries is worse than one that does not.\n"
                "The previous generation is untouched: put AI_COUNCIL_QDRANT_STORE_GEN back "
                "to its old value and `docker compose up -d` to return to it.\n",
                file=sys.stderr,
            )
            return 1
        if _run_tool("verify", "--url", url, "--in", str(dump)) != 0:
            print(
                "\nQDRANT RESTORE FAILED VERIFICATION\n\n"
                "every point was re-hashed and the store does not match the dump. This is "
                "NOT a warning to click past — vector-service stays down.\n"
                "The previous generation is untouched: put AI_COUNCIL_QDRANT_STORE_GEN back "
                "to its old value and `docker compose up -d` to return to it.\n",
                file=sys.stderr,
            )
            return 1
        done = migration_dir / f"restored-{datetime.now(tz=UTC):%Y%m%d-%H%M%S}.json"
        _pending_path(migration_dir).rename(done)
        say(f"RESTORE COMPLETE and verified by content. Record kept at {done}")
        say("The previous generation is still on disk — remove it only once this "
            "deployment has proven itself.")

    # Always stamp: this is what lets the next deploy refuse precisely instead of
    # guessing, and it is the only place that knows a server really opened this
    # generation.
    write_stamp(target_dir, live)
    say(f"generation '{generation or '<legacy layout>'}' stamped as qdrant {live}")
    return 0


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("preflight", "restore"):
        print("usage: store_generation.py {preflight|restore}", file=sys.stderr)
        return 2
    return cmd_preflight() if sys.argv[1] == "preflight" else cmd_restore()


if __name__ == "__main__":
    sys.exit(main())
