#!/usr/bin/env python3
"""Version-independent PostgreSQL migration: dump every database out, load it back in.

WHY THIS EXISTS
---------------
PostgreSQL's on-disk format is tied to the major version and only ever moves
FORWARD (`pg_upgrade`). Start PostgreSQL 15 on a data directory PostgreSQL 17
wrote and it refuses outright:

    FATAL:  database files are incompatible with server
    DETAIL: The data directory was initialized by PostgreSQL version 17,
            which is not compatible with this version 15.

That refusal is honest — nothing is corrupted — but it is also the end of the
deploy, and the vendor offers no path back down. The only way across is a LOGICAL
dump: read with the version already running, write with the version being
shipped. Exactly what ``qdrant_migrate.py`` does next door, for exactly the same
reason, and this tool is deliberately its twin.

THE ONE RULE THAT DECIDES THE DESIGN
------------------------------------
``pg_dump`` may be NEWER than the server it reads, never older — it aborts on a
version mismatch. So a 17 → 15 move cannot be taken with the 15 tooling that
ships in the target image: the dump needs pg_dump 17, and the migrator image
carries both clients. ``find_dump_bindir`` picks the binary by asking the SERVER
what it is rather than trusting a hardcoded path, so the same tool serves the
next move without an edit.

The restore is driven by the psql that came WITH that pg_dump, not by the
target's. A dump may contain meta-commands (`\\restrict`) that a psql older than
the pg_dump that wrote them does not understand, and pairing the client with the
dump costs nothing.

WHAT A PLAIN DUMP CARRIES ACROSS A DOWNGRADE, AND WHAT IT DOES NOT
------------------------------------------------------------------
pg_dump writes a preamble of `SET` statements, and a newer pg_dump names GUCs the
older server has never heard of (17 emits `SET transaction_timeout = 0;`, which
did not exist before 17). Under `ON_ERROR_STOP=1` — and it must be on — one
unknown GUC aborts the whole restore.

So the preamble is filtered against the TARGET's own ``pg_settings``: a `SET` of
a parameter this server does not have is dropped and reported. Nothing is
hardcoded and no list of versions is maintained anywhere — the target is asked.
That is the same principle that removed the per-minor image ladder from the
Qdrant migration: correctness must not depend on a list somebody remembers to
extend.

Databases are NOT created by `pg_dump --create`. Its `CREATE DATABASE` carries
locale clauses whose shape changed between 15 and 17 (`LOCALE_PROVIDER`,
`BUILTIN`) — precisely the dialect a downgrade trips on. The properties that
matter (owner, encoding, collation, ctype) are recorded in the manifest and the
`CREATE DATABASE` is issued from those.

VERIFICATION
------------
Per table: an exact `count(*)` and an ORDER-INDEPENDENT checksum — the sum of a
60-bit slice of each row's md5. Order-independent because there is no universal
row order; a sum rather than a digest over every row hash because that is
constant memory and one row on the wire instead of one per table row.

It is a check against accidental loss — a table that arrived short, a copy that
stopped early — not against a forger, and it is stated that way rather than
dressed up as a cryptographic proof. The transfer itself is protected by
`--single-transaction` + `ON_ERROR_STOP=1`: a restore that fails leaves the
database empty rather than half full.

Determinism of `row::text` across major versions is not assumed either. The GUCs
that decide how a value renders (`DateStyle`, `TimeZone`, `extra_float_digits`,
`bytea_output`, `IntervalStyle`) are pinned to the same values on both sides.

CONNECTING
----------
Through the standard libpq environment (`PGHOST`, `PGPORT`, `PGUSER`,
`PGPASSWORD`, `PGDATABASE`) — deliberately NOT a `--dsn` argument, which would
put the password in `ps` output and in every log line that echoes the command.

USAGE
    PGHOST=postgres PGUSER=council PGPASSWORD=… \\
        python3 pg_migrate.py export --out DIR
    PGHOST=postgres PGUSER=council PGPASSWORD=… \\
        python3 pg_migrate.py import --in DIR
    PGHOST=postgres PGUSER=council PGPASSWORD=… \\
        python3 pg_migrate.py verify --in DIR

Standard library only, like ``qdrant_migrate.py``: an air-gapped host is not
asked for pip, uv or psycopg. Everything goes through the `psql` / `pg_dump` /
`pg_dumpall` binaries already in the image.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

#: Pinned on BOTH sides before anything is hashed. These decide how a value
#: renders as text; a difference in any of them would make an identical table
#: look different across the migration.
DETERMINISM_GUCS = (
    "SET DateStyle = 'ISO, YMD'",
    "SET TimeZone = 'UTC'",
    "SET extra_float_digits = 3",
    "SET bytea_output = 'hex'",
    "SET IntervalStyle = 'postgres'",
)

#: The maintenance database every cluster has. Connecting here needs no knowledge
#: of what the deployment named its own databases.
MAINTENANCE_DB = "postgres"

#: Where a client can live: Alpine's `postgresqlNN-client` package installs into
#: /usr/libexec/postgresqlNN, Debian's into /usr/lib/postgresql/NN/bin, and the
#: official postgres image builds its own into /usr/local/bin.
#:
#: VERSIONED directories come first, and the Alpine pattern demands a digit
#: (`postgresql[0-9]*`) rather than any `postgresql*`. Both matter: Alpine also
#: has an UNVERSIONED /usr/libexec/postgresql holding `postgresql-common`
#: wrappers that resolve whichever version happens to be default, and
#: /usr/bin/pg_dump is a symlink into it. Running those works but means not
#: knowing which binary ran, and the whole point of this module is to be sure.
PG_BIN_GLOBS = ("/usr/libexec/postgresql[0-9]*", "/usr/lib/postgresql/*/bin", "/usr/local/bin", "/usr/bin")

#: The image's OWN client directory. Everything else was installed by the system
#: package manager and links against the system libpq.
#:
#: This distinction is not cosmetic: the official postgres image runs
#: `ldconfig /usr/local/lib`, so its own (older) libpq wins the lookup for any
#: binary that does not say otherwise, and Alpine's newer psql then dies at
#: startup with "Error relocating …: PQsetChunkedRowsMode: symbol not found".
#: Measured on postgres:15-alpine + postgresql17-client, 2026-08-21 — and it bit
#: psql while leaving pg_dump working, which is the worst possible shape: the
#: export succeeds and the restore fails.
IMAGE_OWN_BINDIR = "/usr/local/bin"


class MigrationError(RuntimeError):
    """Anything that means the migration must not be trusted."""


def say(message: str) -> None:
    """Print progress unbuffered — this runs for minutes into `compose logs`."""
    print(message, flush=True)


# ---------------------------------------------------------------------------
# running a client binary
# ---------------------------------------------------------------------------

def _env_for(binary: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("PGCONNECT_TIMEOUT", "10")
    if str(binary.parent) != IMAGE_OWN_BINDIR:
        env["LD_LIBRARY_PATH"] = "/usr/lib:" + env.get("LD_LIBRARY_PATH", "")
    return env


def _psql(sql: str, *, database: str = MAINTENANCE_DB, bindir: Path | None = None) -> list[list[str]]:
    """Run one statement string and return rows as lists of strings.

    `-tAF\\x1f` gives untitled, unaligned, unit-separator-delimited output, which
    parses without a CSV reader and cannot be confused by a value containing a
    comma or a pipe.
    """
    binary = (bindir / "psql") if bindir else Path("psql")
    command = [str(binary), "-tAF", "\x1f", "-v", "ON_ERROR_STOP=1", "-d", database, "-c", sql]
    result = subprocess.run(command, capture_output=True, text=True, check=False, env=_env_for(binary))
    if result.returncode != 0:
        msg = f"psql failed ({result.returncode}): {result.stderr.strip()[:500]}"
        raise MigrationError(msg)
    return [line.split("\x1f") for line in result.stdout.splitlines() if line]


#: Ends every statement batch sent to a held-open psql session, so the reader
#: knows where one statement's output stops without closing the connection.
_SENTINEL = "__ai_council_pg_migrate_eot__"


class SnapshotSession:
    """A psql session holding an open REPEATABLE READ transaction.

    It exists for ONE reason, and the reason was measured: the digests and the
    dump have to see the SAME rows. Taken separately they do not, and on a
    database that is still being written to they cannot. The temporal cluster
    made that concrete on 2026-08-22 — `history_node` was dumped with 202902 rows
    and counted at 202896, `cluster_membership` differed by content alone — and
    the migration was refused for data loss that had not happened. That is the
    worst failure mode a verifier has: real loss looks exactly the same, so
    nobody can tell the two apart, and the honest response to either is to
    disbelieve the tool.

    `pg_export_snapshot()` publishes this transaction's snapshot; `pg_dump
    --snapshot=<id>` adopts it. Both then read the database as it was at one
    instant, however busy it is, and the manifest describes the dump rather than
    the database it was taken from.
    """

    def __init__(self, database: str, *, bindir: Path | None = None) -> None:
        self._database = database
        binary = (bindir / "psql") if bindir else Path("psql")
        self._proc = subprocess.Popen(  # noqa: S603
            [str(binary), "-tAF", "\x1f", "-v", "ON_ERROR_STOP=1", "-q", "-d", database],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=_env_for(binary),
        )
        self.query("; ".join(DETERMINISM_GUCS))
        self.query("BEGIN ISOLATION LEVEL REPEATABLE READ")
        rows = self.query("SELECT pg_export_snapshot()")
        if not rows or not rows[0] or not rows[0][0]:
            msg = f"{database}: the server did not return an exported snapshot id"
            raise MigrationError(msg)
        self.snapshot = rows[0][0]

    def query(self, sql: str) -> list[list[str]]:
        """Run one statement batch in THIS session and return its rows."""
        stdin, stdout = self._proc.stdin, self._proc.stdout
        if stdin is None or stdout is None:  # pragma: no cover - Popen always gives pipes here
            msg = "psql session has no pipes"
            raise MigrationError(msg)
        stdin.write(f"{sql};\nSELECT '{_SENTINEL}';\n")
        stdin.flush()
        rows: list[list[str]] = []
        for line in stdout:
            stripped = line.rstrip("\n")
            if stripped == _SENTINEL:
                return rows
            if stripped:
                rows.append(stripped.split("\x1f"))
        # No sentinel means psql exited — under ON_ERROR_STOP that is the error.
        detail = (self._proc.stderr.read().strip()[:500] if self._proc.stderr else "")
        msg = f"{self._database}: psql session ended during `{sql[:80]}`: {detail}"
        raise MigrationError(msg)

    def close(self) -> None:
        proc = self._proc
        if proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write("COMMIT;\n\\q\n")
                proc.stdin.flush()
                proc.stdin.close()
            except (BrokenPipeError, ValueError):  # pragma: no cover - the session already died
                pass
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:  # pragma: no cover - psql does not normally hang on \q
            proc.kill()

    def __enter__(self) -> SnapshotSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _query(
    sql: str,
    *,
    database: str = MAINTENANCE_DB,
    bindir: Path | None = None,
    session: SnapshotSession | None = None,
) -> list[list[str]]:
    """Run a statement either in a held-open snapshot session or on its own."""
    if session is not None:
        return session.query(sql)
    return _psql(sql, database=database, bindir=bindir)


def _scalar(sql: str, *, database: str = MAINTENANCE_DB, bindir: Path | None = None) -> str:
    rows = _psql(sql, database=database, bindir=bindir)
    if not rows or not rows[0]:
        msg = f"expected one value from: {sql}"
        raise MigrationError(msg)
    return rows[0][0]


def server_major(*, bindir: Path | None = None) -> int:
    """The major version of whatever answers, e.g. 17."""
    return int(_scalar("SHOW server_version_num", bindir=bindir)) // 10000


# ---------------------------------------------------------------------------
# choosing the client
# ---------------------------------------------------------------------------

def _binary_major(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        out = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True, check=False, env=_env_for(path),
        )
    except OSError:
        return None
    match = re.search(r"\(PostgreSQL\)\s+(\d+)", out.stdout)
    return int(match.group(1)) if match else None


def _candidate_bindirs() -> list[Path]:
    found: list[Path] = []
    for pattern in PG_BIN_GLOBS:
        if "*" in pattern:
            found += sorted(Path("/").glob(pattern.lstrip("/")))
        else:
            found.append(Path(pattern))
    return [d for d in found if d.is_dir() and (d / "pg_dump").exists() and (d / "psql").exists()]


def find_dump_bindir(source_major: int) -> Path:
    """The directory holding a client that may read a `source_major` server.

    pg_dump refuses a server NEWER than itself, so the rule is "equal, else the
    smallest available that is newer". An exact match is preferred: it keeps the
    dump's dialect as close to the source as it can be.
    """
    available: dict[int, Path] = {}
    for bindir in _candidate_bindirs():
        major = _binary_major(bindir / "pg_dump")
        if major is not None:
            available.setdefault(major, bindir)
    if source_major in available:
        return available[source_major]
    newer = sorted(major for major in available if major > source_major)
    if newer:
        say(f"! no pg_dump {source_major} in this image; using {newer[0]}, which can read it")
        return available[newer[0]]
    msg = (
        f"no pg_dump here can read a PostgreSQL {source_major} server: this image has "
        f"{sorted(available) or 'none'}, and pg_dump refuses a server newer than itself. "
        f"Rebuild the migrator image with the matching postgresql{source_major}-client."
    )
    raise MigrationError(msg)


# ---------------------------------------------------------------------------
# reading the cluster
# ---------------------------------------------------------------------------

def databases(*, bindir: Path | None = None) -> list[dict[str, str]]:
    """Every connectable, non-template database, with what it takes to recreate it."""
    rows = _psql(
        "SELECT d.datname, pg_get_userbyid(d.datdba), pg_encoding_to_char(d.encoding), "
        "d.datcollate, d.datctype "
        "FROM pg_database d WHERE d.datallowconn AND NOT d.datistemplate ORDER BY d.datname",
        bindir=bindir,
    )
    return [
        {"name": r[0], "owner": r[1], "encoding": r[2], "collate": r[3], "ctype": r[4]}
        for r in rows
    ]


def user_tables(
    database: str, *, bindir: Path | None = None, session: SnapshotSession | None = None,
) -> list[str]:
    """Ordinary persistent tables, schema-qualified. Partition leaves only.

    Reads through `session` when one is given, so the catalogue is seen in the
    same snapshot as the rows and the dump.
    """
    rows = _query(
        "SELECT n.nspname || '.' || c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind IN ('r', 'p') AND c.relpersistence = 'p' "
        "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
        "AND n.nspname NOT LIKE 'pg\\_toast%' "
        # A partitioned parent holds no rows of its own — every row is in a leaf.
        # Counting both double-counts every row and makes a correct migration look
        # wrong, which is worse than not checking at all.
        "AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.oid) "
        "ORDER BY 1",
        database=database,
        bindir=bindir,
        session=session,
    )
    return [r[0] for r in rows]


def _quote_ident(qualified: str) -> str:
    schema, _, table = qualified.partition(".")
    return f'"{schema}"."{table}"'


def table_stats(
    database: str,
    tables: list[str],
    *,
    bindir: Path | None = None,
    session: SnapshotSession | None = None,
) -> dict[str, dict[str, int]]:
    """Exact row count and an order-independent checksum for each table.

    The aggregate runs on the server and returns ONE row per table, so a
    10-million-row table costs the same on the wire as an empty one.
    """
    stats: dict[str, dict[str, int]] = {}
    for name in tables:
        sql = "; ".join(DETERMINISM_GUCS) + "; " + (
            "SELECT count(*)::bigint, "
            "coalesce(sum(('x' || substr(md5(t::text), 1, 15))::bit(60)::bigint), 0) "
            f"FROM {_quote_ident(name)} t"
        )
        rows = _query(sql, database=database, bindir=bindir, session=session)
        stats[name] = {"rows": int(rows[-1][0]), "checksum": int(rows[-1][1])}
    return stats


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def _run_streaming(command: list[str], out_path: Path) -> None:
    binary = Path(command[0])
    with out_path.open("wb") as fh:
        result = subprocess.run(
            command, stdout=fh, stderr=subprocess.PIPE, check=False, env=_env_for(binary),
        )
    if result.returncode != 0:
        # A partial file is worse than none: the gate treats a manifest as proof
        # that a dump finished, and a half-written .sql beside it invites a
        # restore that silently stops in the middle.
        out_path.unlink(missing_ok=True)
        detail = result.stderr.decode(errors="replace").strip()[:500]
        msg = f"{binary.name} failed ({result.returncode}): {detail}"
        raise MigrationError(msg)


def _export_one_database(
    database: dict[str, str], out_dir: Path, *, bindir: Path,
) -> dict[str, Any] | None:
    """Dump one database and describe it. None means "deliberately skipped".

    The whole body runs inside ONE exported snapshot, and that is the point
    rather than a detail: the catalogue, the per-table digests and the dump must
    describe the same instant, or a database that is still being written to
    produces a manifest its own dump does not match. See :class:`SnapshotSession`
    for the migration that refused itself over exactly this skew.
    """
    name = database["name"]
    with SnapshotSession(name, bindir=bindir) as session:
        tables = user_tables(name, bindir=bindir, session=session)
        if name == MAINTENANCE_DB and not tables:
            # initdb creates it and nothing here uses it. Dumping it is harmless;
            # restoring it is not, because it already exists on the target.
            say(f"  {name}: maintenance database, empty — skipped")
            return None
        stats = table_stats(name, tables, bindir=bindir, session=session)
        dump_path = out_dir / f"{name}.sql"
        _run_streaming(
            [
                str(bindir / "pg_dump"),
                "-d", name,
                "--format=plain",
                f"--snapshot={session.snapshot}",
            ],
            dump_path,
        )
    say(f"  {name}: {len(tables)} tables, {sum(t['rows'] for t in stats.values())} rows "
        f"-> {dump_path.name}")
    return {**database, "dump": dump_path.name, "tables": stats}


def cmd_export(out_dir: Path) -> int:
    source = server_major()
    bindir = find_dump_bindir(source)
    say(f"source PostgreSQL {source}; dumping with {bindir}/pg_dump")
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "source_major": source,
        "dump_client_major": _binary_major(bindir / "pg_dump"),
        "databases": {},
    }

    globals_path = out_dir / "globals.sql"
    # `-l`, not `-d`: pg_dumpall's `-d` is a CONNECTION STRING and nothing else,
    # so a bare database name fails with `missing "=" after "postgres" in
    # connection info string`. `-l` names the database to connect through.
    # (pg_dump's `-d` does accept a plain name — the two tools differ.)
    _run_streaming([str(bindir / "pg_dumpall"), "-l", MAINTENANCE_DB, "--globals-only"], globals_path)
    say(f"  roles and other globals -> {globals_path.name}")

    for database in databases(bindir=bindir):
        entry = _export_one_database(database, out_dir, bindir=bindir)
        if entry is not None:
            manifest["databases"][database["name"]] = entry

    if not manifest["databases"]:
        msg = "the source cluster holds no database worth migrating — refusing to write an empty dump"
        raise MigrationError(msg)

    # Written LAST, and this is load-bearing: the compose gate treats the presence
    # of a manifest as proof that an export finished whole.
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    say(f"\nEXPORT COMPLETE -> {out_dir}")
    return 0


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------

