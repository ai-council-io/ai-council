#!/usr/bin/env python3
"""Carry a PostgreSQL cluster across an incompatible server version, from inside `compose up`.

WHY THIS EXISTS
---------------
This is the Postgres twin of ``qdrant-migrator/store_generation.py``, and it
exists for the same reason that one does: the deploy path a production host
actually uses is ``docker compose pull && up -d``, so anything that protects data
across a version change has to live in the STACK, not in an installer that only
one of the two channels runs. On 2026-08-16 that lesson cost a production outage
on the Qdrant side.

PostgreSQL is in one way kinder than Qdrant and in one way harsher. Kinder: an
incompatible data directory makes the server refuse to start with an exact
message, rather than panic mid-load with data half open —

    FATAL:  database files are incompatible with server
    DETAIL: The data directory was initialized by PostgreSQL version 17,
            which is not compatible with this version 15.19.

(measured on postgres:15-alpine against a directory written by postgres:17-alpine,
2026-08-21; the directory was left untouched). Harsher: there is no supported way
back down at all. `pg_upgrade` only goes forward, so a DOWNGRADE — which is
exactly what the customer's approved-image list asks for, 17 → 15 — can only be
done by dumping logically and reloading.

THE MECHANISM: A VERSIONED DATA DIRECTORY
-----------------------------------------
``PGDATA`` points at ``/var/lib/postgresql/data/<generation>``. A server that
cannot open the previous layout is given an EMPTY generation directory beside it,
and the databases are carried over logically by ``pg_migrate.py`` (dump from the
old server → restore into the new one → verify row counts and checksums).

Verified against the real images before being designed around: the official entry
point creates the subdirectory, runs initdb into it, and leaves everything else in
the volume alone — the previous PostgreSQL 17 layout stayed intact at the volume
root while 15 came up in ``g1``.

Nothing is ever deleted. The previous generation IS the rollback point: it costs
no extra disk, no copy, and no `rm -rf` racing a container that is still running.
Rolling back is the previous release's image pin plus putting
``AI_COUNCIL_PG_STORE_GEN`` back — an empty value means the pre-generation layout
at the volume root, which is where every deployment that predates this mechanism
keeps its data.

There is no stamp file here, unlike the Qdrant gate. PostgreSQL writes its own:
``PG_VERSION`` in the data directory holds the major version that created it, so
the question "who owns this directory" is answerable without a running server and
without anything we maintain.

WHEN THE DUMP CAN BE TAKEN — AND WHY THE ORDER IS NOT COSMETIC
---------------------------------------------------------------
Only the OLD server can read its own data directory, so the dump has to happen
while it is still running. That rules out the obvious wiring, and it was MEASURED
on the Qdrant side rather than reasoned about: a preflight declared only as a
dependency of the server runs with the old container already destroyed, because
compose removes a container whose image changed during its CREATE phase, before
it starts anything at all.

So the deploy brings the preflight up BY NAME first, while the previous stack is
untouched. EVERY channel that starts the stack does it — ``scripts/deploy-stack.sh``,
and the offline bundle's installer, on an upgrade AND on a plain install (a "fresh"
install is a statement about the installer's bookkeeping, never about the disk):

    compose up --exit-code-from postgres-preflight ... postgres-preflight
    compose up -d

The dependency edge stays anyway and earns its keep as the SAFETY NET: a bare
``docker compose up -d`` on a data directory this version cannot open makes the
gate refuse, so compose never recreates the server and the old container goes on
serving. A missed step becomes a stopped deploy instead of an outage.

ORDERING AGAINST THE APPLICATION
--------------------------------
``postgres-restore`` must finish BEFORE anything that runs migrations touches the
database. Every service here creates its schema with Alembic on startup; against
an empty generation that would build a fresh schema, and the restore would then
refuse (correctly) because the database already holds tables. So the services
that used to wait on ``postgres-bootstrap`` now wait on the end of this chain.

TWO ENTRY POINTS
    pg_generation.py preflight   # decide, and dump if needed
    pg_generation.py restore     # after the new server is up: restore + verify

Standard library only, like the tool it drives.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# The tool that does the actual data movement. Copied in beside this file so the
# two always ship together; there is no second copy anywhere.
MIGRATE_TOOL = Path(__file__).resolve().parent / "pg_migrate.py"

#: Written by initdb, holds the major version of whatever created the directory.
#: PostgreSQL's own stamp — we neither write nor maintain it.
VERSION_FILENAME = "PG_VERSION"

PENDING_FILENAME = "pending.json"

NOOP = "noop"
EXPORT = "export"
REFUSE = "refuse"


@dataclass(frozen=True)
class GenerationState:
    """Everything the decision depends on, and nothing else.

    Kept separate from the filesystem and the network so the decision table is a
    pure function — these are the branches an operator meets at 2am, and they are
    worth testing without a docker daemon.
    """

    target_major: int
    target_generation: str
    target_major_on_disk: int | None
    other_generations_with_data: tuple[str, ...]
    running_major: int | None


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str


def say(message: str) -> None:
    """Unbuffered progress: this runs for minutes with its output going to `compose logs`."""
    print(message, flush=True)


# ---------------------------------------------------------------------------
# reading the volume
# ---------------------------------------------------------------------------

def read_major(generation_dir: Path) -> int | None:
    """The major version that created this data directory, or None if there isn't one.

    Anything unreadable — missing, truncated, hand-edited, not a number — reads as
    None, so the caller falls through to asking a live server rather than acting
    on a wrong answer.
    """
    try:
        raw = (generation_dir / VERSION_FILENAME).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    # "15" today; older majors used "9.6", and the part before the dot is the
    # one that decides compatibility.
    head = raw.split(".")[0]
    return int(head) if head.isdigit() else None


def generation_has_data(generation_dir: Path) -> bool:
    """True when a directory is a PostgreSQL data directory.

    ``PG_VERSION`` is the marker initdb writes first and the server checks first,
    so its presence is exactly the condition that decides whether a server will
    try to open this directory or initialise it.
    """
    return read_major(generation_dir) is not None


def populated_generations(storage_root: Path, target_generation: str) -> tuple[str, ...]:
    """Generations holding data, excluding the target. `""` is the legacy layout.

    Deployments that predate this gate keep their cluster directly at the volume
    root, so that has to be discovered as a generation too — it is precisely the
    case that needs migrating.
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

