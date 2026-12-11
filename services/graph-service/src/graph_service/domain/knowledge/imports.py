"""Importing knowledge entries from a bundle another installation exported.

`import_knowledge` is the counterpart of `conventions.import_convention`: the same atomic
exists-check and suffix-on-conflict in one Cypher round-trip, so both produce the same suffix for
the same (source fqn, export time). An imported entry is linked to the code and files it cites
(`_link_imported`, `link_imported_citation`) and gets back the branch anchors the bundle carried
(`_place_imported_anchors`); an entry the import created gets the revisions the bundle carried with it, each on
its own branches (`replay_imported_revisions`, BR-4.3d-2). Building an entry's properties and anchoring a new entry
are borrowed from `graph_service.domain.knowledge.entries`, which imports nothing from here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.content_hash import knowledge_content_hash

from graph_service.diagram_validation import STATE_UNVALIDATED, STATE_VALID, needs_validation
from graph_service.domain.anchors import IncomingAnchor, place_incoming_anchors, restore_anchors
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.import_state import carried_state_props, state_flag, state_value
from graph_service.domain.knowledge.anchoring import _anchor_new_entry
from graph_service.domain.knowledge.linking import _link_and_record
from graph_service.domain.knowledge.node_props import _build_knowledge_props
from graph_service.domain.knowledge.provenance_links import link_touched_files, record_knowledge_provenance
from graph_service.domain.knowledge.revisions import (
    LineText,
    RevisionAnchor,
    RevisionNotWrittenError,
    write_revision,
)
from graph_service.domain.pattern_bindings import PATTERN_BINDINGS
from graph_service.domain.provenance import (
    MAX_CITED_FILES,
    NO_CITATION,
    PROVENANCE_FILES,
    PROVENANCE_SOURCE,
    SOURCE_IMPORT,
    Citation,
    read_provenance,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


async def _write_imported_entry(
    repo: Neo4jRepository, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
) -> list[dict[str, Any]]:
    """The import statement, in a transaction naming its label: on a store where nothing has written an
    entry yet the statement would otherwise look it up by ``fqn`` with no index (KR-29)."""
    from graph_service.domain.conventions import _IMPORT_NODE_CYPHER  # noqa: PLC0415 — avoid cycle at module load

    async with repo.write_transaction("KnowledgeEntry") as tx:
        return await tx.query(_IMPORT_NODE_CYPHER.format(label="KnowledgeEntry"), **params)


async def import_knowledge(
    repo: Neo4jRepository,
    *,
    project_id: str,
    target_fqn: str,
    source_fqn: str,
    entry_type: str,
    title: str,
    content: str,
    fmt: str,
    tags: list[str],
    affected_patterns: list[str],
    author_ids: list[str],
    carried_state: Mapping[str, str] | None = None,
    branches: Sequence[IncomingAnchor] | None = None,
    on_conflict: str = "rename",
) -> dict[str, Any]:
    """Atomic exists-check + upsert at target, twin, or suffixed FQN.

    Returns ``{"final_fqn", "was_renamed", "was_overwritten", "was_adopted",
    "was_unchanged", "suffix_hash"}``.

    ``carried_state`` replays how the entry STOOD in the source project — the
    soft-delete stamp, draft ownership, the provisional deadline, the archive
    stamps, the provenance. ``provisional_until`` is the one to keep in mind:
    every delivery query filters it out, so an entry that arrives without it has
    been promoted from machine draft to verified truth by nothing more than a
    round-trip. See :mod:`graph_service.domain.import_state`.

    ``branches`` re-places the entry where it lived (ADR-061). Only on branches
    the target already has, and only where the bundle says which one
    unambiguously; an entry that ends up with no anchor falls back to the
    project's defaults, which is what "an imported bundle describes what is
    merged" means.

    Identity is (FQN, body hash), not FQN alone — and for knowledge the body
    hash carries most of the weight, because the FQN is a random UUID.  An
    entry the source project re-created (new UUID, same text) arrives under an
    FQN this project has never seen; without the hash it would land as a
    second, duplicate node.  So when ``target_fqn`` is free we look for a live
    non-draft TWIN — same project, same ``content_hash`` — and adopt it
    instead.  Tombstones and drafts are never adopted.

    Re-importing unchanged data writes nothing and reports ``was_unchanged``;
    see the import-path comment in ``graph_service.domain.conventions``.
    """
    # `target_fqn` only. `source_fqn` names an entry in the SOURCE project, and
    # qualifying it with THIS project's id would silently re-point the import at a
    # local entry that happens to share a slug. A bare source fqn is ambiguous by
    # construction and is left to fail loudly rather than resolve wrongly.
    target_fqn = qualify_fqn(project_id, target_fqn)
    # Reuse the convention-side helper — both modules share the
    # ``-imported-<hash8>`` suffix protocol + cross-project boundary
    # check.  Lazy import avoids module-load cycle.
    from graph_service.domain.conventions import (  # noqa: PLC0415 — avoid cycle at module load
        _compute_import_suffix,
        _import_result,
        _validate_import_target_fqn,
    )
    _validate_import_target_fqn(project_id, target_fqn)
    suffix = _compute_import_suffix(source_fqn)
    suffixed_fqn = f"{target_fqn}-imported-{suffix}"

    now = datetime.now(UTC).isoformat()
    on_create_props = _build_knowledge_props(
        entry_type, title, content, fmt, tags, affected_patterns,
        project_id, now,
        author_ids=author_ids,
        # Import deliberately does not validate (it must keep the source bundle's body
        # byte-for-byte, or content_hash stops matching the hash rag-service computed
        # over it). But "we did not look" must not be stamped as "valid" — that is the
        # lie this feature exists to stop telling. The revalidation sweep picks them up.
        validation_state=(
            STATE_UNVALIDATED if needs_validation(content, fmt) else STATE_VALID
        ),
        # An entry that arrived in a bundle came from an import, and saying
        # "session" would attribute it to somebody working here. The bundle's own
        # provenance, when it carries any, overwrites this below.
        provenance_source=SOURCE_IMPORT,
    )
    # Replay the source's standing: the soft-delete stamp, draft ownership, the
    # provisional deadline, the archive stamps and the provenance. Absent keys
    # leave the builder's values in place.
    on_create_props.update(carried_state_props("KnowledgeEntry", carried_state))
    # Provenance stamp — lets a re-import match its own prior node at
    # ``target_fqn`` (the import-decision CASE keys on this).
    on_create_props["imported_source_fqn"] = source_fqn
    # ON MATCH preserves the original created_at (re-import is
    # idempotent — bundle content updates without resetting age).
    on_match_props = {k: v for k, v in on_create_props.items() if k != "created_at"}

    records = await _write_imported_entry(
        repo,
        candidate=target_fqn,
        suffixed=suffixed_fqn,
        source_fqn=source_fqn,
        pid=project_id,
        content_hash=on_create_props["content_hash"],
        # A tombstone or a draft must not adopt somebody else's live entry:
        # the first would resurrect deleted text under a live node, the second
        # would publish a private draft.  Both land as their own node instead.
        dedup_by_hash=not (
            state_value(carried_state, "deleted_at")
            or state_flag(carried_state, "is_draft")
        ),
        overwrite=(on_conflict == "overwrite"),
        on_create_props=on_create_props,
        on_match_props=on_match_props,
    )
    result = _import_result(records, target_fqn, suffix, kind="knowledge")
    await _place_imported_anchors(
        repo, project_id=project_id, result=result, source_fqn=source_fqn, branches=branches,
    )
    result.update(
        await _link_imported(repo, project_id, result, affected_patterns, carried_state),
    )
    return result


async def _link_imported(
    repo: Neo4jRepository,
    project_id: str,
    result: Mapping[str, Any],
    patterns: list[str],
    carried_state: Mapping[str, str] | None,
) -> dict[str, Any]:
    """The imported entry's `DOCUMENTS`, written in the call that wrote the entry.

    Through `_link_and_record`, the one road every other write takes. Until 2026-10-23 an import
    left this to ONE rebind of the whole project after its last entry, so an import cut short wrote
    nodes and no edges — 1 640 of them on keycloak-bench — and a repeat in which every entry came
    back unchanged skipped that rebind, leaving them unbound for good. So an unchanged entry with
    no binding decision on it (`pattern_bindings` never written) is linked too; an unchanged one
    that has its decision is not touched, which keeps a replay import the no-op it is.

    A tombstone documents nothing: a deleted entry is never linked by any road.

    Returns ``relinked`` (this call ran the linker), ``link_count`` (the edges the linker reports
    the entry holds after it; 0 when it did not run) and ``link_error`` (why the edges could not be
    replaced, ``""`` when they were — the entry then keeps the edges it had).
    """
    fqn = str(result.get("final_fqn") or "")
    skip = not fqn or bool(state_value(carried_state, "deleted_at"))
    if not skip and result.get("was_unchanged"):
        rows = await repo.query(_LINK_DECISION_CYPHER, fqn=fqn)
        skip = bool(rows and rows[0].get("decided"))
    if skip:
        return {"relinked": False, "link_count": 0, "link_error": ""}
    try:
        outcome = await _link_and_record(repo, project_id, fqn, patterns)
    except Exception as exc:  # noqa: BLE001 — the entry is written; the receipt says why it is not linked
        logger.warning("Could not link imported knowledge %s", fqn, exc_info=True)
        return {"relinked": False, "link_count": 0, "link_error": f"linking failed: {exc}"}
    return {"relinked": True, "link_count": outcome.linked, "link_error": outcome.error}


#: Whether the linker has ever taken its decision about an entry — `_STORE_BINDINGS_CYPHER` writes
#: it on every road that links.
_LINK_DECISION_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    f"RETURN k.{PATTERN_BINDINGS} IS NOT NULL AS decided"
)

#: Whether an entry reaches any file it cites — what a repeat import asks before linking the citation
#: of an unchanged entry again.
HOLDS_TOUCHED_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    "RETURN EXISTS { MATCH (k)-[:TOUCHED]->() } AS touched"
)


def carried_citation(carried_state: Mapping[str, str] | None) -> list[str] | None:
    """The files an imported entry's source said it rests on; ``None`` when the bundle said nothing.

    Read as every reader reads `provenance_files` (`read_provenance`) and held to the cap every
    writer of it applies, so one entry's linking resolves at most `MAX_CITED_FILES` paths whatever
    a bundle carries.
    """
    if not state_value(carried_state, PROVENANCE_FILES):
        return None
    return read_provenance(dict(carried_state or {}))["cited_files"][:MAX_CITED_FILES]


# Why a function of its own, called by the servicer after `import_knowledge`: the citation is read
# against the TARGET's repository roots, which only the servicer asks state-service for (`_citation`,
# as for every written entry). Before it an import carried `provenance_files` and wrote no edge from
# it — measured 2026-10-23, live keycloak 762 `:TOUCHED` edges on 264 entries, the same entries in
# keycloak-bench 0 — so an imported base was delivered more narrowly than its source.
async def link_imported_citation(
    repo: Neo4jRepository,
    project_id: str,
    result: Mapping[str, Any],
    citation: Citation,
    carried_state: Mapping[str, str] | None,
) -> dict[str, Any]:
    """The imported entry's `:TOUCHED` edges, written as `store_knowledge` writes them.

    What it does not do: link for a tombstone, an entry the import did not land, or a bundle citing
    nothing; nor link a file the target has not analysed — nothing relinks that when the analysis
    comes later, a repeat import does. An unchanged entry that reaches a file it cites is left as it
    is; one that reaches none — what every import before this left — is linked.

    Returns ``cited_link_count`` (edges written; 0 when nothing ran) and, when the write failed,
    ``link_error`` naming it after whatever the `DOCUMENTS` linking said.
    """
    fqn = str(result.get("final_fqn") or "")
    if not fqn or not citation.usable() or state_value(carried_state, "deleted_at"):
        return {"cited_link_count": 0}
    if result.get("was_unchanged"):
        rows = await repo.query(HOLDS_TOUCHED_CYPHER, fqn=fqn)
        if rows and rows[0].get("touched"):
            return {"cited_link_count": 0}
    source = state_value(carried_state, PROVENANCE_SOURCE) or SOURCE_IMPORT
    try:
        linked = await link_touched_files(repo, project_id, fqn, citation, source=source)
    except Exception as exc:  # noqa: BLE001 — the entry is written; the receipt says why it reaches no file
        logger.warning("Could not link the cited files of imported knowledge %s", fqn, exc_info=True)
        causes = [str(result.get("link_error") or ""), f"linking the cited files failed: {exc}"]
        return {"cited_link_count": 0, "link_error": "; ".join(c for c in causes if c)}
    return {"cited_link_count": linked}


@dataclass(frozen=True)
class IncomingRevision:
    """One revision a bundle carried with its entry (format 1.4; ADR-233, BR-D4), before it is written.

    A tombstone carries no text. ``author_ids`` are already the target's users; ``citation`` holds the files the
    text rested on, with the target's repository roots, and ``provenance_source`` where that claim came from.
    """

    branches: tuple[IncomingAnchor, ...]
    based_on: tuple[str, ...] = ()
    title: str = ""
    content: str = ""
    fmt: str = "markdown"
    tags: tuple[str, ...] = ()
    author_ids: tuple[str, ...] = ()
    tombstone: bool = False
    citation: Citation = NO_CITATION
    provenance_source: str = ""


def _landed_new(result: Mapping[str, Any]) -> bool:
    """Whether the import created the entry's node: an overwritten, adopted or unchanged one already stood here, with
    anchors and texts of its own."""
    return bool(result.get("final_fqn")) and not any(
        result.get(k) for k in ("was_overwritten", "was_adopted", "was_unchanged")
    )


@dataclass(frozen=True)
class CarriedRevisions:
    """The revisions a bundle carried with one entry, and what their hashes are derived with: the entry's kind and
    patterns, as the entry's own hash is. ``same_project`` — a restore into the project the bundle came from, where a
    task stand's id on an anchor may still name a stand (`restore_anchors`)."""

    entry_type: str
    affected_patterns: tuple[str, ...]
    revisions: tuple[IncomingRevision, ...]
    same_project: bool = False


