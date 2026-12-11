"""The PostgreSQL cluster gate has to be WIRED, not merely written.

A data directory belongs to the major version that created it, and `pg_upgrade`
only ever goes forward. The pin the customer's approved-image list asks for is a
DOWNGRADE (17 → 15), so there is no vendor path at all: the server refuses to
start with `FATAL: database files are incompatible with server` and the deploy
ends there. The stack answers that itself — a versioned PGDATA plus a logical
dump taken while the old server still runs.

That answer is worth nothing if the wiring is wrong, and the wiring has exactly
one shape that works. This file pins it. Everything here is the Postgres twin of
test_qdrant_compose_gate.py, deliberately: two mechanisms with the same failure
modes should not be two designs.

The expectations are DERIVED from the compose files wherever they can be — the
set of gated clusters, the generation, the pin — so adding a third gated cluster
is caught by an author who never opened this file.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
STACK = REPO_ROOT / "infrastructure" / "docker-compose.yml"
DEV_INFRA = REPO_ROOT / "infrastructure" / "docker-compose.infra.yml"
COMPOSE_FILES = (STACK, DEV_INFRA)
MIGRATOR_DIR = REPO_ROOT / "infrastructure" / "docker" / "pg-migrator"


def _compose(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _services(path: Path) -> dict[str, Any]:
    return _compose(path)["services"]


def _gated_clusters(path: Path) -> list[str]:
    """Server services that have a `<name>-preflight` beside them, e.g. ['postgres'].

    Derived rather than listed: a new cluster added without a gate is invisible to
    a hand-written list, and "the cluster nobody wired" is the whole failure this
    file exists to prevent.
    """
    services = _services(path)
    return sorted(
        name for name in services
        if f"{name}-preflight" in services and str(services[name].get("image", "")).startswith("postgres:")
    )


def test_every_postgres_cluster_in_the_stack_is_gated() -> None:
    """Guards the guard, and catches the real omission: a NEW cluster with no gate.

    An ungated postgres in this stack does not fail loudly on the day it is added
    — it fails on the day someone changes the pin, which is much later and much
    worse.
    """
    services = _services(STACK)
    clusters = {
        name for name, svc in services.items()
        if str(svc.get("image", "")).startswith("postgres:") and "-bootstrap" not in name
    }
    gated = set(_gated_clusters(STACK))
    assert clusters == gated, (
        f"these postgres clusters have no store gate: {sorted(clusters - gated)}. "
        f"Every persistent cluster needs one — the deploy that discovers otherwise "
        f"is the one that changes the major version."
    )
    assert len(gated) >= 2, "the derivation found almost nothing — the test would pass on anything"


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_a_cluster_cannot_start_before_its_gate_has_run(path: Path) -> None:
    """Without this, a directory the new version cannot open is discovered at boot.

    The edge is the safety net for a bare `docker compose up -d`: the gate refuses,
    compose never recreates the server, and the old container keeps serving. A
    missed deploy step becomes a stopped deploy instead of an outage.
    """
    services = _services(path)
    for cluster in _gated_clusters(path):
        depends = services[cluster].get("depends_on") or {}
        assert depends.get(f"{cluster}-preflight", {}).get("condition") == "service_completed_successfully", (
            f"{path.name}: {cluster} does not wait for {cluster}-preflight to succeed"
        )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_restore_waits_for_a_healthy_server(path: Path) -> None:
    services = _services(path)
    for cluster in _gated_clusters(path):
        depends = services[f"{cluster}-restore"].get("depends_on") or {}
        assert depends.get(cluster, {}).get("condition") == "service_healthy", (
            f"{path.name}: {cluster}-restore does not wait for a healthy {cluster}"
        )


def test_nothing_reaches_the_database_before_the_restore_has_run() -> None:
    """The ordering that makes the whole mechanism work, and the easiest to undo.

    Every service here creates its schema with Alembic on startup. One that reaches
    an empty generation before the restore builds a fresh schema, and the restore
    then refuses — correctly — because the database already holds tables. The
    result is a deploy that looks alive and has lost everything.

    So only the restore itself may depend on the server directly; everything else
    goes through the restore (`postgres-bootstrap`) or through what the restore
    gates (`temporal`).
    """
    services = _services(STACK)
    for cluster in _gated_clusters(STACK):
        direct = sorted(
            name for name, svc in services.items()
            if cluster in (svc.get("depends_on") or {}) and name != f"{cluster}-restore"
        )
        assert not direct, (
            f"{direct} depend on {cluster} directly, bypassing {cluster}-restore. "
            f"They would reach the database while the restore is still filling it."
        )


def test_the_bootstrap_runs_after_the_restore_and_before_the_services() -> None:
    """It reconciles roles and passwords with .env — on top of restored roles."""
    services = _services(STACK)
    bootstrap = services["postgres-bootstrap"].get("depends_on") or {}
    assert bootstrap.get("postgres-restore", {}).get("condition") == "service_completed_successfully", (
        "postgres-bootstrap no longer waits for postgres-restore. It is the hop every "
        "database-using service takes, so this edge is what orders ALL of them after "
        "the restore."
    )
    dependants = [
        name for name, svc in services.items()
        if "postgres-bootstrap" in (svc.get("depends_on") or {})
    ]
    assert len(dependants) >= 4, (
        f"only {dependants} wait for postgres-bootstrap — if services stopped going "
        f"through it, the ordering above no longer orders anything"
    )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_gate_sees_the_whole_volume_and_the_staging_area(path: Path) -> None:
    """Mounting only the target generation would hide the very cluster being migrated."""
    services = _services(path)
    for cluster in _gated_clusters(path):
        data_volume = next(
            m.split(":")[0] for m in services[cluster]["volumes"]
            if m.split(":")[1] == "/var/lib/postgresql/data"
        )
        for role in ("preflight", "restore"):
            mounts = services[f"{cluster}-{role}"]["volumes"]
            assert f"{data_volume}:/storage" in mounts, (
                f"{path.name}: {cluster}-{role} does not mount the whole {data_volume} "
                f"volume — the gate cannot see the previous generation"
            )
            assert any(m.endswith(":/migration") for m in mounts), (
                f"{path.name}: {cluster}-{role} has no staging area for the dump"
            )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_staging_area_is_not_inside_the_cluster_it_describes(path: Path) -> None:
    """A dump kept inside the data volume is at the mercy of the thing it protects."""
    services = _services(path)
    for cluster in _gated_clusters(path):
        data_volume = next(
            m.split(":")[0] for m in services[cluster]["volumes"]
            if m.split(":")[1] == "/var/lib/postgresql/data"
        )
        staging = next(
            m.split(":")[0] for m in services[f"{cluster}-preflight"]["volumes"]
            if m.endswith(":/migration")
        )
        assert staging != data_volume, (
            f"{path.name}: {cluster} stages its dump inside its own data volume"
        )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_gates_target_major_matches_the_image_pin(path: Path) -> None:
    """A stale env var makes the gate reason about a version that is not shipping.

    It is the difference between "this release cannot open your data directory,
    here is what to do" and a server that simply refuses to boot with nobody
    having decided anything.
    """
    services = _services(path)
    for cluster in _gated_clusters(path):
        pin = services[cluster]["image"]
        major = re.match(r"postgres:(\d+)", pin)
        assert major, f"{path.name}: cannot read a major version out of {pin!r}"
        for role in ("preflight", "restore"):
            declared = str(services[f"{cluster}-{role}"]["environment"]["AI_COUNCIL_PG_TARGET_MAJOR"])
            assert declared == major.group(1), (
                f"{path.name}: {cluster}-{role} targets PostgreSQL {declared} but "
                f"{cluster} ships {pin}"
            )


def test_both_compose_files_agree_on_the_pin_and_the_generation() -> None:
    """They share `name: ai-council` AND the data volumes — divergence is data loss.

    Bringing the infra-only stack up on another generation does not fail: it
    initialises an empty directory beside the real cluster and looks healthy while
    serving nothing.
    """
    for path in COMPOSE_FILES:
        assert _gated_clusters(path), f"{path.name} has no gated cluster to compare"
    stack, infra = (_services(p) for p in COMPOSE_FILES)
    shared = set(_gated_clusters(STACK)) & set(_gated_clusters(DEV_INFRA))
    assert shared, "the two compose files share no gated cluster — nothing is being compared"
    for cluster in sorted(shared):
        assert stack[cluster]["image"] == infra[cluster]["image"], (
            f"{cluster} is pinned differently in the two compose files"
        )
        assert stack[cluster]["environment"]["PGDATA"] == infra[cluster]["environment"]["PGDATA"], (
            f"{cluster} reads a different PGDATA generation in the two compose files"
        )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_every_service_of_a_cluster_reads_the_same_generation_variable(path: Path) -> None:
    """The server's data directory and the gate's target must be the same place.

    `${VAR-default}` and not `${VAR:-default}`: an explicitly EMPTY value has to
    mean "the pre-generation layout, cluster at the volume root", which is the
    rollback target for every deployment that predates this mechanism.
    """
    services = _services(path)
    for cluster in _gated_clusters(path):
        pgdata = services[cluster]["environment"]["PGDATA"]
        shape = re.match(r"^/var/lib/postgresql/data/\$\{AI_COUNCIL_PG_STORE_GEN-(\w*)\}$", pgdata)
        assert shape, (
            f"{path.name}: {cluster} PGDATA is {pgdata!r}. It must be the versioned "
            f"path driven by AI_COUNCIL_PG_STORE_GEN, spelled ${{VAR-default}} and not "
            f"${{VAR:-default}}, or the gate and the server disagree about which "
            f"directory holds the cluster."
        )
        for role in ("preflight", "restore"):
            declared = services[f"{cluster}-{role}"]["environment"]["AI_COUNCIL_PG_STORE_GEN"]
            assert declared == "${AI_COUNCIL_PG_STORE_GEN-" + shape.group(1) + "}", (
                f"{path.name}: {cluster}-{role} reads generation {declared!r} while the "
                f"server opens {pgdata!r}"
            )


# ---------------------------------------------------------------------------
# the gate must stay non-destructive
# ---------------------------------------------------------------------------

def _docstrings(tree: ast.AST) -> set[int]:
    """id() of every string node that is a docstring — prose, not behaviour."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def test_the_gate_never_deletes_a_generation() -> None:
    """The whole design rests on this: the previous generation IS the rollback point.

    Checked against the AST rather than the text, so the module stays free to
    EXPLAIN what it refuses to do without tripping its own gate.
    """
    tree = ast.parse((MIGRATOR_DIR / "pg_generation.py").read_text(encoding="utf-8"))
    prose = _docstrings(tree)

    destructive = {"rmtree", "rmdir", "removedirs"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            assert name not in destructive, (
                f"pg_generation.py calls {name}() — the cluster gate is non-destructive "
                f"by design, and the old generation is the only rollback point there is"
            )
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            assert "rm -rf" not in node.value, (
                "pg_generation.py builds an `rm -rf` command. Deleting the previous "
                "generation throws away the rollback point and races the container "
                "that is still holding it open."
            )


def test_the_migration_tool_and_the_gate_ship_together() -> None:
    """Two files, one image, no configurable path between them."""
    dockerfile = (MIGRATOR_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "scripts/pg_migrate.py" in dockerfile, (
        "the migrator image no longer carries pg_migrate.py — the gate would decide "
        "to migrate and then have nothing to migrate with"
    )
    assert "pg_generation.py" in dockerfile


def test_verification_is_not_optional_after_a_restore() -> None:
    """A restore that was not verified is not a migration."""
    source = (MIGRATOR_DIR / "pg_generation.py").read_text(encoding="utf-8")
    restore = source[source.index("def cmd_restore"):]
    assert '"import"' in restore and '"verify"' in restore, (
        "cmd_restore no longer runs both import and verify"
    )
    assert restore.index('"import"') < restore.index('"verify"')


def test_the_image_carries_a_client_for_the_version_being_migrated_from() -> None:
    """pg_dump refuses a server NEWER than itself, so the target's own client cannot
    take the dump. The image has to carry the source major's client, and the build
    has to fail loudly if that package does not exist for this Alpine.
    """
    dockerfile = (MIGRATOR_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "SOURCE_PG_MAJOR" in dockerfile, (
        "the migrator image no longer installs a client for the SOURCE major — a "
        "downgrade would abort with 'server version mismatch' at dump time"
    )
    assert re.search(r"postgresql\$\{SOURCE_PG_MAJOR\}-client", dockerfile)
