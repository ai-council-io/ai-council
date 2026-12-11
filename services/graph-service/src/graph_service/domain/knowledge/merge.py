"""Merging knowledge entries: several sources folded into one target, the sources then soft-deleted.

`merge_knowledge` checks every entry is live (`_verify_active_entry`), gathers the sources' tags,
patterns and provenance (`_collect_source_metadata`), writes them onto the target in one update
(`_update_merge_target`, through the same body write `entries` uses) and soft-deletes the sources
(`_soft_delete_sources`). Entries anchored on different branches are refused before anything is
written (`branch_placement_conflict`). Writing a single entry lives in
`graph_service.domain.knowledge.entries`, which imports nothing from here.

Made from a line the entries are not on, while edits are revisions (ADR-233 BR-D3, BR-D4), a merge stays on that
line (`line_edits`): the target's merged text is a revision of the writer's line, compared with and composed onto
the text that line sees, and each source is retired there by a tombstone naming the target. The heads and every
other line keep their text. On the entries' own line the head takes the merge and its text before is kept as a
revision; a source standing there is retired for every line, as before revisions.

What a merge recorded as a revision does NOT carry: the assembly stamp (`assembled_at`, `assembled_from_count`),
the authors and the validation state stay the head's — a revision holds a text, its tags and its hash (BR-D4).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graph_service.diagram_validation import DiagramValidator, NullDiagramValidator
from graph_service.domain import visibility
from graph_service.domain.anchor_whereabouts import with_whereabouts
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.hash_guard import content_hash_guard
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.defect_tags import StoredEntry, defect_tags_refusal
from graph_service.domain.knowledge.linking import _link_and_record
from graph_service.domain.knowledge.node_props import BODY_SET, body_params
from graph_service.domain.knowledge.queries import (
    ENTRY_HEAD_CYPHER,
    ENTRY_HEAD_PARAMS,
    SOFT_DELETE_KNOWLEDGE_CYPHER,
)
from graph_service.domain.knowledge.rows import _knowledge_hash_from_row, _parse_tags, tags_json
from graph_service.domain.pattern_bindings import PATTERN_BINDINGS, LinkOutcome
from graph_service.extension import build_tags_refusal
from graph_service.rows import integer, text

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


# `HashGuard` / `content_hash_guard` live in `domain/hash_guard.py` since conventions gained the
# same compare-and-set (ADR-148); imported at the top of this module.


async def _verify_active_entry(
    repo: Neo4jRepository, project_id: str, fqn: str,
    caller_user_id: str = "",
) -> dict[str, Any] | None:
    """Return entry row if it exists and is not deleted, else None."""
    fqn = qualify_fqn(project_id, fqn)
    rows = await repo.query(ENTRY_HEAD_CYPHER, fqn=fqn, pid=project_id, uid=caller_user_id, **ENTRY_HEAD_PARAMS)
    if not rows:
        return None
    if rows[0].get("deleted_at"):
        return None
    return rows[0]


@dataclass(frozen=True)
class _Union:
    """What a merge unions from its target and sources: patterns, tags and authors."""

    patterns: set[str]
    tags: set[str]
    author_ids: set[str]

    @classmethod
    def of(cls, entry: Mapping[str, Any]) -> _Union:
        return cls(
            set(_parse_tags(entry.get("affected_patterns"))), set(_parse_tags(entry.get("tags"))),
            set(_parse_tags(entry.get("author_ids"))),
        )

    def add(self, entry: Mapping[str, Any]) -> None:
        self.patterns.update(_parse_tags(entry.get("affected_patterns")))
        self.tags.update(_parse_tags(entry.get("tags")))
        self.author_ids.update(_parse_tags(entry.get("author_ids")))


async def _collect_source_metadata(
    repo: Neo4jRepository,
    project_id: str,
    source_fqns: list[str],
    union: _Union,
    caller_user_id: str = "",
    writer: visibility.WriterLine | None = None,
) -> tuple[list[str], dict[str, Any] | None]:
    """Verify sources exist and add their patterns/tags/author_ids to ``union`` — the tags of the text ``writer``'s
    line sees (``line_edits.edit_basis``), which refuses a source that line has deleted, or a draft of another line.

    Returns (verified_fqns, error_dict_or_none).
    """
    verified: list[str] = []
    for src_fqn in source_fqns:
        src_rows = await repo.query(
            ENTRY_HEAD_CYPHER, fqn=src_fqn, pid=project_id, uid=caller_user_id, **ENTRY_HEAD_PARAMS,
        )
        if not src_rows:
            return [], {"error": f"Source entry not found: {src_fqn}", "fqn": src_fqn, "not_found": True}
        basis = await line_edits.edit_basis(repo, project_id, src_fqn, src_rows[0], writer)
        if basis.refusal is not None:
            return [], {
                "error": f"Source entry {src_fqn}: {basis.refusal['error']}", "fqn": src_fqn,
                "precondition": basis.refusal["precondition"],
            }
        union.add(basis.stored)
        verified.append(src_fqn)
    return verified, None


@dataclass(frozen=True)
class _Merged:
    """What a merge writes on its target."""

    content: str
    title: str | None
    tags: list[str]
    patterns: list[str]
    content_hash: str
    assembled_from: int
    author_ids: list[str] | None = None
    fmt: str | None = None
    validation_state: str | None = None


async def _update_merge_target(
    repo: Neo4jRepository,
    project_id: str,
    target_fqn: str,
    merged: _Merged,
    *,
    basis: line_edits.EditBasis,
    now: str,
) -> dict[str, Any] | None:
    """Write the merged text where ``basis`` records it: the head, or the writer's line (``line_edits.write_edit``).
    The row the write left, or ``None`` when the target moved or went meanwhile and nothing was written."""
    set_parts = [
        BODY_SET,
        "k.updated_at = datetime()",
        "k.tags = $tags",
        "k.affected_patterns = $patterns",
        "k.content_hash = $content_hash",
    ]
    params: dict[str, Any] = {
        "fqn": target_fqn,
        "pid": project_id,
        **body_params(merged.content),
        "now": now,
        "tags": tags_json(merged.tags),
        "patterns": json.dumps(merged.patterns),
        "content_hash": merged.content_hash,
    }
    if merged.assembled_from > 0:
        # AF-232. An entry composed out of several entries is not the same kind of thing
        # as one somebody wrote, and until this stamp existed a reader could not tell:
        # the survivor keeps its own title and gains chapters under `*Merged from …*`,
        # which 37 of 44 applied merges made indistinguishable from prose. Stamped HERE,
        # in the domain, so every caller of a merge is marked. A stamp each caller had to
        # remember is a stamp one of them forgets.
        set_parts.append("k.assembled_at = $now")
        # Cumulative: an entry merged twice absorbed both times — counted onto the count the head was read with.
        # Stored as a string like every other count on knowledge nodes.
        set_parts.append("k.assembled_from_count = $assembled_from_count")
        params["assembled_from_count"] = str(
            integer(dict(basis.head), "assembled_from_count") + merged.assembled_from,
        )
    # Merging bodies can legitimately change the format — a diagram that absorbs a
    # sibling becomes markdown carrying fenced diagrams. Without this the node
    # would keep a format its body no longer has, and ``content_hash`` (which is
    # computed over the format too) would go stale.
    optional = {
        "format = $fmt": ("fmt", merged.fmt),
        "validation_state = $validation_state": ("validation_state", merged.validation_state),
        "author_ids = $author_ids": (
            "author_ids", json.dumps(merged.author_ids) if merged.author_ids is not None else None,
        ),
        "title = $title": ("title", merged.title or None),
    }
    for piece, (name, value) in optional.items():
        if value is not None:
            set_parts.append(f"k.{piece}")
            params[name] = value
    if basis.view is not None:
        return await line_edits.write_edit(
            repo, basis, assignments=(set_parts, params), author_ids=merged.author_ids,
        )
    cypher = (
        f"MATCH (k:KnowledgeEntry {{fqn: $fqn, project_id: $pid}}) "
        f"SET {', '.join(set_parts)} "
        # Projected in the SAME statement as the stamp above, so the count returned is
        # the cumulative one this merge just produced — not the value before it: the row every
        # edit of the head reads back, `KNOWLEDGE_ASSEMBLY_PROJECTION` within.
        f"RETURN {line_edits.EDITED_HEAD_ROW}"
    )
    rows = await repo.query(cypher, **params)
    return rows[0] if rows else None


async def _soft_delete_sources(
    repo: Neo4jRepository,
    project_id: str,
    source_fqns: list[str],
    now: str,
    merged_into: str = "",
) -> int:
    """Retire the absorbed entries, each carrying a pointer to what absorbed it.

    A soft-deleted entry used to leave no trail of any kind. Measured 2026-08-22 on this
    base: of 467 entries an agent had ever opened, **95 (20 %) are deleted today**, and of
    318 reads of now-deleted entries **305 happened BEFORE the deletion** — the removed set
    is not what agents stumble onto, it is what they were using. Not one of the 568 deleted
    entries carried `merged_into`, `superseded_by` or `assembled_at`; deleted nodes hold
    only `DOCUMENTS`, `ANCHORED_IN` and `APPLIES_TO` edges, and 339 hold none.

    So a reader arriving on an old fqn — from an omission line, from a session's own notes,
    from another entry's body — got "not found" and could not be redirected.

    The information was never missing, only unreachable: `merged_into_fqn` was recorded on the
    curator's journal row (ADR-082), and a reader holding the fqn cannot query a journal they do
    not know exists — the journal itself went with the curator (KC-2.21). It is stamped HERE.

    New merges only: the 568 already-deleted entries recorded no
    target and cannot be given one retroactively without inventing it.
    """
    for src_fqn in source_fqns:
        await repo.query(
            SOFT_DELETE_KNOWLEDGE_CYPHER, fqn=src_fqn, pid=project_id, now=now,
        )
        if merged_into:
            await repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
                "SET k.merged_into = $target",
                fqn=src_fqn, pid=project_id, target=merged_into,
            )
    return len(source_fqns)


@dataclass(frozen=True)
class _Retiring:
    """Into what a merge retires its sources, from which line, by whom and when."""

    merged_into: str
    writer: visibility.WriterLine | None
    author_ids: list[str]
    now: str


@dataclass(frozen=True)
class _Retired:
    """The sources a merge retired: for every line (their heads) and on the writer's line only (tombstones)."""

    count: int
    #: The sources whose heads were retired, as the caller named them — every reader lost them.
    for_everyone: list[str]
    #: The tombstones written on the writer's line, by address (``<entry>@<n>``).
    on_your_branch: list[str]