# Why a function of its own, called by the servicer after `import_knowledge`, as `link_imported_citation` is: the
# revisions' citations are read against the TARGET's repository roots, which only the servicer asks for.
async def replay_imported_revisions(
    repo: Neo4jRepository, project_id: str, result: Mapping[str, Any], carried: CarriedRevisions,
) -> dict[str, Any]:
    """Write the revisions a bundle carried with an entry, in its order, through the one revision writer.

    What it does not do: write a revision for an entry that already stood here (overwritten, adopted, unchanged) —
    its own texts and anchors stay, and the bundle's are counted as ``revisions_not_replayed``, not matched against
    them; write a revision none of whose branches the target has unambiguously (a revision bound to no branch is read
    by everyone) — counted as ``revisions_unplaced``; carry a tombstone's ``merged_into`` (an fqn in the source).

    A revision's ``content_hash`` is derived from its text with the entry's kind and patterns, as the entry's own is,
    so it is the value the source holds and the ``based_on`` of the revision that followed names it here too.
    """
    counts: dict[str, Any] = {"revisions_written": 0, "revisions_not_replayed": 0, "revisions_unplaced": 0}
    if carried.revisions and not _landed_new(result):
        counts["revisions_not_replayed"] = len(carried.revisions)
        return counts
    causes: list[str] = []
    for incoming in carried.revisions:
        written = await _write_imported_revision(repo, project_id, str(result["final_fqn"]), incoming, carried)
        counts["revisions_written" if written else "revisions_unplaced"] += 1
        if written:
            causes.append(await _cite_imported_revision(repo, project_id, written, incoming))
    if any(causes):
        counts["link_error"] = "; ".join(c for c in (str(result.get("link_error") or ""), *causes) if c)
    return counts