def probe_major(attempts: int = 3, delay_s: float = 2.0) -> int | None:
    """The major version of whatever answers on the libpq environment, or None.

    A few short attempts rather than one: on an upgrade the old container is
    already up and answers immediately, but a stack that is mid-start deserves a
    moment. Kept short on purpose — a fresh install has nothing to answer and must
    not pay for the wait twice.
    """
    env = dict(os.environ)
    env.setdefault("PGCONNECT_TIMEOUT", "5")
    for attempt in range(attempts):
        result = subprocess.run(  # noqa: S603 — fixed binary, no shell
            ["psql", "-tAc", "SHOW server_version_num", "-d", "postgres"],  # noqa: S607
            capture_output=True, text=True, check=False, env=env,
        )
        if result.returncode == 0 and result.stdout.strip().isdigit():
            return int(result.stdout.strip()) // 10000
        if attempt + 1 < attempts:
            time.sleep(delay_s)
    return None


# ---------------------------------------------------------------------------
# the decision
# ---------------------------------------------------------------------------

def decide(state: GenerationState) -> Decision:
    """What `compose up` should do about the cluster, given what we can observe."""
    if state.target_major_on_disk is not None:
        if state.target_major_on_disk == state.target_major:
            return Decision(NOOP, (
                f"generation '{state.target_generation or '<legacy layout>'}' was written by "
                f"PostgreSQL {state.target_major_on_disk}; this release runs "
                f"{state.target_major} and opens it directly."
            ))
        return Decision(REFUSE, (
            f"generation '{state.target_generation or '<legacy layout>'}' was written by "
            f"PostgreSQL {state.target_major_on_disk} and PostgreSQL {state.target_major} "
            f"CANNOT open it — the server refuses to start with\n"
            f"  FATAL: database files are incompatible with server\n"
            f"\n"
            f"Give the new version its own generation so the databases can be carried across:\n"
            f"  set AI_COUNCIL_PG_STORE_GEN to a new value (e.g. the next g<N>) in .env,\n"
            f"  then deploy again with the OLD stack still running.\n"
            f"\n"
            f"The existing cluster is untouched and stays exactly where it is."
        ))

    if not state.other_generations_with_data:
        return Decision(NOOP, (
            f"generation '{state.target_generation or '<legacy layout>'}' is empty and there is no "
            f"earlier cluster — fresh install, nothing to carry over."
        ))

    if state.running_major is None:
        return Decision(REFUSE, (
            f"generation '{state.target_generation or '<legacy layout>'}' is empty, but an earlier "
            f"cluster exists "
            f"({', '.join(g or '<legacy layout>' for g in state.other_generations_with_data)}) "
            f"and no PostgreSQL is answering — the old server is the only thing that can read it.\n"
            f"\n"
            f"Bring the PREVIOUS release up once so the databases can be dumped, then deploy "
            f"again. Failing that, move the data by hand with pg_migrate.py "
            f"(export --out DIR against the old server, then import/verify against the new one).\n"
            f"\n"
            f"Starting empty was not chosen for you: an empty new generation beside an intact old "
            f"one looks perfectly healthy and serves an application with no data in it."
        ))

    return Decision(EXPORT, (
        f"generation '{state.target_generation or '<legacy layout>'}' is empty and PostgreSQL "
        f"{state.running_major} is still serving an earlier cluster "
        f"({', '.join(g or '<legacy layout>' for g in state.other_generations_with_data)}). "
        f"Dumping now, while the only server that can read it is still up."
    ))


