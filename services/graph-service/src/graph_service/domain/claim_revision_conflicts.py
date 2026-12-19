"""Two branches' edits of one entry, both read on a line, go to review — by identity, not by resemblance (ADR-233
BR-D5; BR-4.6b-2a).

A line reads an entry whose texts conflict when two texts stand at the same distance and neither was edited from the
other along ``based_on`` (`revision_select._winner_and_conflict`): the reader gets the winner and the rival's address.
Each pass raises one pair task per such (entry, line). No vector index has to name the two: they are one entry, so
every conflict is asked about, not only one whose texts resemble.

The task is a pair task (`KNOWLEDGE_REVIEW_TASK_PAIR`) with the reason :data:`REASON_REVISION_CONFLICT`:
``entry_fqn`` is the entry, ``entry_hash`` the text the line reads (the winner); ``other_entry_fqn`` is the rival
TEXT's address — a revision's ``<entry>@<n>``, or the head's ``<entry>@head`` when the rival is the head
(`revision_select.text_address`: the entry's own address would read the winner) — and ``other_entry_hash`` its hash.
The key holds both texts, so the same conflict is the same request; a new winner on the line raises a new one, which
sets the old one aside (`claim_reviews.RAISE_CYPHER`: the same entry and the same rival address); a conflict the line
no longer reads — an edit based on both texts ended it (BR-D5), or another text took the rival's place — is closed
here with :data:`CAUSE_CONFLICT_ENDED`. The queue stages the rival text by its address (:func:`rival_texts`).

A step of its own after the sweep (`claim_review_rpcs.sweep_claim_reviews`), as the held entry's is
(`claim_author_lines`): on the lines the sweep served, read from the project's review state.

What a verdict on the two texts means (BR-4.6b-2b-2): review rewrites no text (R-KR-48) and the two are no two
positions, so the applier writes nothing between positions and settles the verdict applied with what it found
(:func:`plan_verdict`, from `claim_application._plan`). Its reader is the conflict's: a read of the entry
whose line reads the same two texts — the same text, the same rival address and the rival's same hash, on any line — is
handed the newest applied verdict about them (:func:`conflict_review`, ``revision_conflict_review`` beside
``revision_conflict``) — on every read that hands the entry over: by address, the listing, the hook's delivery and
the brief (:func:`conflict_reviews` through `claim_delivery`, BR-4.6c). The reviewer is told the two are one entry's
(`ai_council_shared.revision_conflict_review`).

WHAT IT DOES NOT DO:
- Resolve a conflict on a verdict: «replaces» does not make the line read the text it names. Only an edit made from
  both ends a conflict (BR-D5), and a person or an agent makes it.
- Show a verdict to a line that reads the two texts the other way round (its winner is the task's rival): the verdict
  is matched as it was asked, the text the line reads first.
- Ask about a deletion: a rival that is a line's deletion, or a line that reads the entry as deleted, raises nothing.
- Turn a task round (`claim_reviews._reoriented_pairs`): that rule asks about the newer of two ENTRIES; here there is
  one. A rival revision is no entry, so the pending pairs it reads never hold it; a head rival is the entry itself,
  whose two times are one and the same, so it is never newer.
- Ask in a project with no revision: no line then reads a conflict.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.knowledge_review import ALONGSIDE, DISPUTES, REPLACED_BY, REPLACES
from ai_council_shared.revision_conflict_review import REASON_REVISION_CONFLICT

from graph_service.domain import claim_line_text
from graph_service.domain.claim_line_text import TEXT_WRITTEN_AT, ReviewLine, line_scope, line_text_scope
from graph_service.domain.claim_plan import CAUSE_NOTHING_TO_MARK, Plan, entry_refusal
from graph_service.domain.claim_reviews import (
    _PAIRED,
    ACTIVE_LINES_CYPHER,
    APPLICATION_APPLIED,
    DEFAULT_QUIET_WINDOW,
    HISTORY_TYPES,
    PAIRS_SINCE_CYPHER,
    REQUEST_LABEL,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    RequestSpec,
    SweepReport,
    _not_before,
    _raise,
    _utc,
    request_fqn,
    review_state_fqn,
)
from graph_service.domain.knowledge.revision_select import REVISED_TEXT, text_address
from graph_service.domain.knowledge.revisions import entry_of_text_address

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.domain.claim_line_text import EntryNow
    from graph_service.repository import Neo4jRepository

__all__ = [
    "CAUSE_CONFLICT_ENDED",
    "CONFLICTS_ON_LINE_CYPHER",
    "CONFLICT_REVIEW",
    "CONFLICT_VERDICT_CYPHER",
    "REASON_REVISION_CONFLICT",
    "conflict_review",
    "conflict_reviews",
    "conflict_verdict_cause",
    "is_conflict_pair",
    "pair_other",
    "plan_verdict",
    "raise_revision_conflicts",
    "rival_texts",
]

#: Why a standing conflict task is closed rather than reviewed — what a person reads on it.
CAUSE_CONFLICT_ENDED = (
    "the line no longer reads these two texts as a conflict — an edit based on both ended it, or another text took "
    "the place of one of them (BR-D5)"
)

#: The entries of one line whose text there conflicts with another line's, as the line's own scope chooses it
#: (`claim_line_text.line_text_scope`'s parameters): the text the line reads, the rival's address and hash, and when
#: the text the line reads was written. Only entries with a revision can conflict; one the review does not take
#: (`claim_reviews._PAIRED`: deleted, a draft, longer than one review reads) or that is history is not asked about.
CONFLICTS_ON_LINE_CYPHER = f"""
// claim-reviews:revision-conflicts
MATCH (b:Branch {{fqn: $line_fqn}})
{line_scope("b", revisions=True)}
WITH b, k WHERE k.revision_seq IS NOT NULL AND NOT coalesce(k.type, '') IN $history AND {_PAIRED}
WITH DISTINCT k
CALL (k) {{ WITH k, {REVISED_TEXT} AS text RETURN text }}
WITH k, text WHERE text IS NOT NULL AND NOT coalesce(text.tombstone, false) AND text.conflict <> ''
OPTIONAL MATCH (rival:KnowledgeRevision {{fqn: text.conflict}})
WITH k, text, rival WHERE rival IS NOT NULL OR text.conflict = {text_address("k")}
WITH k, text, rival WHERE coalesce(rival.tombstone, '') <> 'true'
RETURN k.fqn AS entry_fqn, coalesce(text.content_hash, k.content_hash) AS entry_hash, text.conflict AS rival,
       CASE WHEN rival IS NULL THEN k.content_hash ELSE rival.content_hash END AS rival_hash,
       {TEXT_WRITTEN_AT} AS written_at
