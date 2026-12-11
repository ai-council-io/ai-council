"""A project's component vocabulary: the names a `defect-component-*` tag may use (ADR-234, DF-7.3).

The vocabulary is the project's architecture groups and the first directory of each file's path
inside its repository, both spelled as the tag spells them (lowercase, `_` written as `-`). It is
read, never enforced: a component outside it is reported by the register, and a write naming one is
not refused (ADR-234, amendment DF-0.1).

What it does NOT do: guess where a repository starts. Paths are stored from the project root, usually
with the repository's directory first (`ai-council/services/…`) and sometimes without it, and the
graph cannot tell the two apart; the repository names come from the caller (state-service's list,
`repo_roots.repo_roots`). Without them the repository's own directory is taken for a component. A
file standing directly in a repository or in the project root names no component. Branch overlays
are not read apart: an overlay file only adds its directory, which widens the vocabulary.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from graph_service.repository import Neo4jRepository

# One seek on the :Entity(project_id) index; each row is a group name or the first two directories of
# a file's path (a segment followed by nothing is the file itself, not a directory).
VOCABULARY_CYPHER = (
    "MATCH (n:Entity) WHERE n.project_id = $pid AND (n:ArchGroup OR n:File) "
    "WITH n, CASE WHEN n:File THEN split(coalesce(n.path, ''), '/') ELSE [] END AS parts "
    "RETURN DISTINCT CASE WHEN n:ArchGroup THEN n.name END AS group_name, "
    "CASE WHEN size(parts) > 1 THEN parts[0] END AS first_dir, "
    "CASE WHEN size(parts) > 2 THEN parts[1] END AS second_dir"
)


def slug(name: str) -> str:
    """A name as a component tag spells it — the same spelling `defects_tool.component_slug` writes."""
    return name.strip().lower().replace("_", "-")


def vocabulary_of(rows: Iterable[Mapping[str, Any]], repo_roots: Sequence[str]) -> dict[str, Any]:
    """The vocabulary the rows of :data:`VOCABULARY_CYPHER` spell, the repositories' own directories dropped."""
    roots = {root.strip("/") for root in repo_roots if root.strip("/")}
    groups: set[str] = set()
    segments: set[str] = set()
    seen = False
    for row in rows:
        seen = True
        if row.get("group_name"):
            groups.add(slug(str(row["group_name"])))
        first, second = row.get("first_dir"), row.get("second_dir")
        directory = (second if first in roots else first) if first else None
        if directory:
            segments.add(slug(str(directory)))
    return {
        "analysed": seen,
        "groups": sorted(groups),
        "path_segments": sorted(segments),
        "components": sorted(groups | segments),
    }


async def read(repo: Neo4jRepository, project_id: str, *, repo_roots: Sequence[str]) -> dict[str, Any]:
    """The project's component vocabulary; ``analysed`` is false when its graph holds no file and no group."""
    return vocabulary_of(await repo.query(VOCABULARY_CYPHER, pid=project_id), repo_roots)
