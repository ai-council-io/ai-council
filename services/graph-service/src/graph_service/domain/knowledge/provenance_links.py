"""Where a knowledge entry came from: its provenance and the files the work behind it touched.

`record_knowledge_provenance` sets a text's provenance once, outside the content update, because
provenance does not count toward the entry's identity (ADR-053). `link_touched_files` writes the
entry's ``TOUCHED`` edges to the files `file_scope` resolves for the cited paths. Both reach
provisional and archived entries alike: neither carries content to a reader. Writing the entry
itself lives in `graph_service.domain.knowledge.entries`.

A citation belongs to the text it cites (ADR-233 BR-D4, BR-4.3c-2b-3): the entry's head, or a revision of a line
(``<entry>@<n>``) — the address an edit from another line answered with, which the writer's hook names. Its
properties are kept on that text. The links stay the entry's (BR-D4): one ``TOUCHED`` edge per file, whose
``texts`` names every text citing the file — an edge without it, written before the marks, is the head's — so a
text's citation replaced takes away only that text's marks.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from graph_service.domain.anchors import text_by_fqn
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.provenance import (
    PROVENANCE_BASIS,
    PROVENANCE_FILES,
    PROVENANCE_SOURCE,
    Citation,
    provenance_props,
    read_provenance,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


#: Reads just enough to decide whether provenance is already recorded, then sets it. Deliberately
#: NOT a content update: provenance is excluded from `knowledge_content_hash` (ADR-053), so it
#: must never travel the path that can change identity.
#: Neither of these is a DELIVERY path — they carry no content to an agent — and both are
#: deliberately exempt from the archive filter, which is why they are named in
#: `test_knowledge_archive._NOT_A_DELIVERY_PATH`.
#:
#: They must also reach PROVISIONAL entries, and that is the load-bearing reason. AM-10.1 was
#: sequenced before AM-11.1 precisely so drafts are born with provenance — for some of them the
#: source data is gone by the time anyone could backfill it. A cypher that filtered
#: `archived_at` would be classified as delivery by the provisional gate and forced to exclude
#: drafts, which would quietly undo that ordering.
#:
#: Both find the text by its address — an entry's or a revision's, each label by its own ``fqn`` index — and take
#: only a live one: a deleted head, and a tombstone, which has no text to rest on files.
_THE_LIVE_TEXT = (
    f"{text_by_fqn('$fqn', '', alias='t')}"
    "WITH t WHERE t.project_id = $pid AND t.deleted_at IS NULL AND coalesce(t.tombstone, 'false') <> 'true' "
)

READ_PROVENANCE_FILES_CYPHER = (
    f"{_THE_LIVE_TEXT}"
    "OPTIONAL MATCH (t)-[:REVISION_OF]->(head:KnowledgeEntry) "
    "RETURN t.fqn AS fqn, coalesce(head.fqn, t.fqn) AS entry_fqn, t.provenance_files AS provenance_files"
)

SET_PROVENANCE_CYPHER = (
    f"{_THE_LIVE_TEXT}"
    # A revision has no `updated_at` of its own: it is written once, and its citation is no edit of it.
    "SET t += $props, t.updated_at = CASE WHEN t:KnowledgeEntry THEN datetime() ELSE t.updated_at END "
    "RETURN t.fqn AS fqn"
)


#: The citation's write, handed the files `file_scope` already found — by fqn, through the index
#: on ``File(fqn)``, so its cost is one seek per cited file whatever the installation holds.
#:
#: It used to find the files itself with ``n.path = p OR n.path ENDS WITH ('/' + p) OR p ENDS WITH
#: ('/' + n.path)``. The last arm cannot use an index, so the whole statement planned as a
#: ``NodeByLabelScan`` over every ``:File`` of every project, once per cited path: measured on the
#: stand 2026-10-21, 125 448 files scanned for a project holding 4 884, and 27 of the 33.5 s one
#: interactive ``store_knowledge`` took. A path is now found by the one resolver every path road
#: uses (ADR-186), which also reads an absolute path and a repository-relative one the same way.
LINK_TOUCHED_CYPHER = (
    # The citing text by its address, and the entry whose links they are: the entry itself, or the entry a
    # revision is OF.
    f"{text_by_fqn('$fqn', '', alias='t')}"
    "WITH t WHERE t.project_id = $pid "
    "OPTIONAL MATCH (t)-[:REVISION_OF]->(head:KnowledgeEntry) "
    "WITH t.fqn AS text, coalesce(head, t) AS k "
    # The citation's previous marks go INSIDE the statement that writes the new ones (ADR-193):
    # a reader of the file sees the old citation or the new one, never neither. Only the citing
    # text's marks go; an edge no text names any more goes with them.
    "CALL (k, text) { "
    "  MATCH (k)-[old:TOUCHED]->() "
    "  WITH old, coalesce(old.texts, [k.fqn]) AS had "
    "  WITH old, had, [x IN had WHERE x <> text] AS kept WHERE size(kept) < size(had) "
    "  SET old.texts = kept "
    "  WITH old, kept WHERE kept = [] DELETE old "
    "} "
    # Archived means "stops reaching agents", so an archived entry must not gain delivery
    # edges either — the gate that scans every cypher caught this one while it was new.
    "WITH k, text WHERE k.deleted_at IS NULL AND k.archived_at IS NULL "
    "UNWIND $files AS file_fqn "
    "MATCH (f:File) USING INDEX f:File(fqn) WHERE f.fqn = file_fqn AND f.project_id = $pid "
    "MERGE (k)-[r:TOUCHED]->(f) "
    "ON CREATE SET r.texts = [] "
    "SET r.source = $source, r.recorded_at = datetime(), "
    "    r.texts = [x IN coalesce(r.texts, [k.fqn]) WHERE x <> text] + text "
    "RETURN count(r) AS linked"
)


async def link_touched_files(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    citation: Citation,
    *,
    source: str = "session",
) -> int:
    """Turn a citation of one of an entry's texts into edges the delivery path can already read.

    ``fqn`` is the address of the text that cites: the entry, or a revision of a line (``<entry>@<n>``), whose links
    are its entry's. That text's marks are what the call replaces; another text's marks on the same files stay.

    What it does not do: link a path the graph cannot name as ONE file. A file not analysed yet
    links to nothing, and a path two repositories both hold (``src/index.ts``) links to neither —
    `file_scope` answers such a path with nothing, and an edge to the wrong file is worse than
    none, because nothing downstream can tell it from an earned one. Ties are logged with the
    files they could mean. How a path is read against the repository roots: `Citation`.

    `provenance_files` records WHICH files the work rested on, and until now nothing read it back
    — there is no reverse index, so "what was done in this file" had no answer. Delivery travels
    on `:DOCUMENTS`, built from `affected_patterns`, which the author writes by hand.

    So the two ends never met: what was captured automatically led nowhere, and what led somewhere
    was recalled. These edges join them — the entry reaches whoever opens a file the work actually
    touched, rather than one the author guessed a pattern for.

    **Deliberately NOT `:DOCUMENTS`.** "The author says this entry is about X" and "the work
    touched X" are different claims, and a reader has to be able to tell them apart. Collapsing
    them would also make a re-analysis unable to say which edges it may sever.

    The text's old marks are replaced, in the statement that writes the new ones: a citation is a
    statement about the body it cites, so a rewrite that cites fewer files must not leave the extra
    ones standing — and a reader must never find the entry citing nothing in between.
    """
    # `file_scope` reads `TEXT_INDEX_HINT` from this module, so it is imported where it is used.
    from graph_service.domain.file_scope import (  # noqa: PLC0415 — avoid cycle at module load
        anchors_for_paths,
        reader_anchor,
    )

    usable = citation.usable()
    if not usable:
        return 0
    fqn = qualify_fqn(project_id, fqn)
    ties: dict[str, list[str]] = {}
    found = await anchors_for_paths(repo, usable, [project_id], citation.repo_roots, ties)
    files = list(dict.fromkeys(
        reader_anchor(found[path], project_id).file_fqn for path in usable if found.get(path)
    ))
    if ties:
        logger.info("Citation of %s left unlinked, each path names several files: %s", fqn, ties)
    rows = await repo.query(
        LINK_TOUCHED_CYPHER, fqn=fqn, pid=project_id, files=files, source=source or "session",
    )
    return int(rows[0].get("linked") or 0) if rows else 0


async def record_knowledge_provenance(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    citation: Citation,
    source: str = "session",
    only_if_absent: bool = False,
) -> dict[str, Any]:
    """Record which files a text of an existing entry rests on, without touching what it says (AM-10.1).

    ``fqn`` names the text: the entry's head, or a revision of a line (``<entry>@<n>``, BR-4.3c-2b-3). The answer
    names the entry as ``fqn`` and a revision as ``revision``.

    ``citation.basis`` says how the files were obtained (`provenance.PROVENANCE_BASIS`): the hook's
    session window is recorded as such, so it reaches `:TOUCHED` without being read as what the
    entry is about.

    The writer of an entry does not always know its FQN when it knows the files: the
    `knowledge-provenance` hook learns the files from session activity and the FQN from the
    tool response, so provenance lands a moment after the entry. Hence a dedicated write.

    ``only_if_absent`` protects a deliberate citation from an automatic one. An agent that
    passed `cited_files` explicitly knew something the session log cannot — it may be writing
    about a subsystem it never opened — and the backfill arriving afterwards must lose that
    race, not win it. A stored ``"[]"`` counts as absent: that is what a write with no citations
    leaves behind, so treating it as a considered "cites nothing" would make the backfill a
    no-op everywhere.

    A citation naming no file writes NOTHING and reports ``recorded: False``. Recording an empty
    list is the positive claim "this entry rests on no files", which would stop the backfill
    from ever filling it; "nobody has said yet" has to stay a separate state.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    usable = citation.usable()
    if not usable:
        return {"recorded": False, "fqn": fqn, "reason": "no usable cited files given"}

    rows = await repo.query(READ_PROVENANCE_FILES_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        # Never conjure a node: the hook fires on a tool response, and a renamed or
        # already-deleted entry would otherwise reappear as an empty husk.
        return {"error": "Knowledge entry not found, or it is deleted", "fqn": fqn, "not_found": True}
    named = _named(str(rows[0]["entry_fqn"]), fqn)

    if only_if_absent:
        existing = read_provenance(rows[0]).get("cited_files") or []
        if existing:
            return {"recorded": False, **named, "cited_files": list(existing),
                    "reason": "the entry already names its cited files"}

    props = provenance_props(source or "session", usable, basis=citation.basis)
    written = await repo.query(
        SET_PROVENANCE_CYPHER, fqn=fqn, pid=project_id, props=props,
    )
    if not written:
        return {
            "error": "The entry was deleted while its provenance was being written — read it again",
            "fqn": fqn, "race": True,
        }
    # The citation is only worth capturing if something can read it back. This is the choke
    # point every automatic write passes through — the `knowledge-provenance` hook lands here —
    # so the edges are built here rather than at each caller.
    touched = await link_touched_files(repo, project_id, fqn, citation, source=source or "session")
    return {
        "recorded": True,
        **named,
        "cited_files": json.loads(props[PROVENANCE_FILES]),
        "source": props[PROVENANCE_SOURCE], "basis": props.get(PROVENANCE_BASIS, ""),
        "touched_entities": touched,
    }


def _named(entry: str, text: str) -> dict[str, str]:
    """How an answer names what was cited: the entry, and the revision when the text is one."""
    return {"fqn": entry} if entry == text else {"fqn": entry, "revision": text}