ORDER BY entry_fqn
"""

#: The conflict tasks standing on the lines asked that this pass did not find again: closed with their cause. Only
#: pending — a leased task is in a run's hands, and its answer is about texts the run read.
CLOSE_ENDED_CYPHER = """
// claim-reviews:revision-conflicts-ended
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, status)
WHERE r.project_id = $pid AND r.status = $pending AND r.line_fqn IN $lines AND $reason IN coalesce(r.reasons, [])
  AND NOT r.fqn IN $standing
SET r.status = $obsolete, r.waiting_for = null, r.cause = $cause, r.obsoleted_at = $now
RETURN count(r) AS closed
"""

#: The rival text of each conflict task, by its own address: a revision's, or the head's (``<entry>@head``). Keyed by
#: the request.
RIVAL_TEXTS_CYPHER = f"""
// claim-review-queue:rival-texts
UNWIND $rows AS row
MATCH (k:KnowledgeEntry {{fqn: row.entry}})
OPTIONAL MATCH (rival:KnowledgeRevision {{fqn: row.rival}})
WITH row, k, rival WHERE rival IS NOT NULL OR row.rival = {text_address("k")}
RETURN row.request AS request, coalesce(rival.title, k.title, '') AS title, coalesce(k.type, '') AS entry_type,
       coalesce(rival.content_hash, k.content_hash, '') AS content_hash,
       size(coalesce(rival.content, k.content, '')) AS chars,
       CASE WHEN rival IS NULL THEN toString(k.updated_at) ELSE toString(rival.created_at) END AS written_at
