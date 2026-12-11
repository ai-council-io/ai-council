"""Retrieval adapters: one corpus, several ways of answering it (AM-8.2).

An adapter turns a question into a RANKED LIST OF ENTITY IDS. Every adapter must return the
same kind of identifier, or the columns are not comparable — a baseline that returns file
paths against a path that returns entities measures the units, not the retrieval.

## The grep baseline

Deliberately not clever, because a baseline's job is to be what a person would do instead: it
searches file names and file contents case-insensitively, ranks name matches before content
matches and more matching lines before fewer, and then expands each file to the entities
defined in it.

**What it structurally cannot reach is the point of the comparison.** `table/orders`,
`aggregate/Order`, `arch_group/infrastructure` are derived by analysis and defined by no file,
so grep cannot return them at any k. A scorecard that dropped those questions to make the
columns look alike would be comparing against a straw man; the ceiling belongs in the report.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["GrepFile", "grep_rank"]


@dataclass(frozen=True)
class GrepFile:
    """One file as the baseline sees it, plus what analysis says it defines."""

    path: str
    fqn: str
    text: str
    #: Entity FQNs this file defines, in a stable order. Empty is normal — a script or a
    #: config file defines nothing, and it should still be returnable as itself.
    defines: tuple[str, ...] = field(default_factory=tuple)


def grep_rank(query: str, files: list[GrepFile]) -> list[str]:
    """Ranked entity ids for ``query``, the way grep-plus-a-glance would produce them.

    Returns ``[]`` for a blank query: an empty needle matches every line of every file, which
    is not a search and would score as perfect recall.

    Ordering, in the order the keys are applied:

    1. a match in the file NAME first — that is the file a person opens, and what ``grep -l``
       plus a glance gives you;
    2. then more matching lines before fewer, the crude frequency signal a human reads
       straight off the grep output;
    3. then path, so the run is reproducible. A baseline that reorders between runs makes
       every comparison unfalsifiable.

    Each file contributes its own FQN followed by the entities it defines, so the expansion
    never outranks the thing grep actually found.
    """
    needle = query.strip().lower()
    if not needle:
        return []

    scored: list[tuple[int, int, str, GrepFile]] = []
    for candidate in files:
        name_hit = 0 if needle in candidate.path.rsplit("/", 1)[-1].lower() else 1
        lines = sum(
            1 for line in candidate.text.splitlines() if needle in line.lower()
        )
        if name_hit == 1 and lines == 0:
            continue
        # `-lines` so more matches sort first under an ascending sort.
        scored.append((name_hit, -lines, candidate.path, candidate))

    ranked: list[str] = []
    for _name_hit, _neg_lines, _path, candidate in sorted(scored, key=lambda s: s[:3]):
        ranked.append(candidate.fqn)
        ranked.extend(candidate.defines)
    return ranked