async def _retire_sources(
    repo: Neo4jRepository, project_id: str, sources: dict[str, str], into: _Retiring,
) -> _Retired:
    """Retire ``sources`` (qualified fqn → the fqn as the caller named it) into ``into.merged_into``: a source whose
    head stands on the writer's line, or with no line to record it on, loses its head (``_soft_delete_sources``); any
    other is retired on the writer's line only, by a tombstone naming the target (``line_edits.tombstone``).

    A tombstone that could not be written — a line of the writer's left the graph meanwhile — is logged and not
    counted: the source stays live there.
    """
    on_heads: list[str] = []
    on_line: list[str] = []
    for fqn in sources:
        view = await line_edits.line_view(repo, project_id, fqn, into.writer)
        if view is None or view.head_on_own_line:
            on_heads.append(fqn)
            continue
        recorded = await line_edits.write_on_writer_line(
            repo, project_id, fqn, line_edits.tombstone(view, into.author_ids, into.merged_into),
        )
        if recorded is None:
            logger.warning("Merge into %s left %s live: a branch of the writer's left the graph", into.merged_into, fqn)
            continue
        on_line.append(recorded.fqn)
    retired = await _soft_delete_sources(repo, project_id, on_heads, into.now, merged_into=into.merged_into)
    return _Retired(retired + len(on_line), [sources[fqn] for fqn in on_heads], on_line)