def _revision_hash(incoming: IncomingRevision, carried: CarriedRevisions) -> str:
    if incoming.tombstone:
        return ""
    return knowledge_content_hash(
        entry_type=carried.entry_type, title=incoming.title, content=incoming.content, fmt=incoming.fmt,
        tags=list(incoming.tags), affected_patterns=list(carried.affected_patterns),
    )


async def _write_imported_revision(
    repo: Neo4jRepository, project_id: str, entry_fqn: str, incoming: IncomingRevision, carried: CarriedRevisions,
) -> str | None:
    """The revision's address, or ``None`` when none of its branches is here — or one left the graph meanwhile."""
    placed, refused = await place_incoming_anchors(
        repo, project_id=project_id, incoming=incoming.branches, same_project=carried.same_project,
    )
    if not placed:
        logger.warning(
            "imported entry %s: a revision is not written — none of its branches is here unambiguously "
            "(unknown %s, ambiguous %s)", entry_fqn, refused.unknown_branches, refused.ambiguous_branches,
        )
        return None
    text = {"title": incoming.title, "content": incoming.content, "fmt": incoming.fmt, "tags": incoming.tags}
    source = LineText(
        anchors=tuple(RevisionAnchor(a.branch_fqn, a.properties) for a in placed), based_on=incoming.based_on,
        content_hash=_revision_hash(incoming, carried), author_ids=incoming.author_ids, tombstone=incoming.tombstone,
        **({} if incoming.tombstone else text),
    )
    try:
        recorded = await write_revision(repo, project_id=project_id, entry_fqn=entry_fqn, source=source)
    except RevisionNotWrittenError:
        logger.warning("imported entry %s: a revision is not written — a branch left the graph", entry_fqn)
        return None
    return recorded.fqn if recorded else None


