"""Pure before/after smell-delta computation (T11.5.c.2.b, ADR-027 amended).

Compares the task work-tree's smells (from the task-local analysis report,
schema ``knowledge/note/f0d1e89d6d4b43ca815bd94f63dcafeb``) against the main-branch smells
already in the graph (``graph.GetSmells``). Kept pure (no I/O, no proto) so it
is deterministic and unit-testable; the servicer maps the result onto the
``TaskAnalysisDelta`` proto.

Smell identity is ``(smell_type, entity_fqn || file_path)`` — both sides are
normalised to the same key so a smell on the same entity is recognised as "the
same" across task and main. The report carries ``smell_type``; ``GetSmells``
carries ``type`` — both are accepted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field


def _normalize(smell: Mapping[str, object]) -> dict[str, str]:
    """Coerce a task-report or graph smell row to the canonical string shape."""
    return {
        "smell_type": str(smell.get("smell_type") or smell.get("type") or ""),
        "severity": str(smell.get("severity") or ""),
        "category": str(smell.get("category") or ""),
        "description": str(smell.get("description") or ""),
        "entity_fqn": str(smell.get("entity_fqn") or ""),
        "file_path": str(smell.get("file_path") or ""),
    }


def _key(smell: Mapping[str, str]) -> tuple[str, str]:
    """Identity key: (smell_type, entity_fqn or file_path)."""
    return (smell["smell_type"], smell["entity_fqn"] or smell["file_path"])


def _sort_key(smell: Mapping[str, str]) -> tuple[str, str, str]:
    return (smell["smell_type"], smell["entity_fqn"], smell["file_path"])


@dataclass
class SmellDeltaResult:
    """Before/after smell delta. ``added``/``resolved`` are normalised smell
    dicts (deduped by identity, sorted for cache-stable output). All counts are
    over DISTINCT identities, so ``len(added) + unchanged_count == task_count``
    and ``len(resolved) + unchanged_count == main_count`` hold."""

    added: list[dict[str, str]] = field(default_factory=list)
    resolved: list[dict[str, str]] = field(default_factory=list)
    unchanged_count: int = 0
    main_count: int = 0
    task_count: int = 0


def compute_smell_delta(
    task_smells: Sequence[Mapping[str, object]],
    main_smells: Sequence[Mapping[str, object]],
) -> SmellDeltaResult:
    """Diff task smells against main smells by ``(smell_type, entity|file)``.

    * ``added``    — identities in the task report but NOT on main (introduced).
    * ``resolved`` — identities on main but NOT in the task report (resolved).
    * ``unchanged_count`` — identities present on both sides.

    Identities collapse duplicates (the same key appearing twice keeps the first
    occurrence). All counts are over distinct identities so the add/resolve/
    unchanged partition is exact (see ``SmellDeltaResult``).
    """
    task_norm = [_normalize(s) for s in task_smells]
    main_norm = [_normalize(s) for s in main_smells]

    task_by_key: dict[tuple[str, str], dict[str, str]] = {}
    for s in task_norm:
        task_by_key.setdefault(_key(s), s)
    main_by_key: dict[tuple[str, str], dict[str, str]] = {}
    for s in main_norm:
        main_by_key.setdefault(_key(s), s)

    added = sorted(
        (s for k, s in task_by_key.items() if k not in main_by_key),
        key=_sort_key,
    )
    resolved = sorted(
        (s for k, s in main_by_key.items() if k not in task_by_key),
        key=_sort_key,
    )
    unchanged_count = sum(1 for k in task_by_key if k in main_by_key)

    return SmellDeltaResult(
        added=added,
        resolved=resolved,
        unchanged_count=unchanged_count,
        main_count=len(main_by_key),
        task_count=len(task_by_key),
    )
