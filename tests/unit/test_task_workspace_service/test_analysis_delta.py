"""Tests for the pure before/after smell-delta (T11.5.c.2.b).

``compute_smell_delta`` is a pure transform over two smell lists (task report +
main graph), so it's tested with crafted dicts — deterministic, no I/O.
"""

from __future__ import annotations

from task_workspace_service.analysis_delta import compute_smell_delta


def _task(smell_type: str, entity_fqn: str = "", file_path: str = "",
          severity: str = "high") -> dict[str, str]:
    return {
        "smell_type": smell_type, "severity": severity, "category": "design",
        "description": f"{smell_type} on {entity_fqn or file_path}",
        "entity_fqn": entity_fqn, "file_path": file_path,
    }


def _main(smell_type: str, entity_fqn: str = "", file_path: str = "",
          severity: str = "high") -> dict[str, str]:
    # graph.GetSmells uses ``type`` (not ``smell_type``).
    return {
        "type": smell_type, "severity": severity, "category": "design",
        "description": f"{smell_type} on {entity_fqn or file_path}",
        "entity_fqn": entity_fqn, "file_path": file_path,
    }


class TestAddedResolvedUnchanged:
    def test_added_when_in_task_not_main(self) -> None:
        result = compute_smell_delta(
            task_smells=[_task("god_class", entity_fqn="p::class/New")],
            main_smells=[],
        )
        assert len(result.added) == 1
        assert result.added[0]["smell_type"] == "god_class"
        assert result.added[0]["entity_fqn"] == "p::class/New"
        assert result.resolved == []
        assert result.unchanged_count == 0

    def test_resolved_when_in_main_not_task(self) -> None:
        result = compute_smell_delta(
            task_smells=[],
            main_smells=[_main("long_method", entity_fqn="p::fn/old")],
        )
        assert result.added == []
        assert len(result.resolved) == 1
        # graph ``type`` key normalised to ``smell_type``.
        assert result.resolved[0]["smell_type"] == "long_method"
        assert result.unchanged_count == 0

    def test_unchanged_when_same_identity_both_sides(self) -> None:
        result = compute_smell_delta(
            task_smells=[_task("god_class", entity_fqn="p::class/Same")],
            main_smells=[_main("god_class", entity_fqn="p::class/Same")],
        )
        assert result.added == []
        assert result.resolved == []
        assert result.unchanged_count == 1

    def test_mixed(self) -> None:
        result = compute_smell_delta(
            task_smells=[
                _task("god_class", entity_fqn="p::class/Keep"),   # unchanged
                _task("dup_code", entity_fqn="p::class/New"),     # added
            ],
            main_smells=[
                _main("god_class", entity_fqn="p::class/Keep"),   # unchanged
                _main("long_method", entity_fqn="p::fn/Gone"),    # resolved
            ],
        )
        assert [s["smell_type"] for s in result.added] == ["dup_code"]
        assert [s["smell_type"] for s in result.resolved] == ["long_method"]
        assert result.unchanged_count == 1
        assert result.main_count == 2
        assert result.task_count == 2


class TestIdentityKey:
    def test_file_path_fallback_when_no_entity_fqn(self) -> None:
        # Same (type, file_path), no entity_fqn → matched as unchanged.
        result = compute_smell_delta(
            task_smells=[_task("large_file", file_path="src/big.py")],
            main_smells=[_main("large_file", file_path="src/big.py")],
        )
        assert result.unchanged_count == 1
        assert result.added == []

    def test_same_type_different_entity_not_matched(self) -> None:
        result = compute_smell_delta(
            task_smells=[_task("god_class", entity_fqn="p::class/A")],
            main_smells=[_main("god_class", entity_fqn="p::class/B")],
        )
        assert len(result.added) == 1
        assert len(result.resolved) == 1
        assert result.unchanged_count == 0

    def test_duplicate_identity_collapses(self) -> None:
        result = compute_smell_delta(
            task_smells=[
                _task("god_class", entity_fqn="p::class/Dup"),
                _task("god_class", entity_fqn="p::class/Dup"),
            ],
            main_smells=[],
        )
        # Counts are over distinct identities — the partition invariant
        # len(added) + unchanged == task_count must hold.
        assert len(result.added) == 1
        assert result.task_count == 1
        assert len(result.added) + result.unchanged_count == result.task_count


class TestDeterminism:
    def test_added_sorted_stably(self) -> None:
        result = compute_smell_delta(
            task_smells=[
                _task("z_smell", entity_fqn="p::z"),
                _task("a_smell", entity_fqn="p::a"),
            ],
            main_smells=[],
        )
        assert [s["smell_type"] for s in result.added] == ["a_smell", "z_smell"]
