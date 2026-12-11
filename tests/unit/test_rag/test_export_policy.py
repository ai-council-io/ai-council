"""What each kind of export may hand over (AF-28).

Every case here has a control case that must come out the other way, because a
probe with nothing to distinguish proves nothing: "tombstones are dropped" is
worthless without "a retired convention is NOT dropped", and "unlanded branch
work is withheld" is worthless without "a merged branch's entry travels".
"""

from __future__ import annotations

from ai_council_shared.branch_vocabulary import (
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
)
from ai_council_shared.export import (
    BranchAnchor,
    RawConvention,
    RawKnowledgeEntry,
    SubgraphExportResult,
)
from rag_service.export_policy import (
    DROPPED_CONVENTION_TOMBSTONE,
    DROPPED_KNOWLEDGE_TOMBSTONE,
    DROPPED_UNLANDED_BRANCH,
    ExportPolicy,
    apply_export_policy,
)

PID = "11111111-1111-1111-1111-111111111111"


def _conv(
    slug: str,
    *,
    enabled: str = "true",
    deleted_at: str = "",
    deleted_by: str = "",
    retired_by: str = "",
) -> RawConvention:
    return RawConvention(
        fqn=f"{PID}::convention/{slug}",
        name=slug, description="", severity="must", category="architecture",
        binding_conditions="", scope="project", enabled=enabled,
        author_ids="[]",
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
        deleted_at=deleted_at, deleted_by=deleted_by, retired_by=retired_by,
    )


def _entry(
    slug: str,
    *,
    deleted_at: str = "",
    branches: list[BranchAnchor] | None = None,
) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=f"{PID}::knowledge/note/{slug}",
        type="note", title=slug, content="body", format="markdown",
        tags="[]", affected_patterns="[]", author_ids="[]",
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
        deleted_at=deleted_at,
        branches=branches if branches is not None else [],
    )


def _anchor(
    name: str, *, is_default: str = "", status: str = BRANCH_STATUS_ACTIVE,
) -> BranchAnchor:
    return BranchAnchor(name=name, is_default=is_default, status=status)


def _fqns(result: SubgraphExportResult) -> tuple[list[str], list[str]]:
    return (
        [c.fqn for c in result.conventions],
        [k.fqn for k in result.knowledge_entries],
    )


# ---------------------------------------------------------------------------
# Convention tombstones — the core of AF-28
# ---------------------------------------------------------------------------