_SET_RE = re.compile(r"^SET\s+([A-Za-z_][A-Za-z0-9_]*)\s*=", re.I)
_CREATE_ROLE_RE = re.compile(r"^CREATE ROLE\s+(\S+?);", re.I)


def known_settings(*, bindir: Path | None = None) -> set[str]:
    return {r[0].lower() for r in _psql("SELECT name FROM pg_settings", bindir=bindir)}


def filter_unknown_sets(lines: list[str], known: set[str]) -> tuple[list[str], list[str]]:
    """Drop `SET x = …` for parameters this server does not have. Returns (kept, dropped).

    This is what makes a downgrade survivable at all: pg_dump 17 opens every dump
    with `SET transaction_timeout = 0;`, a parameter PostgreSQL 15 has never
    heard of, and under ON_ERROR_STOP that one line aborts the entire restore.

    Only the `SET <name> =` form is touched, and only when the target's own
    `pg_settings` does not list the name — so this cannot quietly swallow a
    statement that matters.
    """
    kept: list[str] = []
    dropped: list[str] = []
    for line in lines:
        match = _SET_RE.match(line.lstrip())
        if match and match.group(1).lower() not in known:
            dropped.append(line.strip())
            continue
        kept.append(line)
    return kept, dropped


def skip_existing_roles(lines: list[str], existing: set[str]) -> tuple[list[str], list[str]]:
    """Drop `CREATE ROLE x;` for roles the target already has. Returns (kept, skipped).

    `pg_dumpall --globals-only` writes `CREATE ROLE x;` followed by `ALTER ROLE x
    WITH …`, so dropping only the CREATE keeps every attribute and the password
    while making the file idempotent. The superuser the target image created at
    initdb is always one of those.
    """
    kept: list[str] = []
    skipped: list[str] = []
    for line in lines:
        match = _CREATE_ROLE_RE.match(line.strip())
        if match and match.group(1) in existing:
            skipped.append(match.group(1))
            continue
        kept.append(line)
    return kept, skipped


