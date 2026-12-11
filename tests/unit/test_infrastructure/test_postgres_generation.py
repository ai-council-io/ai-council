"""The PostgreSQL cluster gate: what `docker compose up` decides, and when.

A data directory belongs to the major version that created it. Point an older
server at it and it refuses to start — honestly, non-destructively, and fatally
for the deploy:

    FATAL:  database files are incompatible with server
    DETAIL: The data directory was initialized by PostgreSQL version 17,
            which is not compatible with this version 15.19.

(measured on postgres:15-alpine against a directory postgres:17-alpine wrote,
2026-08-21). `pg_upgrade` only goes forward, so a DOWNGRADE has no vendor path at
all and the databases have to be carried across logically.

The stack carries them itself: PGDATA is versioned
(`/var/lib/postgresql/data/<generation>`), so a version that cannot open the old
layout gets an EMPTY directory next to it and the databases move through
``scripts/pg_migrate.py``. Nothing is ever deleted — the previous generation IS
the rollback point.

Every branch below is a decision the operator does not get to make at 2am, so
each one is pinned here rather than left to a comment. The decision is a pure
function of five observations, which is the whole reason it lives in Python and
not in the installer's bash.

The live counterpart of this file is a rehearsal on real containers (2026-08-21):
PostgreSQL 17 with 4,501 rows across two databases, migrated to 15 in one pass,
verified by row count and checksum, with roles, an enum, a view, jsonb holding
non-ASCII text, numeric, bytea, arrays and an advanced sequence all intact, and
the 17 directory still readable afterwards. These tests pin the decisions; that
rehearsal proved the movement.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "infrastructure" / "docker" / "pg-migrator" / "pg_generation.py"


def _load() -> Any:
    """Import the migrator module by path — it ships inside a tiny image, not a package."""
    assert MODULE_PATH.exists(), f"{MODULE_PATH} is gone — the compose gate has no logic left"
    spec = importlib.util.spec_from_file_location("pg_generation", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: @dataclass resolves annotations through
    # sys.modules[cls.__module__], which does not exist yet for a module loaded
    # by path alone.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _state(**overrides: Any) -> Any:
    gate = _load()
    base = {
        "target_major": 15,
        "target_generation": "g1",
        "target_major_on_disk": None,
        "other_generations_with_data": (),
        "running_major": None,
    }
    return gate.GenerationState(**{**base, **overrides})


def test_a_fresh_install_just_starts() -> None:
    """Nothing on disk, nothing answering: the overwhelmingly common case.

    It must not pay for the mechanism, and it must not be mistaken for the
    dangerous one below — an empty target with an intact old cluster beside it.
    """
    gate = _load()
    assert gate.decide(_state()).action == gate.NOOP


def test_a_generation_this_version_wrote_is_opened_directly() -> None:
    """The second deploy of the same release, and every restart after it."""
    gate = _load()
    decision = gate.decide(_state(target_major_on_disk=15))
    assert decision.action == gate.NOOP


@pytest.mark.parametrize("on_disk", [17, 16, 14])
def test_a_generation_another_major_wrote_is_refused(on_disk: int) -> None:
    """In BOTH directions. PostgreSQL does not read a foreign major either way, and
    the downgrade is the one this stack actually performs.

    Refusing here means compose never recreates the server, so the OLD container
    keeps serving: a missed deploy step becomes a stopped deploy, not an outage.
    """
    gate = _load()
    decision = gate.decide(_state(target_major_on_disk=on_disk))
    assert decision.action == gate.REFUSE
    assert "AI_COUNCIL_PG_STORE_GEN" in decision.reason, (
        "the refusal must name the variable that fixes it — an operator reading this "
        "at 2am has to be told the move, not just the problem"
    )


def test_an_empty_generation_beside_a_live_old_cluster_exports() -> None:
    """The migration itself: the one moment the old data is readable."""
    gate = _load()
    decision = gate.decide(_state(other_generations_with_data=("",), running_major=17))
    assert decision.action == gate.EXPORT


def test_an_empty_generation_beside_a_dead_old_cluster_refuses() -> None:
    """The most dangerous state in the table, and the one that looks healthiest.

    Starting empty here succeeds: PostgreSQL initialises the new generation, every
    service migrates a fresh schema onto it, and the deployment comes up green with
    no projects, no users and no forge credentials — beside an intact old cluster
    nobody has touched. Refusing is the only safe answer.
    """
    gate = _load()
    decision = gate.decide(_state(other_generations_with_data=("", "g1"), running_major=None))
    assert decision.action == gate.REFUSE
    assert "PREVIOUS release" in decision.reason


def test_the_legacy_layout_is_discovered_as_a_generation() -> None:
    """Deployments predating this mechanism keep their cluster at the volume root.

    That is precisely the one that needs migrating, so `""` has to be a generation
    the gate can see rather than a special case somebody remembers.
    """
    gate = _load()
    decision = gate.decide(_state(other_generations_with_data=("",), running_major=17))
    assert decision.action == gate.EXPORT
    assert "legacy layout" in decision.reason


def test_rolling_back_to_the_legacy_layout_is_a_noop() -> None:
    """Rollback is the previous release's pin plus an empty generation variable.

    If the gate did anything but stand aside here, rolling back would be the one
    operation you cannot perform in an emergency.
    """
    gate = _load()
    decision = gate.decide(
        _state(target_major=17, target_generation="", target_major_on_disk=17, running_major=17),
    )
    assert decision.action == gate.NOOP


def test_the_version_is_read_from_postgres_own_stamp(tmp_path: Path) -> None:
    """`PG_VERSION` is written by initdb; the gate maintains no stamp of its own.

    That is what makes "who owns this directory" answerable with no server running
    and nothing of ours to keep up to date.
    """
    gate = _load()
    assert gate.read_major(tmp_path) is None
    assert not gate.generation_has_data(tmp_path)
    (tmp_path / "PG_VERSION").write_text("17\n")
    assert gate.read_major(tmp_path) == 17
    assert gate.generation_has_data(tmp_path)


def test_an_unreadable_stamp_reads_as_unknown(tmp_path: Path) -> None:
    """Anything hand-edited or truncated must not be acted on as if it were a version."""
    gate = _load()
    (tmp_path / "PG_VERSION").write_text("not-a-version\n")
    assert gate.read_major(tmp_path) is None


def test_an_old_two_part_version_reads_its_major(tmp_path: Path) -> None:
    """Before 10, PostgreSQL wrote `9.6`. The part before the dot is what decides."""
    gate = _load()
    (tmp_path / "PG_VERSION").write_text("9.6\n")
    assert gate.read_major(tmp_path) == 9


def test_populated_generations_finds_the_root_and_the_siblings(tmp_path: Path) -> None:
    gate = _load()
    (tmp_path / "PG_VERSION").write_text("17\n")          # legacy layout
    (tmp_path / "g1").mkdir()
    (tmp_path / "g1" / "PG_VERSION").write_text("15\n")
    (tmp_path / "g2").mkdir()                              # target, empty
    (tmp_path / "notes").mkdir()                           # not a data directory
    assert gate.populated_generations(tmp_path, "g2") == ("", "g1")


def test_the_target_generation_is_never_reported_as_a_previous_one(tmp_path: Path) -> None:
    """Otherwise the gate would propose migrating a cluster into itself."""
    gate = _load()
    (tmp_path / "g1").mkdir()
    (tmp_path / "g1" / "PG_VERSION").write_text("15\n")
    assert gate.populated_generations(tmp_path, "g1") == ()
