"""What a person reads about knowledge review's effect (ADR-195 §6, KC-2.7, KR-32, R-KR-27, R-KR-44).

## What it does not do

- It writes nothing: applying and undoing are `claim_application`'s.
- It does not page by time. A page is an offset into the journal as it stands when read, so a row
  written between two pages shifts the second by one; ``total`` and ``has_more`` say how much there
  is, never less than there is.
- It offers nothing to confirm (KR-32). A held verdict is a row of the journal, not a queue: no road
  applies it, and the screen has no Apply.
- It lists no catalogue of positions: what a reader on a line is told is delivery's to answer
  (`claims.claims_for_reader`, `claim_delivery`), not a screen's. The Marks tab that listed every
  position of a line was removed with KR-32 — the journal says what changed, the Knowledge page
  filters entries by their state.

## What it does

- **The journal** (`list_claim_deltas`): every operation on a position and every undo, and every
  verdict held because the project's second opinion did not confirm it (`JOURNAL_OP_HELD`, a row
  with no delta, standing where its verdict was answered), newest first, for a project, one line (a
  branch's own, beside its diff in review, R-KR-44) or one entry (a position's history).
- **Not applied on a line** (`list_proposals`): answered verdicts not applied — not judged yet,
  held, or undone — with what holds each. Its reader is the branch panel beside a code review
  (R-KR-44, `BranchKnowledgeDeltas`); the screen's Proposals tab, which let a person apply them, is
  gone (KR-32).

A row names its entry, and a pair's other entry, by the title its LINE reads (ADR-233, BR-4.4d-4): a page is read
by the heads, and an entry with a revision is named again on the row's line (`claim_line_text.names_on_lines`) —
one statement per line on the page, none on a project without revisions. A revision conflict's other side is a TEXT's
address (`claim_revision_conflicts`: ``<entry>@<n>`` or ``<entry>@head``), and it is named by that text's own title —
the text the verdict weighed, not the one a line would choose.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE

from graph_service.domain.claim_application import APPLICATION_UNDONE
from graph_service.domain.claim_line_text import names_on_lines
from graph_service.domain.claim_reviews import HELD_SPELLINGS, REQUEST_ANSWERED
from graph_service.domain.knowledge.revision_select import text_address

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

#: The most rows one page carries.
PAGE_LIMIT = 200


@dataclass
class Page:
    rows: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0

    def has_more(self, offset: int) -> bool:
        return offset + len(self.rows) < self.total


def _bounded(limit: int) -> int:
    return max(1, min(limit or 50, PAGE_LIMIT))


async def _named_on_their_lines(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]], titles: Mapping[str, tuple[str, str]],
) -> list[dict[str, Any]]:
    """A page's ``rows`` with each title column of ``titles`` — by column, the column naming its entry and the flag
    saying the entry has a revision — as the row's line reads that entry; the flags are the read's own and leave."""
    asked = {
        (str(row["line_fqn"]), str(row[entry]))
        for row in rows for entry, revised in titles.values() if row.get(revised) is True
    }
    names = await names_on_lines(repo, project_id, asked)
    flags = {revised for _entry, revised in titles.values()}
    named: list[dict[str, Any]] = []
    for row in rows:
        out = {key: value for key, value in row.items() if key not in flags}
        for title, (entry, revised) in titles.items():
            if row.get(revised) is True and (name := names.get((str(row["line_fqn"]), str(row[entry])))) is not None:
                out[title] = name["title"]
        named.append(out)
    return named


# ---------------------------------------------------------------------------
# The journal
# ---------------------------------------------------------------------------

#: The journal row of a verdict nothing applied — held because its second opinion did not confirm it
#: (KR-32). No position changed, so it has no before, no after and nothing to undo.
JOURNAL_OP_HELD = "held"

#: The deltas of the project — read through the project's delta index whatever the statistics say
#: (KR-22): unpinned, the stand planned a scan of every project's deltas (2026-11-06). Every writer
#: stamps `applied_at` (the applier and the undo), so asking for it drops no delta; the composite
#: index is sought only with a predicate on both of its properties.
_DELTA_FILTER = """
MATCH (d:ClaimDelta)
USING INDEX SEEK d:ClaimDelta(project_id, applied_at)
WHERE d.project_id = $pid AND d.applied_at IS NOT NULL
  AND ($line = '' OR d.line_fqn = $line) AND ($entry = '' OR d.entry_fqn = $entry)