def _read_lines(path: Path) -> list[str]:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return fh.readlines()


def _apply(database: str, lines: list[str], bindir: Path, *, single_transaction: bool = True) -> None:
    binary = bindir / "psql"
    command = [str(binary), "-v", "ON_ERROR_STOP=1", "-q", "-d", database, "-f", "-"]
    if single_transaction:
        command.insert(1, "--single-transaction")
    # stdout to /dev/null: a dump's `SELECT pg_catalog.set_config(…)` prints a
    # result table, and a restore that prints one such block per database buries
    # the lines that matter in `compose logs`. Errors come back on stderr.
    process = subprocess.Popen(  # noqa: S603 — fixed binary, no shell
        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, env=_env_for(binary),
    )
    _, stderr = process.communicate("".join(lines))
    if process.returncode != 0:
        msg = f"restoring into '{database}' failed ({process.returncode}): {stderr.strip()[:800]}"
        raise MigrationError(msg)


def _restore_globals(in_dir: Path, bindir: Path) -> None:
    existing = {r[0] for r in _psql("SELECT rolname FROM pg_roles", bindir=bindir)}
    lines, dropped = filter_unknown_sets(_read_lines(in_dir / "globals.sql"), known_settings(bindir=bindir))
    for setting in dropped:
        say(f"  ! globals: dropped `{setting}` — this server has no such setting")
    lines, skipped = skip_existing_roles(lines, existing)
    if skipped:
        say(f"  roles already present, keeping their attributes: {sorted(set(skipped))}")
    # NOT in a single transaction: one role that collides anyway must not roll
    # back every other role with it.
    _apply(MAINTENANCE_DB, lines, bindir, single_transaction=False)