def test_user_export_drops_an_operator_deleted_convention() -> None:
    """The defect: it used to travel as merely disabled.

    The step that was supposed to drop it asserted convention deletion was a hard
    ``DETACH DELETE``, which stopped being true when soft delete landed.
    """
    subgraph = SubgraphExportResult(
        conventions=[
            _conv("deleted", enabled="false", deleted_at="2026-02-01T00:00:00Z",
                  deleted_by="uid-1"),
        ],
        knowledge_entries=[],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    assert _fqns(outcome.subgraph) == ([], [])
    assert outcome.dropped == {DROPPED_CONVENTION_TOMBSTONE: 1}


def test_user_export_keeps_a_retired_convention() -> None:
    """Control case. Retirement is policy history, not an operator's removal.

    Without this the previous test passes for a rule that simply drops everything
    inactive — which would silently strip the target project of every superseded
    rule and its explanation.
    """
    subgraph = SubgraphExportResult(
        conventions=[
            _conv("retired", enabled="false",
                  deleted_at="2026-02-01T00:00:00Z", retired_by="default-policy"),
        ],
        knowledge_entries=[],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    conventions, _ = _fqns(outcome.subgraph)
    assert conventions == [f"{PID}::convention/retired"]
    assert outcome.dropped == {}


def test_user_export_keeps_a_convention_that_is_merely_switched_off() -> None:
    """Second control case: the third reason for being inactive."""
    subgraph = SubgraphExportResult(
        conventions=[_conv("switched-off", enabled="false")],
        knowledge_entries=[],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    conventions, _ = _fqns(outcome.subgraph)
    assert conventions == [f"{PID}::convention/switched-off"]


def test_raw_snapshot_keeps_the_tombstone() -> None:
    """A backup that omits a deletion cannot replay it (ADR-023)."""
    subgraph = SubgraphExportResult(
        conventions=[
            _conv("deleted", enabled="false", deleted_at="2026-02-01T00:00:00Z"),
        ],
        knowledge_entries=[_entry("gone", deleted_at="2026-02-01T00:00:00Z")],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.RAW_SNAPSHOT)
    conventions, entries = _fqns(outcome.subgraph)
    assert len(conventions) == 1
    assert len(entries) == 1
    assert outcome.dropped == {}


def test_knowledge_tombstone_still_drops_for_a_user_export() -> None:
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("gone", deleted_at="2026-02-01T00:00:00Z"),
            _entry("live"),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/live"]
    assert outcome.dropped == {DROPPED_KNOWLEDGE_TOMBSTONE: 1}


# ---------------------------------------------------------------------------
# Branch scope
# ---------------------------------------------------------------------------


def test_user_export_withholds_knowledge_that_only_lives_on_unlanded_work() -> None:
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[_entry("wip", branches=[_anchor("feat/rewind")])],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    assert _fqns(outcome.subgraph) == ([], [])
    assert outcome.dropped == {DROPPED_UNLANDED_BRANCH: 1}


def test_user_export_carries_default_branch_knowledge() -> None:
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("stable", branches=[_anchor("stable", is_default="true")]),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/stable"]


def test_user_export_carries_knowledge_from_a_merged_branch() -> None:
    """``merged`` wins: that IS how a feature branch's knowledge joins mainline.

    The branch vocabulary makes the point explicitly, and treating a merged
    branch as unlanded would withhold most of a project's history.
    """
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("landed", branches=[
                _anchor("feat/done", status=BRANCH_STATUS_MERGED),
            ]),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/landed"]


def test_user_export_withholds_knowledge_from_an_abandoned_branch() -> None:
    """Deleted-without-merge is abandoned work, archived in the source.

    Exported and re-imported it used to come back live, on the target's default
    branch — a resurrection, not a copy.
    """
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("abandoned", branches=[
                _anchor("feat/dropped", status=BRANCH_STATUS_DELETED),
            ]),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    assert outcome.dropped == {DROPPED_UNLANDED_BRANCH: 1}


def test_a_deleted_default_branch_does_not_count_as_landed() -> None:
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("recycled", branches=[
                _anchor("stable", is_default="true", status=BRANCH_STATUS_DELETED),
            ]),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    assert outcome.dropped == {DROPPED_UNLANDED_BRANCH: 1}


def test_an_unanchored_entry_travels() -> None:
    """No anchors means it predates the migration, not that it is unlanded.

    Every reader sees such an entry today; dropping it would trade real knowledge
    for tidiness.
    """
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[_entry("legacy", branches=[])],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/legacy"]
    assert outcome.dropped == {}


def test_one_landed_anchor_is_enough() -> None:
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[
            _entry("both", branches=[
                _anchor("feat/wip"),
                _anchor("stable", is_default="true"),
            ]),
        ],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/both"]


def test_selective_copy_does_not_apply_the_branch_rule() -> None:
    """The user picked these rows off a list a branch-filtered read produced.

    Filtering again would discard something they saw and ticked — and say nothing
    about it beyond a smaller count.
    """
    subgraph = SubgraphExportResult(
        conventions=[],
        knowledge_entries=[_entry("wip", branches=[_anchor("feat/rewind")])],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.SELECTIVE_COPY)
    _, entries = _fqns(outcome.subgraph)
    assert entries == [f"{PID}::knowledge/note/wip"]
    assert outcome.dropped == {}


def test_selective_copy_still_drops_tombstones() -> None:
    """Control case for the one above: it is not simply "copy everything"."""
    subgraph = SubgraphExportResult(
        conventions=[
            _conv("deleted", enabled="false", deleted_at="2026-02-01T00:00:00Z"),
        ],
        knowledge_entries=[_entry("gone", deleted_at="2026-02-01T00:00:00Z")],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.SELECTIVE_COPY)
    assert _fqns(outcome.subgraph) == ([], [])
    assert outcome.dropped == {
        DROPPED_CONVENTION_TOMBSTONE: 1,
        DROPPED_KNOWLEDGE_TOMBSTONE: 1,
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def test_a_reason_that_dropped_nothing_is_absent_from_the_report() -> None:
    """Zero and "not applicable" are different claims.

    A zero reads as "we looked and there were none"; for a policy that does not
    apply the rule at all, that would be a lie about what was checked.
    """
    subgraph = SubgraphExportResult(
        conventions=[_conv("live")],
        knowledge_entries=[_entry("live", branches=[
            _anchor("stable", is_default="true"),
        ])],
    )
    outcome = apply_export_policy(subgraph, ExportPolicy.USER_EXPORT)
    assert outcome.dropped == {}
