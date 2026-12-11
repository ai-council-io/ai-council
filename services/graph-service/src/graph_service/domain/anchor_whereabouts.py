"""Where a file lies when a path anchor names none — beside the anchor's ``no_match`` verdict.

What it does not do, first: it is not stored and not a binding. It is computed on the answer that
shows a verdict (the write receipt, the read of one entry) and forgotten, because a file moves and a
stored "it is over there" would read exactly like a fresh one — the reason ``bound_examples`` is not
stored either. It looks a file up by its NAME, not by its path, so it is not a path road (those go
through ``file_scope``). It reads the base graph only, as the verdict does.

Why it exists (defect eb3d62c3, keycloak, 2026-11-16): an anchor written as a path to a Java file
answered "no match", and its author concluded that a path cannot anchor a Java file and fell back to
an anchored regex over the class FQN. The verdict was true — the file lives in another module — and
the answer lacked the one fact that makes it a one-line repair.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from graph_service.domain.pattern_bindings import NO_MATCH, PatternBinding

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: The key a ``pattern_bindings`` row carries the found paths under. Present only when a file of
#: the anchor's name was found: an empty list would read as "looked, and found it nowhere".
WHEREABOUTS_KEY = "elsewhere"

#: How many places are named. A name shared by more files than this is not a hint any more.
WHEREABOUTS_SHOWN = 3

#: A file name an author typed literally: no glob or regex character, and an extension.
_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.[A-Za-z0-9_]+")

def files_named_cypher() -> str:
    """Files of the project with one name, through the base graph's TEXT index on ``fqn``.

    The same pinning as the pattern count (``knowledge.counting.BASE_TEXT_INDEX_HINT``, read from there so
    the index has one spelling): ``CONTAINS '/<name>'`` keeps the index usable, and ``n.name``
    then decides exactly. Imported where it is used — ``knowledge`` imports this module.
    """
    from graph_service.domain.knowledge.counting import BASE_TEXT_INDEX_HINT  # noqa: PLC0415 — import cycle

    return (
        "// knowledge:dead-path-whereabouts\n"
        "MATCH (n:BaseEntity) " + BASE_TEXT_INDEX_HINT
        + "WHERE n.project_id = $pid AND n.fqn CONTAINS $tail AND n:File AND n.name = $name "
        "RETURN DISTINCT n.path AS path ORDER BY path LIMIT $limit"
    )


def file_name_of(pattern: str) -> str:
    """The file name *pattern* ends with when it is written as a path to one file, else ``""``."""
    if "/" not in pattern:
        return ""
    name = pattern.rstrip().rsplit("/", 1)[-1]
    return name if _FILE_NAME.fullmatch(name) else ""


def _wants_whereabouts(binding: PatternBinding) -> str:
    """The file name to look for, or ``""`` — only a dead path anchor with nothing to wait for."""
    if binding.verdict != NO_MATCH or binding.on_branches:
        return ""
    return file_name_of(binding.pattern)


async def _files_named(repo: Neo4jRepository, project_id: str, name: str) -> list[str]:
    rows = await repo.query(
        files_named_cypher(), pid=project_id, tail=f"/{name}", name=name,
        limit=WHEREABOUTS_SHOWN,
    )
    return [str(row.get("path") or "") for row in rows if row.get("path")]


async def with_whereabouts(
    repo: Neo4jRepository,
    project_id: str,
    bindings: Iterable[PatternBinding],
) -> list[dict[str, Any]]:
    """``bindings`` as rows, a dead path anchor's row naming where files of its name lie.

    A lookup that fails costs the hint, never the answer: the verdict is shown as it is, and the
    cause is logged (the hint is a convenience on a read that must not fail for it).
    """
    rows: list[dict[str, Any]] = []
    for binding in bindings:
        row = binding.as_dict()
        rows.append(row)
        name = _wants_whereabouts(binding)
        if not name:
            continue
        try:
            found = await _files_named(repo, project_id, name)
        except Exception:
            logger.warning(
                "Looking up files named %r for the dead anchor %r of project %s failed; the "
                "verdict is shown without where the file lies", name, binding.pattern, project_id,
                exc_info=True,
            )
            continue
        # A stored verdict can be older than the file: the file found may BE the anchor's own.
        own = binding.pattern.strip().lstrip("*/")
        elsewhere = [path for path in found if not path.endswith(own)]
        if elsewhere:
            row[WHEREABOUTS_KEY] = elsewhere
    return rows


__all__ = [
    "files_named_cypher",
    "WHEREABOUTS_KEY",
    "WHEREABOUTS_SHOWN",
    "file_name_of",
    "with_whereabouts",
]
