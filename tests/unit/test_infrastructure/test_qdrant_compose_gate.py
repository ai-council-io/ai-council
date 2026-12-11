"""The store gate has to be WIRED, not merely written.

`store_generation.py` can be perfect and still protect nothing: the decision only
runs if compose makes `qdrant` wait for it, and the migrated data only lands if
compose makes `vector-service` wait for the restore. Both are one line of YAML
that a future edit can drop without any test noticing — which is exactly how the
`docker compose up` path came to have no migration at all while the installer had
a careful one.

The other half is agreement. Three separate places name the Qdrant version or the
storage generation, and a mismatch between them is silent: the gate reasons about
a version that is not shipping, or the dev stack opens a different generation of
the same volume than the full stack does.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = REPO_ROOT / "infrastructure"
STACK = INFRA / "docker-compose.yml"
DEV_INFRA = INFRA / "docker-compose.infra.yml"
MIGRATOR_DIR = INFRA / "docker" / "qdrant-migrator"

COMPOSE_FILES = [STACK, DEV_INFRA]


def _services(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def _pinned_version(path: Path) -> str:
    match = re.search(r"image:\s*qdrant/qdrant:v(\d+\.\d+\.\d+)", path.read_text(encoding="utf-8"))
    assert match, f"{path.name} no longer pins an upstream qdrant image"
    return match.group(1)


# ---------------------------------------------------------------------------
# wiring
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_qdrant_cannot_start_before_the_gate_has_run(path: Path) -> None:
    """Without this, a store the new version cannot open is discovered by a panic.

    The dependency is also what keeps a refused upgrade non-destructive: compose
    does not recreate a service whose dependency failed, so the OLD container
    goes on serving.
    """
    depends = _services(path)["qdrant"].get("depends_on") or {}
    assert depends.get("qdrant-preflight", {}).get("condition") == "service_completed_successfully", (
        f"{path.name}: qdrant no longer waits for qdrant-preflight — the store gate "
        f"cannot refuse an upgrade it never runs before"
    )


def test_vector_service_waits_for_the_restore() -> None:
    """A half-imported store answers searches confidently and wrongly."""
    depends = _services(STACK)["vector-service"].get("depends_on") or {}
    assert depends.get("qdrant-restore", {}).get("condition") == "service_completed_successfully", (
        "vector-service no longer waits for qdrant-restore — it would serve queries "
        "against a store that is still being loaded, or one that failed verification"
    )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_restore_waits_for_a_healthy_qdrant(path: Path) -> None:
    depends = _services(path)["qdrant-restore"].get("depends_on") or {}
    assert depends.get("qdrant", {}).get("condition") == "service_healthy"


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
@pytest.mark.parametrize("service", ["qdrant-preflight", "qdrant-restore"])
def test_the_gate_sees_the_whole_volume_and_the_staging_area(path: Path, service: str) -> None:
    """Mounting only the target generation would hide the very store being migrated."""
    mounts = _services(path)[service]["volumes"]
    assert "qdrant-data:/storage" in mounts, (
        f"{path.name}/{service} must see the WHOLE qdrant-data volume: the previous "
        f"generation is what tells it there is data to carry across"
    )
    assert "qdrant-migration:/migration" in mounts, (
        f"{path.name}/{service} lost the staging volume — a dump that does not outlive "
        f"the preflight container cannot be imported by the restore one"
    )


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_staging_area_is_not_inside_the_store_it_describes(path: Path) -> None:
    volumes = yaml.safe_load(path.read_text(encoding="utf-8"))["volumes"]
    assert "qdrant-migration" in volumes
    assert "qdrant-data" in volumes


# ---------------------------------------------------------------------------
# agreement between the places that name a version or a generation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_the_gates_target_version_matches_the_image_pin(path: Path) -> None:
    """A stale env var makes the gate reason about a version that is not shipping.

    It is a literal on purpose: the release build retags every image, so
    `qdrant/qdrant:v1.19.0` exists nowhere in a bundle and anything derived from
    the tag would read as empty there. A literal survives packaging; this test is
    what keeps it honest in the source tree.
    """
    declared = _services(path)["qdrant-preflight"]["environment"]["AI_COUNCIL_QDRANT_TARGET_VERSION"]
    assert str(declared) == _pinned_version(path), (
        f"{path.name}: AI_COUNCIL_QDRANT_TARGET_VERSION is {declared!r} but the image pin "
        f"is {_pinned_version(path)!r}. Bump both together — they are one decision."
    )


def test_both_compose_files_agree_on_the_qdrant_version() -> None:
    """They share `name: ai-council` AND the qdrant-data volume — divergence is data loss."""
    assert _pinned_version(STACK) == _pinned_version(DEV_INFRA)


def _generation(path: Path) -> str:
    found = re.findall(
        r"QDRANT__STORAGE__STORAGE_PATH:\s*/qdrant/storage/\$\{AI_COUNCIL_QDRANT_STORE_GEN-(\w*)\}",
        path.read_text(encoding="utf-8"),
    )
    assert found, f"{path.name}: no versioned qdrant storage path to read a generation from"
    return found[0]


def test_both_compose_files_agree_on_the_store_generation() -> None:
    """They share the qdrant-data VOLUME. Two generations means two stores.

    Bringing the infra-only stack up on a different generation than the full one
    does not fail — it opens an empty directory beside the real store and looks
    perfectly healthy while answering every query with nothing.
    """
    assert _generation(STACK) == _generation(DEV_INFRA)


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda p: p.name)
def test_every_qdrant_service_reads_the_same_generation_variable(path: Path) -> None:
    """The server's storage path and the gate's target must be the same directory.

    `${VAR-default}` and not `${VAR:-default}`: an explicitly EMPTY value has to
    mean "the pre-generation layout, store at the storage root", which is the
    rollback target for every deployment that predates this mechanism.
    """
    text = path.read_text(encoding="utf-8")
    storage_path = re.findall(
        r"QDRANT__STORAGE__STORAGE_PATH:\s*(\S+)", text,
    )
    # The generation itself is DERIVED, not restated here. It moves every time a
    # pin crosses more than one minor (g2 was 1.19.0, g3 is 1.17.0), and a test
    # that spells it out turns a routine bump into an unrelated red test — which
    # teaches people to edit the assertion instead of reading it.
    expected = re.match(
        r"^/qdrant/storage/\$\{AI_COUNCIL_QDRANT_STORE_GEN-(\w+)\}$", storage_path[0] if storage_path else "",
    )
    assert len(storage_path) == 1 and expected, (
        f"{path.name}: the qdrant storage path is {storage_path!r}. It must be the "
        f"versioned path driven by AI_COUNCIL_QDRANT_STORE_GEN, spelled "
        f"${{VAR-default}} and not ${{VAR:-default}}, or the gate and the server "
        f"disagree about which directory holds the store."
    )
    gens = re.findall(r"AI_COUNCIL_QDRANT_STORE_GEN:\s*(\S+)", text)
    assert gens and set(gens) == {storage_path[0].rsplit("/", 1)[-1]}, (
        f"{path.name}: the migrator services disagree with the server about the "
        f"generation ({gens!r} vs {storage_path[0]!r})"
    )


# ---------------------------------------------------------------------------
# the gate must stay non-destructive
# ---------------------------------------------------------------------------

def _docstrings(tree: ast.AST) -> set[int]:
    """id() of every string node that is a docstring — prose, not behaviour."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def test_the_gate_never_deletes_the_store() -> None:
    """The whole design rests on this: the previous generation IS the rollback point.

    The installer's old migration cleared the store volume and kept a copy — that
    needed 3x the disk and raced a container that was still running. Nothing here
    may reintroduce either.

    Checked against the AST rather than the text, so the module stays free to
    EXPLAIN what it refuses to do without tripping its own gate.
    """
    tree = ast.parse((MIGRATOR_DIR / "store_generation.py").read_text(encoding="utf-8"))
    prose = _docstrings(tree)

    destructive = {"rmtree", "remove", "unlink", "rmdir", "removedirs"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            assert name not in destructive, (
                f"store_generation.py calls {name}() — the store gate is non-destructive "
                f"by design, and the old generation is the only rollback point there is"
            )
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            assert "rm -rf" not in node.value, (
                "store_generation.py builds an `rm -rf` command. Deleting the previous "
                "generation throws away the rollback point and races the container that "
                "is still holding it open."
            )


def test_the_migration_tool_and_the_gate_ship_together() -> None:
    """Two files, one image, no configurable path between them."""
    dockerfile = (MIGRATOR_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "scripts/qdrant_migrate.py" in dockerfile, (
        "the migrator image no longer carries qdrant_migrate.py — the gate would "
        "decide to migrate and then have nothing to migrate with"
    )
    assert "store_generation.py" in dockerfile


def test_verification_is_not_optional_after_an_import() -> None:
    """An import that was not verified is not a migration — counts are an estimate."""
    source = (MIGRATOR_DIR / "store_generation.py").read_text(encoding="utf-8")
    restore = source[source.index("def cmd_restore"):]
    assert '"import"' in restore and '"verify"' in restore, (
        "cmd_restore no longer runs both import and verify"
    )
    assert restore.index('"import"') < restore.index('"verify"')