#: Where each candidate entry lives, as (repository, branch) pairs.
MERGE_CANDIDATE_PLACEMENTS = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:ANCHORED_IN]->(b:Branch) "
    "WHERE k.fqn IN $fqns "
    "RETURN k.fqn AS fqn, b.repo_id AS repo_id, b.name AS branch"
)


def branch_placement_conflict(
    target_fqn: str,
    source_fqns: list[str],
    placements: list[dict[str, Any]],
) -> str:
    """Why these entries may not be merged, or empty if they may.

    Merging rewrites one entry and soft-deletes the others, so it must never
    join entries that different readers can see. The removed curator refused that
    (ADR-061 §10), keyed on (repository, branch) since D19. This path knew nothing about
    branches at all — not one mention — and that cost a live leak (D21, 2026-08-02): an entry
    written on ``feat/rewind`` and visible only there was merged into a ``master``-anchored
    one, publishing its body, marked SECRET, to every reader in the repository, and
    soft-deleting the private original.

    The automated path being stricter than the manual one is backwards. An agent
    merges on judgement, and ``list_knowledge`` does not show which branch an
    entry lives on, so nothing warns it. The rule therefore lives HERE, where
    every caller inherits it — the MCP tool, the UI, the gateway.

    Entries on no branch are comparable
    with each other and with nothing else. "On no branch" is not "on every
    branch".
    """
    by_fqn: dict[str, set[str]] = {}
    for row in placements:
        fqn = str(row.get("fqn") or "")
        repo_id = str(row.get("repo_id") or "")
        branch = str(row.get("branch") or "")
        if fqn and branch:
            by_fqn.setdefault(fqn, set()).add(f"{repo_id}\t{branch}")

    def _shown(fqn: str, *, qualified: bool) -> str:
        placed = by_fqn.get(fqn, set())
        if not placed:
            return "no branch"
        names = (
            (f"{p.split(chr(9))[1]} (repository {p.split(chr(9))[0]})"
             if qualified else p.split("\t")[1])
            for p in placed
        )
        return ", ".join(sorted(names))

    wanted = by_fqn.get(target_fqn, set())
    for source in source_fqns:
        if by_fqn.get(source, set()) != wanted:
            # A branch NAME is not an identity across repositories (ADR-046), so
            # two placements can differ while rendering identically. Unqualified,
            # the refusal read "the target is on hypo/x and … is on hypo/x" — a
            # reader learns nothing from that except that the tool looks broken,
            # which invites the retry the refusal exists to prevent (found
            # end-to-end 2026-08-05). Qualify only when the names collide: the
            # repository id is not pretty, and the ordinary refusal is clearer
            # without it.
            collides = _shown(target_fqn, qualified=False) == _shown(
                source, qualified=False,
            )
            return (
                f"Entries live on different branches and cannot be merged: "
                f"the target is on {_shown(target_fqn, qualified=collides)} and "
                f"{source} is on {_shown(source, qualified=collides)}. Merging "
                f"would move one branch's knowledge to readers of another. "
                f"Write what the other branch needs on that branch instead."
            )
    return ""


