"""The Qdrant store generation gate: what `docker compose up` decides, and when.

Qdrant guarantees storage compatibility across ONE minor version. Cross more
than that on an existing store and the server panics during collection load and
crash-loops, taking vector-service and every analysis with it — which is exactly
what a production deploy did on 2026-08-16.

The stack now carries the answer itself: the storage path is versioned
(`/qdrant/storage/<generation>`), so a version that cannot read the old layout
gets an EMPTY directory next to it and the points are carried across logically by
``scripts/qdrant_migrate.py``. Nothing is ever deleted — the previous generation
IS the rollback point.

Every branch below is a decision the operator does not get to make at 2am, so
each one is pinned here rather than left to a comment. The decision is a pure
function of five observations, which is the whole reason it lives in Python and
not in the installer's bash.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "infrastructure" / "docker" / "qdrant-migrator" / "store_generation.py"


def _load() -> Any:
    """Import the migrator module by path — it ships inside a tiny image, not a package."""
    assert MODULE_PATH.exists(), f"{MODULE_PATH} is gone — the compose gate has no logic left"
    spec = importlib.util.spec_from_file_location("store_generation", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: @dataclass resolves annotations through
    # sys.modules[cls.__module__], which does not exist yet for a module loaded
    # by path alone.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sg = _load()


def _state(**overrides: Any) -> Any:
    """A healthy steady state; each test perturbs exactly the field it is about."""
    defaults: dict[str, Any] = {
        "target_version": "1.19.0",
        "target_generation": "g2",
        "target_has_data": True,
        "target_stamp": "1.19.0",
        "other_generations_with_data": (),
        "running_version": "1.19.0",
    }
    defaults.update(overrides)
    return sg.GenerationState(**defaults)


# ---------------------------------------------------------------------------
# version arithmetic
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("older", "newer", "compatible"),
    [
        ("1.19.0", "1.19.0", True),    # same version
        ("1.19.0", "1.19.7", True),    # patch only
        ("1.18.3", "1.19.0", True),    # exactly one minor — qdrant's own guarantee
        ("1.13.6", "1.19.0", False),   # the production failure
        ("1.19.0", "1.21.0", False),   # two minors
        ("1.19.0", "2.0.0", False),    # major bump is never in-place
        ("2.0.0", "1.19.0", False),    # downgrade across a major
    ],
)
def test_one_minor_is_the_compatibility_window(older: str, newer: str, compatible: bool) -> None:
    assert sg.within_one_minor(older, newer) is compatible


@pytest.mark.parametrize("garbage", ["", "unknown", "1", "x.y.z", "1.x.0"])
def test_an_unreadable_version_is_never_assumed_compatible(garbage: str) -> None:
    """A version we cannot parse must not open the door — silence is not consent."""
    assert sg.within_one_minor(garbage, "1.19.0") is False
    assert sg.within_one_minor("1.19.0", garbage) is False


# ---------------------------------------------------------------------------
# the target generation already holds data — the ordinary restart
# ---------------------------------------------------------------------------

def test_a_plain_restart_does_nothing() -> None:
    decision = sg.decide(_state())
    assert decision.action == sg.NOOP


def test_a_one_minor_bump_is_left_to_qdrant() -> None:
    """Qdrant migrates its own store across a single minor; moving it would be waste."""
    decision = sg.decide(_state(target_version="1.19.0", target_stamp="1.18.3"))
    assert decision.action == sg.NOOP


def test_a_stamped_store_more_than_one_minor_behind_refuses_and_names_the_knob() -> None:
    """This is the production failure, caught BEFORE the qdrant container is recreated.

    Refusing here is what keeps the old container running: compose does not
    recreate a service whose dependency failed, so the stack stays up instead of
    crash-looping.
    """
    decision = sg.decide(_state(target_version="1.19.0", target_stamp="1.13.6"))
    assert decision.action == sg.REFUSE
    assert "AI_COUNCIL_QDRANT_STORE_GEN" in decision.reason, (
        "the refusal must name the variable to bump — an operator reading this at 2am "
        "otherwise reaches for shard_key_mapping.json, which destroys 99% of the points"
    )


def test_an_unstamped_store_falls_back_to_the_running_server() -> None:
    """Stores written before this gate existed carry no stamp; the live server knows."""
    decision = sg.decide(_state(target_stamp=None, running_version="1.13.6"))
    assert decision.action == sg.REFUSE


def test_an_unstamped_store_with_nothing_answering_is_left_alone() -> None:
    """A `compose down && up` on an unstamped store must not become an outage.

    We cannot know who wrote it and we will not guess. This is no worse than the
    behaviour before the gate existed, and it self-heals: qdrant-restore stamps
    the generation on the first successful boot.
    """
    decision = sg.decide(_state(target_stamp=None, running_version=None))
    assert decision.action == sg.NOOP


# ---------------------------------------------------------------------------
# the target generation is empty — fresh install or a migration
# ---------------------------------------------------------------------------

def test_a_fresh_install_does_nothing() -> None:
    decision = sg.decide(_state(
        target_has_data=False, target_stamp=None,
        other_generations_with_data=(), running_version=None,
    ))
    assert decision.action == sg.NOOP


def test_an_empty_store_with_a_live_server_does_nothing() -> None:
    """Server up, no data anywhere: a fresh stack being restarted, not a migration."""
    decision = sg.decide(_state(
        target_has_data=False, target_stamp=None,
        other_generations_with_data=(), running_version="1.19.0",
    ))
    assert decision.action == sg.NOOP


def test_a_new_generation_beside_a_populated_one_exports() -> None:
    """The production upgrade path: 1.13.6 store in the legacy layout, 1.19.0 arriving."""
    decision = sg.decide(_state(
        target_version="1.19.0", target_generation="g2",
        target_has_data=False, target_stamp=None,
        other_generations_with_data=("",), running_version="1.13.6",
    ))
    assert decision.action == sg.EXPORT


def test_a_new_generation_exports_even_when_the_versions_are_compatible() -> None:
    """A new generation is a DIFFERENT directory — qdrant cannot reach the old one.

    Compatibility says nothing here: the points have to be carried across
    whatever the version gap is.
    """
    decision = sg.decide(_state(
        target_version="1.19.0", target_has_data=False, target_stamp=None,
        other_generations_with_data=("g1",), running_version="1.19.0",
    ))
    assert decision.action == sg.EXPORT


def test_a_populated_store_that_nothing_can_read_refuses() -> None:
    """Export needs the OLD server alive — it is the only thing that can open that store.

    Refusing beats starting empty: an empty new generation with the old one
    sitting untouched beside it looks healthy and answers every query with
    nothing.
    """
    decision = sg.decide(_state(
        target_has_data=False, target_stamp=None,
        other_generations_with_data=("",), running_version=None,
    ))
    assert decision.action == sg.REFUSE
    assert "qdrant_migrate.py" in decision.reason, (
        "an operator who cannot bring the old server back needs the manual recipe"
    )


# ---------------------------------------------------------------------------
# reading the state off a real directory tree
# ---------------------------------------------------------------------------

def test_a_generation_holding_collections_counts_as_populated(tmp_path: Path) -> None:
    (tmp_path / "g2" / "collections" / "code_elements").mkdir(parents=True)
    assert sg.generation_has_data(tmp_path / "g2") is True


def test_an_empty_or_missing_generation_is_not_populated(tmp_path: Path) -> None:
    assert sg.generation_has_data(tmp_path / "never-created") is False
    (tmp_path / "g2" / "collections").mkdir(parents=True)
    assert sg.generation_has_data(tmp_path / "g2") is False, (
        "an empty collections/ directory is what qdrant leaves on a fresh boot"
    )


def test_the_legacy_layout_is_discovered_as_a_generation(tmp_path: Path) -> None:
    """Deployments that predate this gate keep their store at the storage root."""
    (tmp_path / "collections" / "architecture").mkdir(parents=True)
    assert sg.populated_generations(tmp_path, target_generation="g2") == ("",)


def test_the_target_generation_is_never_reported_as_a_migration_source(tmp_path: Path) -> None:
    (tmp_path / "g2" / "collections" / "quality").mkdir(parents=True)
    assert sg.populated_generations(tmp_path, target_generation="g2") == ()


def test_generations_are_discovered_beside_each_other(tmp_path: Path) -> None:
    (tmp_path / "g1" / "collections" / "architecture").mkdir(parents=True)
    (tmp_path / "g2" / "collections" / "architecture").mkdir(parents=True)
    assert sg.populated_generations(tmp_path, target_generation="g2") == ("g1",)


def test_a_staged_dump_is_recognised_and_short_circuits(tmp_path: Path) -> None:
    """The second preflight run of a deploy must not undo the first one.

    A deploy runs the gate twice: once alone (old server alive, dump taken) and
    once as qdrant's dependency, by which time compose has already destroyed the
    old container. Without this short-circuit the second run sees a populated old
    generation with nothing answering and refuses the deploy it is part of.
    """
    (tmp_path / "dump-legacy-1").mkdir()
    (tmp_path / "dump-legacy-1" / "manifest.json").write_text("{}")
    (tmp_path / sg.PENDING_FILENAME).write_text(
        '{"generation": "g2", "dump": "%s"}' % (tmp_path / "dump-legacy-1"),
    )
    assert sg._staged_dump(tmp_path, "g2") == tmp_path / "dump-legacy-1"


def test_a_dump_without_a_manifest_is_not_staged(tmp_path: Path) -> None:
    """qdrant_migrate.py writes the manifest LAST — no manifest means it did not finish."""
    (tmp_path / "dump-legacy-1").mkdir()
    (tmp_path / sg.PENDING_FILENAME).write_text(
        '{"generation": "g2", "dump": "%s"}' % (tmp_path / "dump-legacy-1"),
    )
    assert sg._staged_dump(tmp_path, "g2") is None


def test_a_dump_staged_for_another_generation_is_ignored(tmp_path: Path) -> None:
    """After a rollback the target generation changes; the old dump is not for it."""
    (tmp_path / "dump-legacy-1").mkdir()
    (tmp_path / "dump-legacy-1" / "manifest.json").write_text("{}")
    (tmp_path / sg.PENDING_FILENAME).write_text(
        '{"generation": "g2", "dump": "%s"}' % (tmp_path / "dump-legacy-1"),
    )
    assert sg._staged_dump(tmp_path, "g3") is None
    assert sg._staged_dump(tmp_path, "") is None


def test_no_marker_means_nothing_is_staged(tmp_path: Path) -> None:
    assert sg._staged_dump(tmp_path, "g2") is None


def test_the_stamp_round_trips(tmp_path: Path) -> None:
    gen = tmp_path / "g2"
    gen.mkdir()
    assert sg.read_stamp(gen) is None
    sg.write_stamp(gen, "1.19.0")
    assert sg.read_stamp(gen) == "1.19.0"


def test_a_corrupt_stamp_reads_as_unknown(tmp_path: Path) -> None:
    """A truncated or hand-edited stamp must degrade to 'unknown', not to a wrong answer."""
    gen = tmp_path / "g2"
    gen.mkdir()
    (gen / sg.STAMP_FILENAME).write_bytes(b"\xff\xfe not a version at all \x00")
    assert sg.read_stamp(gen) is None