# ---------------------------------------------------------------------------
# runtime
# ---------------------------------------------------------------------------

def _env() -> tuple[int | None, Path, Path]:
    raw = os.environ.get("AI_COUNCIL_PG_TARGET_MAJOR", "").strip()
    target_major = int(raw) if raw.isdigit() else None
    storage_root = Path(os.environ.get("AI_COUNCIL_PG_STORAGE_ROOT", "/storage"))
    migration_dir = Path(os.environ.get("AI_COUNCIL_PG_MIGRATION_DIR", "/migration"))
    return target_major, storage_root, migration_dir


def _generation() -> str:
    return os.environ.get("AI_COUNCIL_PG_STORE_GEN", "").strip()


def _label() -> str:
    """What this cluster is called in the logs — one image serves several."""
    return os.environ.get("AI_COUNCIL_PG_LABEL", "postgres")


def _run_tool(*args: str) -> int:
    """Run pg_migrate.py with its output going straight to `compose logs`."""
    return subprocess.run(  # noqa: S603 — fixed interpreter and path
        [sys.executable, str(MIGRATE_TOOL), *args], check=False,
    ).returncode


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

    Completeness is the manifest: pg_migrate.py writes it last, after every
    database has been dumped and counted. A dump directory without one is a dump
    that did not finish.
    """
    pending = _read_pending(migration_dir)
    if not pending or pending.get("generation") != generation:
        return None
    dump = Path(pending.get("dump", ""))
    return dump if (dump / "manifest.json").exists() else None


def cmd_preflight() -> int:
    target_major, storage_root, migration_dir = _env()
    generation = _generation()
    label = _label()
    if target_major is None:
        say(f"! [{label}] AI_COUNCIL_PG_TARGET_MAJOR is unset or not a number — cannot reason "
            f"about the cluster. Letting the stack start; set it beside the postgres image pin.")
        return 0

    target_dir = storage_root / generation if generation else storage_root
    state = GenerationState(
        target_major=target_major,
        target_generation=generation,
        target_major_on_disk=read_major(target_dir),
        other_generations_with_data=populated_generations(storage_root, generation),
        running_major=probe_major(),
    )

    say(f"[{label}] cluster gate: target PostgreSQL {target_major} in generation "
        f"'{generation or '<legacy layout>'}'; "
        f"running server: {state.running_major or 'none'}")

    # Checked BEFORE the decision, not after, and this ordering is load-bearing.
    #
    # A deploy runs this twice: once on its own (`compose up postgres-preflight`,
    # while the old server still lives and the dump is taken) and once more as the
    # server's dependency during the full `compose up`. By that second run the old
    # container is gone — compose removes a container whose image changed in its
    # CREATE phase, before it starts anything — so `decide` would see a populated
    # old generation with nothing answering and refuse the very deploy that is
    # already correctly under way.
    #
    # A marker can only exist once an export finished whole: pg_migrate.py writes
    # the manifest last. So this is also what makes a retried deploy cheap instead
    # of re-dumping.
    staged = _staged_dump(migration_dir, generation)
    if staged is not None:
        say(f"[{label}] OK — a complete dump for this generation is already staged at {staged}; "
            f"the restore will load it once the new server is up")
        return 0

    decision = decide(state)
    if decision.action == NOOP:
        say(f"[{label}] OK — {decision.reason}")
        return 0
    if decision.action == REFUSE:
        print(f"\n[{label}] POSTGRES CLUSTER GATE REFUSED THE DEPLOY\n\n{decision.reason}\n",
              file=sys.stderr)
        return 1

    say(f"[{label}] {decision.reason}")

    # A logical dump is normally far smaller than the data directory it came
    # from, so this is a deliberately pessimistic floor: running out of room
    # halfway through an export is a wasted deploy window with the old server
    # still up, which is the cheapest possible moment to find out instead.
    needed = sum(_tree_size(storage_root / g if g else storage_root)
                 for g in state.other_generations_with_data)
    migration_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(migration_dir).free
    if free < needed:
        print(
            f"\n[{label}] POSTGRES CLUSTER GATE REFUSED THE DEPLOY\n\n"
            f"not enough room to stage the dump: the existing cluster is "
            f"{needed // 1024 // 1024} MB and {migration_dir} has {free // 1024 // 1024} MB free.\n"
            f"Free space (or point AI_COUNCIL_PG_MIGRATION_DIR at a larger filesystem) and deploy "
            f"again. Nothing has been touched.\n",
            file=sys.stderr,
        )
        return 1

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    dump = migration_dir / f"dump-{generation or 'legacy'}-{stamp}"
    rc = _run_tool("export", "--out", str(dump))
    if rc != 0:
        print(
            f"\n[{label}] POSTGRES CLUSTER GATE REFUSED THE DEPLOY\n\n"
            f"the dump failed (exit {rc}). The stack has NOT been touched and the old cluster is "
            f"exactly as it was — the old server is still the one running.\n",
            file=sys.stderr,
        )
        return 1

    _pending_path(migration_dir).write_text(
        json.dumps({"generation": generation, "dump": str(dump),
                    "source_major": state.running_major or "unknown",
                    "target_major": target_major}, indent=2),
        encoding="utf-8",
    )
    say(f"\n[{label}] DUMP STAGED at {dump} — PostgreSQL {target_major} will start on an empty "
        f"generation and the restore will load it back in.")
    return 0


def cmd_restore() -> int:
    _target_major, _storage_root, migration_dir = _env()
    generation = _generation()
    label = _label()

    live = probe_major(attempts=20, delay_s=3.0)
    if live is None:
        print(f"\n[{label}] POSTGRES RESTORE FAILED\n\nPostgreSQL is not answering — cannot "
              f"restore.\n", file=sys.stderr)
        return 1

    pending = _read_pending(migration_dir)
    if not pending or pending.get("generation") != generation:
        say(f"[{label}] nothing staged for generation '{generation or '<legacy layout>'}' — "
            f"nothing to restore.")
        return 0

    dump = Path(pending.get("dump", ""))
    say(f"[{label}] restoring the staged dump from PostgreSQL {pending.get('source_major')} "
        f"into PostgreSQL {live}: {dump}")
    if _run_tool("import", "--in", str(dump)) != 0:
        print(
            f"\n[{label}] POSTGRES RESTORE FAILED\n\n"
            f"the restore did not complete. Dependent services are held down on purpose — an "
            f"application that starts against a half-restored database writes into it.\n"
            f"The previous generation is untouched: put AI_COUNCIL_PG_STORE_GEN back to its old "
            f"value, redeploy the previous release, and it serves again.\n",
            file=sys.stderr,
        )
        return 1
    if _run_tool("verify", "--in", str(dump)) != 0:
        print(
            f"\n[{label}] POSTGRES RESTORE FAILED VERIFICATION\n\n"
            f"every table was re-counted and re-checksummed and the cluster does not match the "
            f"dump. This is NOT a warning to click past — dependent services stay down.\n"
            f"The previous generation is untouched: put AI_COUNCIL_PG_STORE_GEN back to its old "
            f"value, redeploy the previous release, and it serves again.\n",
            file=sys.stderr,
        )
        return 1

    done = migration_dir / f"restored-{datetime.now(tz=UTC):%Y%m%d-%H%M%S}.json"
    _pending_path(migration_dir).rename(done)
    say(f"[{label}] RESTORE COMPLETE and verified. Record kept at {done}")
    say(f"[{label}] The previous generation is still on disk — remove it only once this "
        f"deployment has proven itself.")
    return 0


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("preflight", "restore"):
        print("usage: pg_generation.py {preflight|restore}", file=sys.stderr)
        return 2
    return cmd_preflight() if sys.argv[1] == "preflight" else cmd_restore()


if __name__ == "__main__":
    sys.exit(main())