def _database_exists(name: str, *, bindir: Path | None = None) -> bool:
    return bool(_psql(f"SELECT 1 FROM pg_database WHERE datname = '{name}'", bindir=bindir))


def cmd_import(in_dir: Path) -> int:
    manifest = json.loads((in_dir / "manifest.json").read_text(encoding="utf-8"))
    bindir = find_dump_bindir(int(manifest["source_major"]))
    target = server_major(bindir=bindir)
    say(f"dump from PostgreSQL {manifest['source_major']} -> target PostgreSQL {target}")

    for name in manifest["databases"]:
        if _database_exists(name, bindir=bindir) and user_tables(name, bindir=bindir):
            msg = (
                f"database '{name}' already exists on the target AND holds tables. Import writes "
                f"into a FRESH cluster; point at an empty data directory (a new store generation)."
            )
            raise MigrationError(msg)

    _restore_globals(in_dir, bindir)
    known = known_settings(bindir=bindir)

    for name, entry in manifest["databases"].items():
        if not _database_exists(name, bindir=bindir):
            # Built from the recorded properties rather than taken from
            # `pg_dump --create`, whose locale clauses changed shape between 15
            # and 17 and are exactly what a downgrade trips on.
            _psql(
                f'CREATE DATABASE "{name}" OWNER "{entry["owner"]}" TEMPLATE template0 '
                f"ENCODING '{entry['encoding']}' LC_COLLATE '{entry['collate']}' "
                f"LC_CTYPE '{entry['ctype']}'",
                bindir=bindir,
            )
            say(f"  {name}: created (owner {entry['owner']}, {entry['encoding']})")

        lines, dropped = filter_unknown_sets(_read_lines(in_dir / entry["dump"]), known)
        for setting in dropped:
            say(f"  ! {name}: dropped `{setting}` — PostgreSQL {target} has no such setting")
        _apply(name, lines, bindir)
        say(f"  {name}: restored {sum(t['rows'] for t in entry['tables'].values())} rows")

    say("\nIMPORT COMPLETE — now run `verify`; an import that was not verified is not a migration.")
    return 0


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def cmd_verify(in_dir: Path) -> int:
    manifest = json.loads((in_dir / "manifest.json").read_text(encoding="utf-8"))
    failures: list[str] = []

    for name, entry in manifest["databases"].items():
        want: dict[str, dict[str, int]] = entry["tables"]
        if not _database_exists(name):
            failures.append(f"{name}: database missing on the target")
            continue
        live = user_tables(name)
        missing = sorted(set(want) - set(live))
        extra = sorted(set(live) - set(want))
        if missing:
            failures.append(f"{name}: tables missing on the target: {missing}")
            continue
        if extra:
            failures.append(f"{name}: tables on the target the dump never had: {extra}")
            continue

        got = table_stats(name, live)
        for table, expected in want.items():
            actual = got[table]
            if actual["rows"] != expected["rows"]:
                failures.append(f"{name}.{table}: {actual['rows']} rows, dump had {expected['rows']}")
            elif actual["checksum"] != expected["checksum"]:
                failures.append(f"{name}.{table}: {actual['rows']} rows but the content checksum differs")
        say(f"  {name}: {len(want)} tables, {sum(t['rows'] for t in want.values())} rows checked")

    if failures:
        print("\nVERIFY FAILED:", file=sys.stderr)
        for line in failures:
            print(f"  - {line}", file=sys.stderr)
        return 1
    say("\nVERIFY OK — every table matches the dump by row count and content checksum.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=("export", "import", "verify"))
    parser.add_argument("--out", type=Path, help="dump directory (export)")
    parser.add_argument("--in", dest="in_dir", type=Path, help="dump directory (import/verify)")
    args = parser.parse_args()

    try:
        if args.command == "export":
            if args.out is None:
                parser.error("export needs --out")
            return cmd_export(args.out)
        if args.in_dir is None:
            parser.error(f"{args.command} needs --in")
        if args.command == "import":
            return cmd_import(args.in_dir)
        return cmd_verify(args.in_dir)
    except MigrationError as exc:
        print(f"\nMIGRATION ABORTED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