def _merge_refusal(
    target_fqn: str, placement_conflict: str, final_tags: list[str], merged_title: str | None,
    target: dict[str, Any],
) -> dict[str, Any] | None:
    """Why the merge is refused before anything is written or retired: entries different readers see, or a
    defect left without one tag of each group — the union of two defects' tags carries two statuses — or with
    a status in its title (ADR-234).
    """
    if placement_conflict:
        return {"error": placement_conflict, "fqn": target_fqn, "precondition": "branch_placement"}
    stored = StoredEntry(text(target, "title"), tuple(_parse_tags(target.get("tags"))))
    title = merged_title or stored.title
    return defect_tags_refusal(final_tags, fqn=target_fqn, title=title, stored=stored) or build_tags_refusal(
        final_tags, fqn=target_fqn, title=title, stored=stored,
    )


async def _target_basis(
    repo: Neo4jRepository, project_id: str, target_fqn: str, uid: str, writer: visibility.WriterLine | None,
) -> line_edits.EditBasis:
    """Where the merge into ``target_fqn`` is written (``line_edits.edit_basis``), or why it may not be: no such
    target, a target deleted — for every line, or on the writer's — or a draft of another line."""
    target = await _verify_active_entry(repo, project_id, target_fqn, caller_user_id=uid)
    if target is None:
        target_rows = await repo.query(ENTRY_HEAD_CYPHER, fqn=target_fqn, pid=project_id, uid=uid, **ENTRY_HEAD_PARAMS)
        if not target_rows:
            return line_edits.EditBasis({}, refusal={
                "error": f"Target entry not found: {target_fqn}", "fqn": target_fqn, "not_found": True,
            })
        return line_edits.EditBasis({}, refusal={
            "error": f"Target entry is deleted — restore it first: {target_fqn}", "fqn": target_fqn,
            "precondition": "deleted",
        })
    return await line_edits.edit_basis(repo, project_id, target_fqn, target, writer)