"""

#: The held verdicts of the project — read through the request index of their own shape, whatever the
#: statistics say (KR-22): a project holds far more answered requests than held ones.
_HELD_FILTER = """
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, status)
WHERE r.project_id = $pid AND r.status = $answered AND r.application IN $held
  AND ($line = '' OR r.line_fqn = $line) AND ($entry = '' OR r.entry_fqn = $entry)
"""

JOURNAL_COUNT_CYPHER = (
    "// claim-journal:journal-count\nCALL () {" + _DELTA_FILTER + "RETURN count(d) AS n\nUNION ALL"
    + _HELD_FILTER + "RETURN count(r) AS n\n}\nRETURN sum(n) AS n"
)

#: One page of the journal: deltas and held verdicts in one order — the moment a delta was applied,
#: the moment a held verdict was answered. Not the moment the applier last judged it held: it judges a
#: held verdict again on every pass (so a newer one can supersede it), and a row standing there would
#: climb to the top of the journal every hour. The nodes travel through the order and only the page's
#: are read out — a projection before the cut would be built for every row of the project.
JOURNAL_PAGE_CYPHER = "// claim-journal:journal-page\nCALL () {" + _DELTA_FILTER + """
RETURN d.applied_at AS at, d.fqn AS key, d AS delta, null AS held
UNION ALL""" + _HELD_FILTER + """
RETURN toString(r.answered_at) AS at, r.fqn AS key, null AS delta, r AS held
}
WITH at, key, delta, held ORDER BY at DESC, key SKIP $offset LIMIT $limit
WITH at, key, delta, held, coalesce(delta.entry_fqn, held.entry_fqn) AS entry_fqn,
     coalesce(delta.line_fqn, held.line_fqn) AS line_fqn
OPTIONAL MATCH (k:KnowledgeEntry {fqn: entry_fqn})
OPTIONAL MATCH (b:Branch {fqn: line_fqn})
RETURN at, key, properties(delta) AS delta,
       held {.fqn, .entry_fqn, .line_fqn, answer: coalesce(held.answer, '{}'),
             held_because: coalesce(held.held_because, []), tier: coalesce(held.tier, '')} AS held,
       coalesce(k.title, '') AS entry_title, coalesce(b.repo_id, '') AS repo_id, coalesce(b.name, '') AS branch,
       entry_fqn, line_fqn, k.revision_seq IS NOT NULL AS entry_revised
"""

#: The title a journal row shows, by the column naming its entry and the flag of its revision (`_named_on_their_lines`).
_JOURNAL_TITLES = {"entry_title": ("entry_fqn", "entry_revised")}


def claim_state(raw: str) -> dict[str, str] | None:
    """A journal row's ``before`` / ``after`` — None when there was no position."""
    try:
        state = json.loads(raw) if raw else None
    except ValueError:
        return None
    return {str(k): str(v or "") for k, v in state.items()} if isinstance(state, dict) and state else None


def _held_row(held: Mapping[str, Any], at: str) -> dict[str, Any]:
    """A held verdict as a journal row: the verdict and what holds it, and no position."""
    return {
        "fqn": str(held["fqn"]), "op": JOURNAL_OP_HELD, "entry_fqn": str(held["entry_fqn"] or ""),
        "line_fqn": str(held["line_fqn"] or ""), "claim_fqn": "", "before": "", "after": "",
        "verdict": str(held["answer"] or "{}"), "request_fqn": str(held["fqn"]), "applied_at": at,
        "applied_by": "", "undoes": "", "undone_at": "", "undone_by": "", "tier": str(held["tier"] or ""),
        "held_because": [str(reason) for reason in held["held_because"] or []],
    }


def _journal_row(row: Mapping[str, Any]) -> dict[str, Any]:
    at = str(row["at"] or "")
    shown = (
        {k: str(v or "") for k, v in dict(row["delta"]).items()}
        if row["delta"] is not None else _held_row(row["held"], at)
    )
    return {
        **shown, "entry_title": str(row["entry_title"]), "repo_id": str(row["repo_id"]),
        "branch": str(row["branch"]),
    }


