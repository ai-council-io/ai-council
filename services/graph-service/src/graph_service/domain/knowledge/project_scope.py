"""The scope of project knowledge recorded by the HK-D25 writer rule."""

from __future__ import annotations

from dataclasses import dataclass

from graph_service.domain.pattern_bindings import UNKNOWN, LinkOutcome
from graph_service.domain.provenance import PROVENANCE_FILES


@dataclass(frozen=True)
class PlacementEvidence:
    code_bound: bool
    branch_named: bool
    links: LinkOutcome

    @property
    def allows_project_scope(self) -> bool:
        return not (
            self.code_bound or self.branch_named or self.links.error
            or any(binding.verdict == UNKNOWN or binding.on_branches for binding in self.links.bindings)
        )


def project_knowledge(entry: str = "k") -> str:
    """Recognize project scope, including the legacy default anchors of 03b7a061."""
    return (
        f"({entry}.line_unmeasured IS NOT NULL AND {entry}.held_reason IS NULL "
        f"AND {entry}.provisional_until IS NULL AND coalesce({entry}.is_draft, '') <> 'true' "
        f"AND coalesce({entry}.project_knowledge, "
        f"  coalesce({entry}.affected_patterns, '[]') = '[]' "
        f"  AND coalesce({entry}.{PROVENANCE_FILES}, '[]') = '[]' "
        f"  AND NOT EXISTS {{ MATCH ({entry})-[:DOCUMENTS]->() }} "
        f"  AND NOT EXISTS {{ MATCH ({entry})-[:ANCHORED_IN]->(scope_branch:Branch) "
        "    WHERE coalesce(scope_branch.is_default, 'false') <> 'true' }))"
    )


RESTRICT_TO_BRANCHES = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    "WHERE k.line_unmeasured IS NOT NULL AND coalesce(k.project_knowledge, true) "
    f"WITH k, {project_knowledge()} AS was_project SET k.project_knowledge = false "
    "WITH was_project WHERE was_project RETURN was_project"
)