"""


async def raise_revision_conflicts(
    repo: Neo4jRepository,
    *,
    project_id: str,
    report: SweepReport,
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
) -> None:
    """Raise a conflict task for each conflict a served line reads, and close the ones it no longer reads.

    What it did is added to ``report`` — the sweep's, which the RPC answers with: the states found (by reason), the
    requests raised, already standing or set aside, and the tasks closed. Nothing runs for a paused pass, nor in a
    project with no revision.
    """
    if report.paused or not await claim_line_text.project_has_revisions(repo, project_id):
        return
    stamp = datetime.now(UTC).isoformat()
    lines = await _served_lines(repo, project_id)
    specs: list[RequestSpec] = []
    for line in lines:
        specs += await _conflicts_on(repo, project_id, line, quiet_window)
    for spec in specs:
        report.count(spec.reasons)
    if specs:
        raised, already, obsoleted = await _raise(repo, project_id, specs, stamp)
        report.raised += raised
        report.already += already
        report.obsoleted += obsoleted
    report.closed += await _close_ended(repo, project_id, lines, specs, stamp)


async def _served_lines(repo: Neo4jRepository, project_id: str) -> list[dict[str, Any]]:
    """The live lines the project's last pass served (KR-16), by fqn."""
    state = await repo.query(PAIRS_SINCE_CYPHER, fqn=review_state_fqn(project_id))
    served = set(state[0]["served"] or ()) if state else set()
    lines = await repo.query(ACTIVE_LINES_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE)
    return sorted((dict(line) for line in lines if str(line["fqn"]) in served), key=lambda line: str(line["fqn"]))


async def _conflicts_on(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], quiet_window: timedelta,
) -> list[RequestSpec]:
    """`CONFLICTS_ON_LINE_CYPHER` on ``line``, each row the task it asks."""
    scope = await line_text_scope(repo, ReviewLine.of_branch(project_id, line))
    rows = await repo.query(
        CONFLICTS_ON_LINE_CYPHER, line_fqn=str(line["fqn"]), pid=project_id, history=sorted(HISTORY_TYPES), uid="",
        **scope.params(),
    )
    return [_task(line, row, quiet_window) for row in rows]


def _task(line: Mapping[str, Any], row: Mapping[str, Any], quiet_window: timedelta) -> RequestSpec:
    """The pair task one conflict asks: about the text the line reads, against the rival text."""
    written_at = str(row["written_at"] or "")
    return RequestSpec(
        entry_fqn=str(row["entry_fqn"]), line_fqn=str(line["fqn"]), incarnation=str(line.get("incarnation") or "1"),
        entry_hash=str(row["entry_hash"] or ""), code_signature="", reasons=(REASON_REVISION_CONFLICT,),
        not_before=_not_before(written_at, quiet_window), event_at=_utc(written_at), task=KNOWLEDGE_REVIEW_TASK_PAIR,
        other_entry_fqn=str(row["rival"]), other_entry_hash=str(row["rival_hash"] or ""),
    )