async def list_claim_deltas(
    repo: Neo4jRepository, *, project_id: str, line_fqn: str = "", entry_fqn: str = "",
    offset: int = 0, limit: int = 50,
) -> Page:
    """The journal a page at a time: every delta and every held verdict, newest first."""
    params = {
        "pid": project_id, "line": line_fqn, "entry": entry_fqn, "answered": REQUEST_ANSWERED,
        "held": list(HELD_SPELLINGS),
    }
    total = int((await repo.query(JOURNAL_COUNT_CYPHER, **params))[0]["n"])
    rows = await _named_on_their_lines(repo, project_id, await repo.query(
        JOURNAL_PAGE_CYPHER, **params, offset=max(0, offset), limit=_bounded(limit)), _JOURNAL_TITLES)
    # The order the page was cut in — newest first, then by key ascending — kept: rows read after the
    # cut carry no promise of it. Two stable sorts, because one sort reversed would reverse the keys.
    ordered = sorted(rows, key=lambda r: str(r["key"]))
    ordered.sort(key=lambda r: str(r["at"] or ""), reverse=True)
    return Page(total=total, rows=[_journal_row(row) for row in ordered])


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------

_PROPOSAL_FILTER = """
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $answered AND coalesce(r.application, '') IN $states
  AND ($line = '' OR r.line_fqn = $line)
"""

PROPOSAL_COUNT_CYPHER = "// claim-journal:proposal-count" + _PROPOSAL_FILTER + "RETURN count(r) AS n"

PROPOSAL_PAGE_CYPHER = "// claim-journal:proposal-page" + _PROPOSAL_FILTER + """
WITH r ORDER BY r.answered_at DESC, r.fqn SKIP $offset LIMIT $limit
OPTIONAL MATCH (k:KnowledgeEntry {fqn: r.entry_fqn})
OPTIONAL MATCH (b:Branch {fqn: r.line_fqn})
OPTIONAL MATCH (o:KnowledgeEntry {fqn: r.other_entry_fqn})
OPTIONAL MATCH (rival:KnowledgeRevision {fqn: r.other_entry_fqn})
RETURN r.fqn AS request_fqn, r.entry_fqn AS entry_fqn, coalesce(k.title, '') AS entry_title,
       coalesce(r.task, $code) AS task, coalesce(r.other_entry_fqn, '') AS other_entry_fqn,
       coalesce(o.title, rival.title, CASE WHEN r.other_entry_fqn = """ + text_address("k") + """ THEN k.title END, '')
         AS other_entry_title,
       r.line_fqn AS line_fqn, coalesce(b.repo_id, '') AS repo_id, coalesce(b.name, '') AS branch,
       coalesce(r.answer, '{}') AS verdict_json, coalesce(toString(r.answered_at), '') AS answered_at,
       coalesce(r.first_answered_by, r.answered_by, []) AS answered_by,
       coalesce(r.confirmed_by, []) AS confirmed_by, coalesce(r.checked_sha, '') AS checked_sha,
       coalesce(r.application, '') AS application, coalesce(r.held_because, []) AS held_because,
       coalesce(r.tier, '') AS tier,
       k.revision_seq IS NOT NULL AS entry_revised, o.revision_seq IS NOT NULL AS other_revised
"""

#: The titles a proposal row shows, by the columns naming their entries and the flags of their revisions.
_PROPOSAL_TITLES = {
    "entry_title": ("entry_fqn", "entry_revised"), "other_entry_title": ("other_entry_fqn", "other_revised"),
}

#: Not applied: not judged yet, held (either spelling), or undone by a person.
PROPOSAL_STATES = ("", *HELD_SPELLINGS, APPLICATION_UNDONE)


async def list_proposals(
    repo: Neo4jRepository, *, project_id: str, line_fqn: str = "", offset: int = 0, limit: int = 50,
) -> Page:
    params = {"pid": project_id, "answered": REQUEST_ANSWERED, "states": list(PROPOSAL_STATES), "line": line_fqn}
    total = int((await repo.query(PROPOSAL_COUNT_CYPHER, **params))[0]["n"])
    rows = await repo.query(
        PROPOSAL_PAGE_CYPHER, **params, code=KNOWLEDGE_REVIEW_TASK_CODE, offset=max(0, offset),
        limit=_bounded(limit),
    )
    return Page(total=total, rows=await _named_on_their_lines(repo, project_id, rows, _PROPOSAL_TITLES))


def state_fields(props: Mapping[str, Any]) -> dict[str, str]:
    """A position's fields as the journal and the screen show them — what review FOUND. The code it
    was measured on (``verified_fingerprints``) and what its verdict read (``checked_symbols``,
    ``grounds_json``, KR-10) stay off the wire by decision: the row's ``verdict`` already carries the
    reviewer's names and grounds as given, and nothing on the screen acts on the stored form."""
    keys = (
        "kind", "verified_commit", "diverges_since", "divergence", "measured_at",
        "code_committed_at", "written_at", "archived_at", "archive_reason", "model", "review_run",
    )
    return {k: str(props.get(k) or "") for k in keys}
