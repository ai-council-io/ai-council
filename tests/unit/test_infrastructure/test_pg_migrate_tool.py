"""Gates on the logical PostgreSQL migration tool.

``scripts/pg_migrate.py`` dumps every database out of the running cluster and
loads it into the version being shipped. It exists because a PostgreSQL data
directory belongs to the major that created it and `pg_upgrade` only goes
FORWARD — so the downgrade the customer's approved-image list asks for (17 → 15)
has no vendor path at all.

The properties pinned here are the ones a downgrade actually turns on, each of
which was found by running the thing rather than by reading it:

* the preamble filter, without which `SET transaction_timeout = 0` (PostgreSQL 17
  and later) aborts every restore into 15 under ON_ERROR_STOP;
* role handling, without which `CREATE ROLE council` collides with the superuser
  the target image already created at initdb;
* client selection, because pg_dump refuses a server newer than itself and the
  target image's own pg_dump is by definition the older one.

The full round trip — 4,501 rows over two databases, 17 → 15, roles, an enum, a
view, jsonb with non-ASCII text, numeric, bytea, arrays and an advanced sequence
— was verified on real containers on 2026-08-21.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOL = REPO_ROOT / "scripts" / "pg_migrate.py"


def _source() -> str:
    return TOOL.read_text(encoding="utf-8")


def _docstring_ids(tree: ast.AST) -> set[int]:
    """id() of every string node that is a docstring — prose, not behaviour."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _tool() -> Any:
    spec = importlib.util.spec_from_file_location("pg_migrate", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_tool_imports_only_the_standard_library() -> None:
    """An air-gapped host has python3 and the client binaries in this image.

    Requiring psycopg (or anything from PyPI) would make the migration depend on
    the very thing that is hardest to arrange at a customer site — and this image
    deliberately has no venv to install into.
    """
    stdlib_only = {
        "argparse", "json", "os", "re", "subprocess", "sys", "pathlib", "typing",
        "__future__",
    }
    offenders: list[str] = []
    for node in ast.walk(ast.parse(_source())):
        if isinstance(node, ast.Import):
            offenders += [a.name for a in node.names if a.name.split(".")[0] not in stdlib_only]
        elif isinstance(node, ast.ImportFrom) and node.module and (
            node.module.split(".")[0] not in stdlib_only
        ):
            offenders.append(node.module)
    assert not offenders, (
        f"pg_migrate.py imports non-stdlib modules {sorted(set(offenders))}. It must run "
        f"on a host that has only python3 — no pip, no uv, no psycopg."
    )


# ---------------------------------------------------------------------------
# the preamble filter: what makes a downgrade survivable at all
# ---------------------------------------------------------------------------

#: The head of a real `pg_dump` 17 plain dump. Only ONE of these lines is a
#: problem for PostgreSQL 15, and it is not obvious which — hence the filter.
PG17_PREAMBLE = [
    "SET statement_timeout = 0;\n",
    "SET lock_timeout = 0;\n",
    "SET idle_in_transaction_session_timeout = 0;\n",
    "SET transaction_timeout = 0;\n",
    "SET client_encoding = 'UTF8';\n",
    "SET standard_conforming_strings = on;\n",
    "SELECT pg_catalog.set_config('search_path', '', false);\n",
    "SET row_security = off;\n",
]

#: What PostgreSQL 15 answers for `SELECT name FROM pg_settings` among those.
PG15_SETTINGS = {
    "statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout",
    "client_encoding", "standard_conforming_strings", "row_security",
}


def test_a_setting_the_target_never_had_is_dropped() -> None:
    """`SET transaction_timeout = 0;` is PostgreSQL 17 and later.

    Under ON_ERROR_STOP — which is not optional, a half-applied dump is worse
    than none — that single line aborts the whole restore. Measured: it is
    exactly what a 17 → 15 restore hits, on every database, before any data
    moves.
    """
    kept, dropped = _tool().filter_unknown_sets(PG17_PREAMBLE, PG15_SETTINGS)
    assert dropped == ["SET transaction_timeout = 0;"]
    assert "SET transaction_timeout = 0;\n" not in kept
    assert len(kept) == len(PG17_PREAMBLE) - 1, "only the unknown setting may be dropped"


def test_the_filter_leaves_everything_else_exactly_as_it_was() -> None:
    """A filter that swallowed a statement would be far worse than the error it prevents."""
    kept, dropped = _tool().filter_unknown_sets(PG17_PREAMBLE, PG15_SETTINGS | {"transaction_timeout"})
    assert dropped == []
    assert kept == PG17_PREAMBLE


def test_only_the_set_form_is_touched() -> None:
    """`SET` inside a statement, or a SELECT that happens to mention one, is data."""
    tool = _tool()
    lines = [
        "INSERT INTO audit (note) VALUES ('SET transaction_timeout = 0;');\n",
        "SELECT pg_catalog.set_config('transaction_timeout', '0', false);\n",
        "  SET transaction_timeout = 0;\n",
    ]
    kept, dropped = tool.filter_unknown_sets(lines, PG15_SETTINGS)
    assert dropped == ["SET transaction_timeout = 0;"], (
        "only a leading `SET <unknown> =` may be removed — anything else is content"
    )
    assert len(kept) == 2


# ---------------------------------------------------------------------------
# roles: the target image already created one of them
# ---------------------------------------------------------------------------

GLOBALS_SQL = [
    "CREATE ROLE council;\n",
    "ALTER ROLE council WITH SUPERUSER INHERIT CREATEROLE CREATEDB LOGIN PASSWORD 'SCRAM-SHA-256$x';\n",
    "CREATE ROLE telemetry_user;\n",
    "ALTER ROLE telemetry_user WITH NOSUPERUSER INHERIT LOGIN PASSWORD 'SCRAM-SHA-256$y';\n",
]


def test_an_existing_role_keeps_its_create_skipped_and_its_attributes_applied() -> None:
    """initdb created the superuser before the restore ran; `CREATE ROLE` would fail.

    Dropping only the CREATE is what makes the globals file idempotent while still
    carrying every attribute and the password across — the ALTER does that work.
    """
    kept, skipped = _tool().skip_existing_roles(GLOBALS_SQL, {"council"})
    assert skipped == ["council"]
    assert "CREATE ROLE council;\n" not in kept
    assert any("ALTER ROLE council" in line for line in kept), (
        "the ALTER must survive — it is what carries the attributes and the password"
    )
    assert "CREATE ROLE telemetry_user;\n" in kept


def test_a_role_the_target_does_not_have_is_created() -> None:
    kept, skipped = _tool().skip_existing_roles(GLOBALS_SQL, set())
    assert skipped == []
    assert kept == GLOBALS_SQL


# ---------------------------------------------------------------------------
# client selection: pg_dump refuses a server newer than itself
# ---------------------------------------------------------------------------

def test_the_client_is_chosen_by_asking_the_server(monkeypatch: Any) -> None:
    """Exact match wins; otherwise the smallest NEWER client; never an older one.

    "Older" is not a degraded choice, it is an impossible one — pg_dump aborts on
    a server newer than itself — so the failure has to be a refusal that names the
    missing package, not a fallback.
    """
    tool = _tool()
    available = {15: Path("/usr/local/bin"), 17: Path("/usr/libexec/postgresql17")}
    monkeypatch.setattr(tool, "_candidate_bindirs", lambda: list(available.values()))
    monkeypatch.setattr(
        tool, "_binary_major",
        lambda path: next((m for m, d in available.items() if path.parent == d), None),
    )
    assert tool.find_dump_bindir(17) == Path("/usr/libexec/postgresql17")
    assert tool.find_dump_bindir(15) == Path("/usr/local/bin")
    # 14 is older than everything present: 15 can read it, and is the smallest that can.
    assert tool.find_dump_bindir(14) == Path("/usr/local/bin")


def test_no_client_new_enough_is_a_refusal_that_names_the_package(monkeypatch: Any) -> None:
    tool = _tool()
    monkeypatch.setattr(tool, "_candidate_bindirs", lambda: [Path("/usr/local/bin")])
    monkeypatch.setattr(tool, "_binary_major", lambda _path: 15)
    try:
        tool.find_dump_bindir(17)
    except tool.MigrationError as exc:
        assert "postgresql17-client" in str(exc), (
            "the refusal must name the package that fixes it, not just the problem"
        )
    else:
        raise AssertionError("a pg_dump older than the server must be refused, not used")


def test_the_versioned_client_directories_are_searched_first() -> None:
    """`/usr/bin/pg_dump` on Alpine is a symlink into a version-resolving wrapper.

    Running it works and gives no way to know which binary ran. Measured
    2026-08-21: an unversioned `/usr/libexec/postgresql` sits beside
    `/usr/libexec/postgresql17` and sorts first, which is why the pattern demands
    a digit.
    """
    globs = _tool().PG_BIN_GLOBS
    assert globs[0] == "/usr/libexec/postgresql[0-9]*", (
        "the Alpine versioned directory must be searched first and must require a digit"
    )
    assert globs.index("/usr/bin") == len(globs) - 1, "the wrapper path is the last resort"


# ---------------------------------------------------------------------------
# properties that must not be edited away
# ---------------------------------------------------------------------------

def test_the_restore_stops_on_the_first_error_and_runs_in_one_transaction() -> None:
    """A half-applied dump that nobody noticed is the failure this whole tool avoids."""
    source = _source()
    assert "ON_ERROR_STOP=1" in source
    assert "--single-transaction" in source


def test_databases_are_created_from_recorded_properties_not_from_pg_dump_create() -> None:
    """`pg_dump --create` emits locale clauses whose shape changed between 15 and 17.

    `LOCALE_PROVIDER` / `BUILTIN` is exactly the dialect a downgrade trips on, so
    the CREATE DATABASE is issued from the manifest instead.
    """
    # Read as CODE, not as text: the module docstring explains at length why
    # `--create` is not used, and a text search cannot tell the explanation from
    # the mistake.
    tree = ast.parse(_source())
    prose = _docstring_ids(tree)
    literals = [
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose
    ]
    assert "--create" not in literals, (
        "pg_dump --create reintroduces version-specific locale syntax into the dump"
    )
    source = _source()
    assert "CREATE DATABASE" in source and "TEMPLATE template0" in source


def test_the_manifest_is_written_last() -> None:
    """The compose gate treats a manifest as proof that an export finished whole.

    Written early, it would make an interrupted dump look complete and a restore
    would then load a truncated cluster over a perfectly good one.
    """
    source = _source()
    export = source[source.index("def cmd_export"):source.index("# ---", source.index("def cmd_export"))]
    assert export.rindex("manifest.json") > export.rindex("_run_streaming"), (
        "manifest.json must be written after the last dump, not before"
    )


def test_row_rendering_is_pinned_before_anything_is_hashed() -> None:
    """The checksum compares text produced by two different major versions.

    DateStyle, TimeZone, extra_float_digits, bytea_output and IntervalStyle all
    change how a value renders; left unpinned, an identical table would compare
    different and hold the deployment down for nothing.
    """
    tool = _tool()
    names = " ".join(tool.DETERMINISM_GUCS)
    for guc in ("DateStyle", "TimeZone", "extra_float_digits", "bytea_output", "IntervalStyle"):
        assert guc in names, f"{guc} is not pinned before rows are hashed"
    assert "DETERMINISM_GUCS" in _source().split("def table_stats")[1], (
        "table_stats must apply the pinned settings in the same session as the hash"
    )


def test_partitioned_parents_are_not_counted_twice() -> None:
    """Every row of a partitioned table lives in a leaf as well as its parent.

    Counting both makes a correct migration look wrong, which is worse than not
    checking: it trains the operator to click past the verification.
    """
    assert "pg_inherits" in _source(), (
        "user_tables no longer excludes inheritance children/partition parents"
    )


# ---------------------------------------------------------------------------
# one snapshot for the digests and the dump
# ---------------------------------------------------------------------------
#
# Found by running it, on 2026-08-22, against the temporal cluster while Temporal
# was working: the export dumped `history_node` with 202902 rows and counted it at
# 202896, and `cluster_membership` matched by count but not by content. Nothing
# was lost — the digests and the dump had simply been read a moment apart from a
# database that never stops writing. The restore was refused anyway.
#
# That is the failure a verifier must not have. Real loss produces the same
# report, so the two cannot be told apart, and the only available response to
# either is to stop believing the tool.


class _FakeSession:
    """Stands in for the held-open psql transaction."""

    opened = 0

    def __init__(self, database: str, *, bindir: Any = None) -> None:
        self.database = database
        self.snapshot = f"snapshot-for-{database}"
        self.closed = False
        self.queries: list[str] = []
        type(self).opened += 1

    def query(self, sql: str) -> list[list[str]]:
        self.queries.append(sql)
        if "pg_class" in sql:
            return [["public.t"]]
        return [["3", "12345"]]

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _export_with_fakes(tmp_path: Path, monkeypatch: Any) -> tuple[Any, list[list[str]], list[bool]]:
    """Run cmd_export against fakes; return (tool, commands run, session-open flags)."""
    tool = _tool()
    sessions: list[_FakeSession] = []
    commands: list[list[str]] = []
    open_while_dumping: list[bool] = []

    def _session(database: str, *, bindir: Any = None) -> _FakeSession:
        session = _FakeSession(database, bindir=bindir)
        sessions.append(session)
        return session

    def _streaming(command: list[str], out_path: Path) -> None:
        commands.append(command)
        # The dump MUST run while the exporting transaction is still open —
        # a snapshot id outlives nothing.
        open_while_dumping.append(all(not s.closed for s in sessions))
        out_path.write_text("-- dump\n", encoding="utf-8")

    monkeypatch.setattr(tool, "SnapshotSession", _session)
    monkeypatch.setattr(tool, "_run_streaming", _streaming)
    monkeypatch.setattr(tool, "server_major", lambda **_kw: 17)
    monkeypatch.setattr(tool, "find_dump_bindir", lambda _major: Path("/usr/libexec/postgresql17"))
    monkeypatch.setattr(tool, "_binary_major", lambda _path: 17)
    monkeypatch.setattr(tool, "databases", lambda **_kw: [{"name": "temporal", "owner": "temporal"}])
    # Anything reading outside the session would go through _psql; make that loud.
    monkeypatch.setattr(
        tool, "_psql", lambda *_a, **_kw: pytest.fail("read outside the exporting snapshot"),
    )
    tool.cmd_export(tmp_path)
    return tool, commands, open_while_dumping


def test_the_dump_is_taken_in_the_snapshot_the_digests_were_read_from(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    _tool_mod, commands, _open = _export_with_fakes(tmp_path, monkeypatch)
    dump = next(c for c in commands if c[0].endswith("pg_dump"))
    assert "--snapshot=snapshot-for-temporal" in dump, (
        "pg_dump ran without the exporting transaction's snapshot, so it reads the "
        f"database at a different instant than the digests did: {dump}"
    )


def test_the_exporting_transaction_is_still_open_while_pg_dump_reads(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    _tool_mod, _commands, open_while_dumping = _export_with_fakes(tmp_path, monkeypatch)
    assert open_while_dumping and all(open_while_dumping), (
        "the session was closed before pg_dump ran — an exported snapshot dies with "
        "the transaction that published it, so the dump would silently fall back to "
        "its own"
    )


def test_the_manifest_describes_the_dump_and_not_a_later_read_of_the_database(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """Every count in the manifest must come from the session, not a fresh connection."""
    tool, _commands, _open = _export_with_fakes(tmp_path, monkeypatch)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    # _psql is rigged to fail the test if touched, so arriving here at all proves
    # the reads went through the session. Pin the value too, so the test still
    # means something if that rigging is ever loosened.
    assert manifest["databases"]["temporal"]["tables"]["public.t"]["rows"] == 3