async def _close_ended(
    repo: Neo4jRepository, project_id: str, lines: Sequence[Mapping[str, Any]], found: Sequence[RequestSpec],
    stamp: str,
) -> int:
    """`CLOSE_ENDED_CYPHER` on ``lines``, keeping the tasks ``found`` asks."""
    if not lines:
        return 0
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        rows = await tx.query(
            CLOSE_ENDED_CYPHER, pid=project_id, pending=REQUEST_PENDING, obsolete=REQUEST_OBSOLETE,
            lines=sorted(str(line["fqn"]) for line in lines), reason=REASON_REVISION_CONFLICT,
            standing=sorted(request_fqn(project_id, spec) for spec in found), cause=CAUSE_CONFLICT_ENDED, now=stamp,
        )
    return int(rows[0]["closed"] or 0) if rows else 0


async def rival_texts(repo: Neo4jRepository, taken: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The rival text of each conflict task among ``taken`` (a lease's rows), by request fqn — `RIVAL_TEXTS_CYPHER`.

    ``title``, ``entry_type``, ``content_hash``, ``chars`` and ``written_at``, as the queue's entries carry them; a
    rival no longer in the graph is left out, and its task is staged with an empty other side.
    """
    asked = [
        {"request": str(row["fqn"]), "entry": str(row["entry_fqn"]), "rival": str(row.get("other_entry_fqn") or "")}
        for row in taken if REASON_REVISION_CONFLICT in (row.get("reasons") or ())
    ]
    if not asked:
        return {}
    return {str(row["request"]): dict(row) for row in await repo.query(RIVAL_TEXTS_CYPHER, rows=asked)}


def pair_other(row: Mapping[str, Any], entries: Mapping[str, Any], rivals: Mapping[str, Any]) -> dict[str, Any]:
    """The other side of a pair task as the reviewer is told it: a conflict's rival text by its own address
    (:func:`rival_texts`), any other pair's other entry as the lease's line reads it (``entries``)."""
    other_fqn = str(row.get("other_entry_fqn") or "")
    conflict = REASON_REVISION_CONFLICT in (row.get("reasons") or ())
    other = rivals.get(str(row["fqn"]), {}) if conflict else entries.get(other_fqn, {})
    return {
        "other_entry_fqn": other_fqn,
        "other_entry_title": str(other.get("title") or ""),
        "other_entry_type": str(other.get("entry_type") or ""),
        "other_entry_hash": str(other.get("content_hash") or ""),
        "other_content_chars": int(other.get("chars") or 0),
        "other_written_at": str(other.get("written_at") or ""),
    }


# ---------------------------------------------------------------------------
# What a verdict on the two texts means (BR-4.6b-2b-2)
# ---------------------------------------------------------------------------

#: What each relation a reviewer gives the two texts found, as the request's journal and the conflict's reader say it.
_FOUND = {
    REPLACES: "the text this line reads supersedes the other",
    REPLACED_BY: "the other text supersedes the one this line reads",
    DISPUTES: "the two texts contradict each other",
    ALONGSIDE: "the two texts agree or complement each other, so one text made from both loses nothing",
}

#: The answered requests about one conflict — the entry, the text its line reads, the rival text's address and hash —
#: whose verdict was applied, newest first. Sought through the requests of the entry, of which there are a handful.
CONFLICT_VERDICT_CYPHER = """
// claim-reviews:revision-conflict-verdict
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, entry_fqn)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.other_entry_fqn = $rival
  AND $reason IN coalesce(r.reasons, []) AND r.application = $applied
  AND r.reviewed_hash = $text_hash AND r.other_reviewed_hash = $rival_hash
RETURN r.fqn AS fqn, coalesce(r.answer, '') AS answer, coalesce(toString(r.answered_at), '') AS answered_at
ORDER BY answered_at DESC, fqn
LIMIT 1
"""


def is_conflict_pair(entry_fqn: str, other_entry_fqn: str) -> bool:
    """Whether a pair task is about two texts of ONE entry: its other side is a text's own address of that entry
    (``<entry>@<n>`` or ``<entry>@head``), which only :func:`raise_revision_conflicts` gives a task."""
    return bool(entry_fqn) and other_entry_fqn != entry_fqn and entry_of_text_address(other_entry_fqn) == entry_fqn


def conflict_verdict_cause(relation: str) -> str:
    """What an applied verdict on two texts of one entry did — the request's cause, what a person reads on it; "" for
    a relation that marks nothing a reader can be told."""
    if relation not in _FOUND:
        return ""
    return (
        f"two texts of one entry (a revision conflict): {_FOUND[relation]}. Review rewrites no text (R-KR-48) and "
        "marks no position: the entry's readers on a line reading these two texts are told it beside the conflict, "
        "and an edit made from both ends the conflict (BR-D5)"
    )


def plan_verdict(answer: Mapping[str, Any], entry: EntryNow | None, read_hash: str) -> Plan:
    """What a verdict (``answer``) on two texts of one entry becomes — `claim_application._plan` hands it here: nothing
    written, applied with what it found, or refused when the line no longer reads the text the reviewer read
    (R-KR-23). The rival text is matched by the conflict's reader (:func:`conflict_review`)."""
    cause = conflict_verdict_cause(str(answer.get("relation") or "").strip()) or CAUSE_NOTHING_TO_MARK
    return entry_refusal(entry, read_hash) or Plan(state=APPLICATION_APPLIED, cause=cause)


async def conflict_review(repo: Neo4jRepository, project_id: str, entry: Mapping[str, Any]) -> dict[str, str] | None:
    """The newest applied verdict about the conflict ``entry`` was read with — ``relation``, the reviewer's words
    (``what``), ``answered_at`` and the ``request`` — or None: no conflict, no verdict, or one about other texts.

    ``entry`` is a read by address (``revision_conflict``, ``content_hash`` of the text the line reads, ``fqn``). The
    rival's hash is read by its own address (:data:`RIVAL_TEXTS_CYPHER`): a head rival is the text the head holds now,
    and a verdict about what it held before is about another text."""
    rival = str(entry.get("revision_conflict") or "")
    fqn = str(entry.get("fqn") or "")
    if not rival or not fqn:
        return None
    texts = await repo.query(RIVAL_TEXTS_CYPHER, rows=[{"request": "", "entry": fqn, "rival": rival}])
    if not texts:
        return None
    rows = await repo.query(
        CONFLICT_VERDICT_CYPHER, pid=project_id, entry=fqn, rival=rival, reason=REASON_REVISION_CONFLICT,
        applied=APPLICATION_APPLIED, text_hash=str(entry.get("content_hash") or ""),
        rival_hash=str(texts[0]["content_hash"] or ""),
    )
    if not rows:
        return None
    try:
        answer = json.loads(str(rows[0]["answer"]))
    except ValueError:
        return None
    relation = str(answer.get("relation") or "") if isinstance(answer, dict) else ""
    if relation not in _FOUND:
        return None
    return {
        "relation": relation, "what": str(answer.get("what") or "").strip(),
        "answered_at": str(rows[0]["answered_at"]), "request": str(rows[0]["fqn"]),
    }


#: The key a conflict's verdict rides under beside its entry, on every read that names the conflict (BR-4.6c).
CONFLICT_REVIEW = "revision_conflict_review"


async def conflict_reviews(
    repo: Neo4jRepository, project_id: str, entries: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, str]]:
    """:func:`conflict_review` for each of ``entries`` read with a conflict, by entry fqn — what `claim_delivery` puts
    beside the entry on the hook's delivery, the brief, ``get_knowledge`` and the listing (BR-4.6c).

    Costs two reads per entry read with a conflict and none for any other: a conflict needs two branches' edits of one
    entry merged into one line, and the reads it serves hand over tens of entries."""
    found: dict[str, dict[str, str]] = {}
    for entry in entries:
        if not str(entry.get("revision_conflict") or ""):
            continue
        review = await conflict_review(repo, project_id, entry)
        if review is not None:
            found[str(entry.get("fqn") or "")] = review
    return found