async def merge_knowledge(  # noqa: PLR0913 — the RPC's fields, and the writer's line
    repo: Neo4jRepository,
    project_id: str,
    target_fqn: str,
    source_fqns: list[str],
    merged_content: str,
    merged_title: str | None = None,
    merged_tags: list[str] | None = None,
    merged_patterns: list[str] | None = None,
    author_ids: list[str] | None = None,
    validator: DiagramValidator | None = None,
    expected_content_hash: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Merge multiple knowledge entries into one; ``writer`` is the line the merge is made from (module docstring).

    Updates target with merged content, computes union of patterns/tags
    from all entries, and soft-deletes source entries.
    Author IDs are unioned from target + all sources + caller.

    The merged body is validated against the target's format: a concatenation of
    two diagrams is not a diagram. Callers are expected to fence the parts, and the
    validator downgrades the format when they do.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    target_fqn = qualify_fqn(project_id, target_fqn)
    asked_names = list(source_fqns)
    source_fqns = [qualify_fqn(project_id, f) for f in source_fqns]
    uid = author_ids[0] if author_ids else ""
    basis = await _target_basis(repo, project_id, target_fqn, uid, writer)
    if basis.refusal is not None:
        return basis.refusal
    # The text the merge is composed onto and its hash compared with: the one the writer's line sees.
    target = basis.stored

    # AF-82. Checked BEFORE anything is written and before the sources are soft-deleted:
    # a refusal that still moved the target, or still retired the sources, would be the
    # same data loss with a better error message.
    guard = content_hash_guard(stored=text(target, "content_hash"), expected=expected_content_hash)
    if guard.conflict is not None:
        return {
            "error": guard.conflict,
            "conflict": "content_hash_mismatch",
            "fqn": target_fqn,
            "current_content_hash": text(target, "content_hash"),
        }

    union = _Union.of(target)
    verified_sources, err = await _collect_source_metadata(
        repo, project_id, source_fqns, union, caller_user_id=uid, writer=writer,
    )
    if err is not None:
        return err

    final_patterns, final_tags = _final_lists(basis, union, merged_patterns, merged_tags)
    conflict = branch_placement_conflict(
        target_fqn,
        verified_sources,
        await repo.query(
            MERGE_CANDIDATE_PLACEMENTS,
            pid=project_id,
            fqns=[target_fqn, *verified_sources],
        ),
    )
    refusal = _merge_refusal(target_fqn, conflict, final_tags, merged_title, target)
    if refusal is not None:
        return refusal

    union.author_ids.update(author_ids or [])
    merged, fixes = await _merged_text(
        validator, target, merged_content, merged_title,
        _Merged("", merged_title, final_tags, final_patterns, "", len(verified_sources), sorted(union.author_ids)),
    )
    now = datetime.now(UTC).isoformat()
    result_row = await _update_merge_target(repo, project_id, target_fqn, merged, basis=basis, now=now)
    if result_row is None:
        # Found by the reads above and gone or moved by the write: a race, not an absence.
        return {
            "error": "The target was deleted or changed while this merge ran — read it again",
            "fqn": target_fqn, "race": True,
        }

    link = LinkOutcome(0)
    if final_patterns:
        link = await _link_and_record(repo, project_id, target_fqn, final_patterns)
    retired = await _retire_sources(
        repo, project_id, dict(zip(source_fqns, asked_names, strict=True)),
        _Retiring(target_fqn, writer, author_ids or [], now),
    )
    logger.info("Merged %d entries into %s (linked=%d)", retired.count, target_fqn, link.linked)
    return {
        # Reported only when an expectation was actually compared — see HashGuard.
        **({"hash_verified": True} if guard.verified else {}),
        **await _merged_answer(repo, project_id, target_fqn, result_row, link),
        "deleted_count": retired.count,
        # Which sources every reader lost, and which only the writer's branch did (ADR-233): the caller drops the
        # search vectors of the first alone — a source retired on a branch is still read elsewhere.
        "retired_for_everyone": retired.for_everyone,
        **({"retired_on_your_branch": retired.on_your_branch} if retired.on_your_branch else {}),
        "merged_tags": final_tags,
        "merged_patterns": final_patterns,
        # Same contract as create/update: the body as STORED, so the caller re-indexes
        # what the graph holds (a merged body can be repaired or format-downgraded on
        # the way in) and the author is told what was changed for them.
        "content": merged.content,
        "format": merged.fmt or target.get("format", "markdown"),
        # AF-231: the identity of the body this merge WROTE. The caller journals it as
        # half of the merge's own inverse — an unmerge that cannot prove the survivor is
        # still the body it produced must refuse rather than overwrite somebody's edit.
        "content_hash": merged.content_hash,
        "validation_state": merged.validation_state,
        "fixes": fixes,
    }


def _final_lists(
    basis: line_edits.EditBasis, union: _Union, merged_patterns: list[str] | None, merged_tags: list[str] | None,
) -> tuple[list[str], list[str]]:
    """The patterns and tags the merged target carries: the caller's, else the union; patterns from another line
    only add to the entry's (``line_edits.kept_patterns``)."""
    patterns = list(merged_patterns) if merged_patterns is not None else sorted(union.patterns)
    tags = list(merged_tags) if merged_tags is not None else sorted(union.tags)
    return line_edits.kept_patterns(basis, patterns) or [], tags


async def _merged_text(
    validator: DiagramValidator | None, target: Mapping[str, Any], content: str, title: str | None, asked: _Merged,
) -> tuple[_Merged, list[Any]]:
    """The merged body as it will be stored, with its hash, format and validation state, and what was repaired.

    The body is validated against the target's format: a concatenation of two diagrams is not a diagram. A merged
    body that carries fences IS markdown — the validator decides that from the body itself (see
    HttpDiagramValidator.validate), so there is one rule and one place that applies it.
    """
    target_fmt = target.get("format", "markdown")
    outcome = await (validator or NullDiagramValidator()).validate(content, target_fmt)
    merged = replace(
        asked, content=outcome.content, title=title,
        content_hash=_knowledge_hash_from_row(
            dict(target), title=title or None, content=outcome.content, fmt=outcome.fmt, tags=asked.tags,
            affected_patterns=asked.patterns,
        ),
        fmt=outcome.fmt if outcome.fmt != target_fmt else None, validation_state=outcome.state,
    )
    return merged, list(outcome.fixes)


async def _merged_answer(
    repo: Neo4jRepository, project_id: str, target_fqn: str, result_row: dict[str, Any], link: LinkOutcome,
) -> dict[str, Any]:
    """What a merge answers of the target it wrote: its identity, its assembly and its links."""
    return {
        "fqn": result_row.get("fqn", target_fqn),
        "type": result_row.get("type", ""),
        "title": result_row.get("title", ""),
        # Where the merge was recorded when it is not the head (ADR-233): the revision of the writer's line.
        **({"revision": text(result_row, "revision")} if result_row.get("revision") else {}),
        "linked_count": link.linked,
        # See `LinkOutcome.error`; empty when the links were written.
        "link_error": link.error,
        # AF-281: the caller just assembled this entry and the echo said nothing about it.
        # The merge is the surface where the omission was loudest — the writer performed
        # the assembly and the reply did not mention it.
        "assembled_at": text(result_row, "assembled_at"),
        "assembled_from_count": integer(result_row, "assembled_from_count"),
        # A merge UNIONS the patterns of every source, so it is the write path most likely
        # to accumulate dead anchors — and the only one that never had an author choosing
        # them. Reported for exactly that reason.
        PATTERN_BINDINGS: await with_whereabouts(repo, project_id, link.bindings),
        # And what each LIVE anchor actually caught — up to three of them, by name.
        # `pattern_bindings` says a pattern bound N entities; it cannot say WHICH, and
        # which is the whole question. Measured on the live graph 2026-09-09: no fan
        # threshold and no directory-spread statistic separates a legitimately wide
        # pattern from an under-specified one (".*compose\\.yml.*" spreads over 17
        # directories and is right; ".*i\\.e.*" caught 40 entities of prose and is
        # garbage). The difference is the author's intent, so the author is shown the
        # entities and nobody else is asked to judge.
        #
        # A LITERAL key, deliberately: the gateway sweep that catches a `response_model`
        # dropping a field reads literal string keys, and `PATTERN_BINDINGS` above is a
        # module constant it cannot see — so that neighbour survives this hop only
        # because no model filters it (`knowledge/note/acde2ebcfedc4baba4b71b4fb14af2d8`).
        # This key does not inherit that blind spot.
        "bound_examples": dict(link.bound_examples),
    }
