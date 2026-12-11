"""What each kind of export is allowed to hand over, and why (AF-28).

Three callers take a subgraph snapshot through the same shared Cypher, and they
do NOT want the same rows:

``RAW_SNAPSHOT``
    The orchestrator's APOC-on-mutation backup and the DR restore it feeds
    (ADR-023). A backup that quietly omits rows is not a backup: replaying a
    deletion preserves audit causality, and a branch's knowledge has to come
    back where it was.

``USER_EXPORT``
    ``GET /export-knowledge`` and the MCP tool. A portable description of the
    project, so tombstones go (an operator wants the live rulebook, not its
    history) and so does knowledge that exists only on work in flight.

``SELECTIVE_COPY``
    Cross-project copy of an explicit selection (ADR-044). Tombstones cannot be
    in a selection built from live listings, and the branch rule must NOT apply:
    the list the user picked from was already branch-filtered by the read that
    produced it, so filtering again would silently drop a row the user saw and
    ticked.

Before this module the three shared one hard-coded step whose comment asserted
something that had stopped being true — that convention deletion was a hard
``DETACH DELETE``, so no convention tombstones existed. Soft delete landed in
AM-1.6.a-followup and the step was never revisited, so a deleted rule travelled
into the target project as merely disabled.

The branch rule, and what it is NOT
-----------------------------------

ADR-061 says plainly that branch scoping is a **relevance** boundary and not a
confidentiality one: knowledge lives beside the code it describes, and a reader
who can see the repository can see its branches. So this rule is not about
disclosure. It is about two things the bundle used to get wrong:

* **Collapse.** The bundle carried no branch at all, and the import anchors what
  it cannot place onto the target's default branches — "an imported bundle
  describes what is merged", in the import's own words. Everything therefore
  arrived as merged project-wide truth, including notes on a branch that had not
  landed.
* **Resurrection.** A branch abandoned without merging is recorded ``deleted``
  and its knowledge archived (ADR-061 §12). Exported and re-imported, that
  knowledge came back live.

Hence the rule below: an entry travels in a user export when it is anchored
somewhere that has actually landed — a live default branch, or any branch
recorded ``merged``, since a merge is precisely how a feature branch's knowledge
becomes the target's. Unanchored entries travel too: they predate the anchor
migration and are visible to every reader today, so dropping them would trade
real knowledge for tidiness.

The same rule judges each REVISION of an entry that travels (ADR-233, BR-D4): a
text standing only on work in flight stays behind, and is counted. A revision
that deletes the entry on a landed line travels like any other — leaving it
behind would hand that line the entry back.

Nothing is dropped silently. Every policy returns a count per reason, and the
callers put it in the response — a filter that reports "42 conventions" while
having discarded eight is how an export starts being trusted for something it
did not do.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum

from ai_council_shared.branch_vocabulary import (
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
)
from ai_council_shared.convention_state import is_operator_deleted
from ai_council_shared.export import (
    BranchAnchor,
    RawConvention,
    RawKnowledgeEntry,
    RawKnowledgeRevision,
    SubgraphExportResult,
)


class ExportPolicy(StrEnum):
    """Which contract a snapshot is being taken under."""

    RAW_SNAPSHOT = "raw_snapshot"
    USER_EXPORT = "user_export"
    SELECTIVE_COPY = "selective_copy"


#: Reason codes for the dropped counters. Stable strings — they reach the RPC
#: response and the operator's screen.
DROPPED_CONVENTION_TOMBSTONE = "convention_deleted_by_operator"
DROPPED_KNOWLEDGE_TOMBSTONE = "knowledge_deleted"
DROPPED_UNLANDED_BRANCH = "knowledge_on_unlanded_branch"
DROPPED_UNLANDED_REVISION = "knowledge_revision_on_unlanded_branch"


def _convention_is_tombstone(conv: RawConvention) -> bool:
    """The shared predicate, fed the raw Neo4j property view.

    Deliberately not re-implemented here: the domain, this policy and the UI all
    have to agree on what "deleted" means, and three copies of a three-way
    condition is how they stop agreeing.
    """
    return is_operator_deleted({
        "deleted_at": conv.deleted_at,
        "enabled": conv.enabled,
        "retired_by": conv.retired_by,
    })


def _knowledge_is_tombstone(entry: RawKnowledgeEntry) -> bool:
    return bool(entry.deleted_at)


def _anchor_has_landed(anchor: BranchAnchor) -> bool:
    """Is this anchor on work that is part of the project's mainline?

    A live default branch obviously is. A branch recorded ``merged`` is too —
    that IS how a feature branch's knowledge becomes the mainline's, and the
    branch vocabulary makes the point that ``merged`` wins over ``deleted``
    precisely so this knowledge is not treated as abandoned.
    """
    if anchor.status == BRANCH_STATUS_MERGED:
        return True
    return anchor.is_default == "true" and anchor.status != BRANCH_STATUS_DELETED


def _knowledge_is_unlanded(entry: RawKnowledgeEntry | RawKnowledgeRevision) -> bool:
    """True for an entry, or one of its revisions, that exists only on work that has not landed.

    A text with NO anchors is not unlanded — an entry so predates the anchor
    migration and every reader sees it today.
    """
    if not entry.branches:
        return False
    return not any(_anchor_has_landed(a) for a in entry.branches)


#: The policies under which a revision on work in flight stays behind — the ones whose entry rule does.
_REVISION_POLICIES = frozenset({ExportPolicy.USER_EXPORT})


def _landed_revisions(
    entry: RawKnowledgeEntry, policy: ExportPolicy, dropped: dict[str, int],
) -> RawKnowledgeEntry:
    """The entry with only the revisions ``policy`` may hand over, the rest counted in ``dropped``."""
    if policy not in _REVISION_POLICIES or not entry.revisions:
        return entry
    kept = [r for r in entry.revisions if not _knowledge_is_unlanded(r)]
    left = len(entry.revisions) - len(kept)
    if not left:
        return entry
    dropped[DROPPED_UNLANDED_REVISION] = dropped.get(DROPPED_UNLANDED_REVISION, 0) + left
    return replace(entry, revisions=kept)


@dataclass(frozen=True)
class _Rule:
    """One thing a policy may discard, and the policies that discard it."""

    reason: str
    policies: frozenset[ExportPolicy]
    #: Exactly one of these is set; the other says which half of the subgraph
    #: the rule judges.
    convention_predicate: Callable[[RawConvention], bool] | None = None
    knowledge_predicate: Callable[[RawKnowledgeEntry], bool] | None = None


_RULES: tuple[_Rule, ...] = (
    _Rule(
        reason=DROPPED_CONVENTION_TOMBSTONE,
        policies=frozenset({ExportPolicy.USER_EXPORT, ExportPolicy.SELECTIVE_COPY}),
        convention_predicate=_convention_is_tombstone,
    ),
    _Rule(
        reason=DROPPED_KNOWLEDGE_TOMBSTONE,
        policies=frozenset({ExportPolicy.USER_EXPORT, ExportPolicy.SELECTIVE_COPY}),
        knowledge_predicate=_knowledge_is_tombstone,
    ),
    _Rule(
        reason=DROPPED_UNLANDED_BRANCH,
        policies=frozenset({ExportPolicy.USER_EXPORT}),
        knowledge_predicate=_knowledge_is_unlanded,
    ),
)


@dataclass(frozen=True)
class PolicyOutcome:
    """The rows that may travel, and a count per reason for those that may not."""

    subgraph: SubgraphExportResult
    dropped: dict[str, int]


def apply_export_policy(
    subgraph: SubgraphExportResult, policy: ExportPolicy,
) -> PolicyOutcome:
    """Filter a freshly-fetched snapshot down to what ``policy`` may hand over.

    Runs after the selective-FQN filter and before author resolution, so the
    counts, the ``authors[]`` array and the bundle all describe the same rows.

    A reason appears in ``dropped`` only when it actually removed something: a
    zero would read as "we looked and there were none", which is a different
    claim from "this policy does not apply that rule at all".
    """
    conv_rules = [
        r for r in _RULES
        if policy in r.policies and r.convention_predicate is not None
    ]
    kn_rules = [
        r for r in _RULES
        if policy in r.policies and r.knowledge_predicate is not None
    ]
    dropped: dict[str, int] = {}

    conventions: list[RawConvention] = []
    for conv in subgraph.conventions:
        reason = next(
            (r.reason for r in conv_rules if r.convention_predicate(conv)),  # type: ignore[misc]
            "",
        )
        if reason:
            dropped[reason] = dropped.get(reason, 0) + 1
        else:
            conventions.append(conv)

    entries: list[RawKnowledgeEntry] = []
    for entry in subgraph.knowledge_entries:
        reason = next(
            (r.reason for r in kn_rules if r.knowledge_predicate(entry)),  # type: ignore[misc]
            "",
        )
        if reason:
            dropped[reason] = dropped.get(reason, 0) + 1
        else:
            entries.append(_landed_revisions(entry, policy, dropped))

    return PolicyOutcome(
        subgraph=SubgraphExportResult(
            conventions=conventions,
            knowledge_entries=entries,
        ),
        dropped=dropped,
    )


__all__ = [
    "DROPPED_CONVENTION_TOMBSTONE",
    "DROPPED_KNOWLEDGE_TOMBSTONE",
    "DROPPED_UNLANDED_BRANCH",
    "DROPPED_UNLANDED_REVISION",
    "ExportPolicy",
    "PolicyOutcome",
    "apply_export_policy",
]
