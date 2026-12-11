"""The parent map of a repository's branches, read for loops (`count_parent_cycles`).

What this does NOT do: it reads no graph and writes nothing — `branches.sync_branches` hands it the
parent edges it has just written and reports the count (`SyncStats.cycles_after_write`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def count_parent_cycles(edges: Sequence[tuple[str, str]]) -> int:
    """How many branches sit ON a parent loop.

    Members of the loop only. A branch whose chain LEADS INTO a loop is not in it — its own
    lineage never returns to itself — and counting those would turn one twin pair into a number
    that looks like a repository-wide failure.

    Pure, and deliberately not a Cypher variable-length path: ``(b)-[:BRANCHED_FROM*1..]->(b)``
    over two and a half thousand branches asks the database to search for a cycle it may not
    find, per branch. The whole parent map is one row per branch, so walking it here is exact,
    linear, and testable without a graph.
    """
    parent = dict(edges)
    on_a_loop: set[str] = set()
    settled: set[str] = set()
    for start_name in parent:
        if start_name in settled:
            continue
        seen: dict[str, int] = {}
        node = start_name
        path: list[str] = []
        while node is not None and node not in settled:
            if node in seen:
                on_a_loop.update(path[seen[node]:])
                break
            seen[node] = len(path)
            path.append(node)
            node = parent.get(node)
        settled.update(path)
    return len(on_a_loop)