async def _cite_imported_revision(
    repo: Neo4jRepository, project_id: str, revision_fqn: str, incoming: IncomingRevision,
) -> str:
    """The revision's citation, on the revision and on its marks of the entry's TOUCHED links — the road every
    citation of a text takes (`record_knowledge_provenance`). Why it could not be written, ``""`` when it was or
    there was nothing to write."""
    if incoming.tombstone or not incoming.citation.usable():
        return ""
    try:
        outcome = await record_knowledge_provenance(
            repo, project_id, revision_fqn,
            citation=incoming.citation, source=incoming.provenance_source or SOURCE_IMPORT,
        )
    except Exception as exc:  # noqa: BLE001 — the revision is written; the receipt says why it cites nothing
        logger.warning("Could not record the citation of imported revision %s", revision_fqn, exc_info=True)
        return f"citing the files of {revision_fqn} failed: {exc}"
    return str(outcome.get("error") or "")


async def _place_imported_anchors(
    repo: Neo4jRepository,
    *,
    project_id: str,
    result: Mapping[str, Any],
    source_fqn: str,
    branches: Sequence[IncomingAnchor] | None,
) -> None:
    """Anchor an imported entry, preferring where it actually lived.

    An imported entry needs a branch like any other (ADR-061 §14). The import writes its node with
    a raw MERGE rather than through ``create_knowledge``, so without this it would arrive
    unanchored — invisible the moment reads narrow to branches, and only rescued by the next
    sweep's migration.

    Only a genuinely NEW node. An overwritten, adopted or unchanged one already exists and may
    already be anchored — quite possibly to a feature branch, and adding a default-branch anchor to
    that would publish it to everyone. Anything pre-existing and unanchored is the migration's job.

    The fallback is the old behaviour and stays the fallback for a reason: a
    bundle that says nothing about branches — every bundle written before format
    1.1 — still has to land somewhere, and the project's defaults are what "this
    describes what is merged" means. What changed is that a bundle which DOES say
    where the entry lived is no longer ignored, which used to flatten every
    branch of a project onto the target's mainline.

    ``same_project`` is decided from the SOURCE fqn, which still carries the
    source project's id at this point: a restore into the same project may keep a
    task stand's id, a copy into another project must not.
    """
    if not _landed_new(result):
        return
    entry_fqn = str(result["final_fqn"])
    incoming = [b for b in (branches or []) if b.name]
    if incoming and await _restored_from_bundle(repo, project_id, entry_fqn, source_fqn, incoming):
        return
    # Either the bundle named no branch, or none of the branches it named exists
    # here unambiguously. Falling back keeps the entry visible instead of leaving
    # it anchored nowhere.
    await _anchor_new_entry(repo, project_id, entry_fqn, None)


async def _restored_from_bundle(
    repo: Neo4jRepository,
    project_id: str,
    entry_fqn: str,
    source_fqn: str,
    incoming: list[IncomingAnchor],
) -> bool:
    """Anchor the entry where the bundle says it lived; whether any anchor was written."""
    try:
        outcome = await restore_anchors(
            repo,
            project_id=project_id,
            entry_fqn=entry_fqn,
            incoming=incoming,
            same_project=source_fqn.split("::", 1)[0] == project_id,
        )
    except Exception:
        logger.exception("could not restore branch anchors for imported entry %s", entry_fqn)
        return False
    return bool(outcome.written)
