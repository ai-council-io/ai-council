"""A held entry asked on its author's lines, once the default line said it does not hold (HK-D25; HK-7.43 part 4d-2b).

A hold by the table (`held`) keeps the branches its writer's working trees reported on (`held.HELD_AUTHOR_LINES`).
HK-D25 resolves it by the knowledge review, in order: the default line first — the old base asks about it there
(`claim_reviews.OLD_BASE_SCOPE_CYPHER`), and a verdict that holds lifts the hold (`claim_hold`); an entry still held
after a verdict on a base line did not hold there, and it is asked here on each of its author's lines that a pass
serves. The answer is settled by the applier (`claim_hold.resolve_hold`): holding on one of them places the entry on
that line and lifts the hold; holding on none keeps it held, saying so.

The request is the old base's (`REASON_OLD_BASE`): the reviewer is asked the same question — nobody has checked this
entry against this line's code, does it hold at this checkout — and it is true here. It is counted among the old base's
in the sweep's report. Like the old base, it waits until the line stands on code as new as the entry (R-KR-01), and it
is asked once per text and line incarnation.

A step of its own after the sweep (`claim_review_rpcs.sweep_claim_reviews`), as the pair listing is: it reads the
lines the sweep served from the project's review state.

WHAT IT DOES NOT DO: ask again when an author's line's code moves after its verdict (the change-driven detections
take no held entry); ask a branch the graph does not know; tell repositories apart — in a project of several, every
repository's branch of that name is asked; see an entry with revisions; ask when the delivery counts could not be
read, as the old base does not.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.knowledge_review import code_predates_claim

from graph_service.domain.claim_line_text import ReviewLine, line_text_scope
from graph_service.domain.claim_reviews import (
    _FIRST_CHECKED,
    ACTIVE_LINES_CYPHER,
    DEFAULT_QUIET_WINDOW,
    HISTORY_TYPES,
    PAIRS_SINCE_CYPHER,
    REASON_OLD_BASE,
    REQUEST_LEASED,
    REQUEST_PENDING,
    Reading,
    RequestSpec,
    SweepReport,
    _raise,
    _spec,
    _weighed,
    line_checkout,
    review_state_fqn,
)
from graph_service.domain.claims import KINDS_NOT_CHECKED_BY_CODE
from graph_service.domain.held import HELD_AUTHOR_LINES, held_lines
from graph_service.domain.knowledge.revision_select import REVISED_TEXT

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

__all__ = ["AUTHOR_LINE_TEXTS_CYPHER", "HELD_AFTER_THE_BASE_CYPHER", "raise_on_author_lines"]

#: The project's held entries the review takes (the old base's rule, a held entry admitted), not history, that keep
#: their author's lines and that a code verdict on a base line of the current incarnation did not release — a verdict
#: there that held would have lifted the hold. A verdict whose kind code does not check (a decision, a measurement —
#: R-KR-58) says nothing about where the claim holds, and asks no line.
HELD_AFTER_THE_BASE_CYPHER = f"""
// claim-reviews:held-after-the-base
MATCH (k:KnowledgeEntry)
WHERE k.project_id = $pid AND k.held_reason IS NOT NULL AND k.{HELD_AUTHOR_LINES} IS NOT NULL
  AND NOT coalesce(k.type, '') IN $history AND {_FIRST_CHECKED}
  AND EXISTS {{
    MATCH (k)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(base:Branch)
    WHERE toLower(toString(coalesce(base.is_base, ''))) = 'true'
      AND coalesce(on.incarnation, '1') = coalesce(base.incarnation, '1')
      AND coalesce(c.kind, '') <> '' AND NOT c.kind IN $not_code_checked AND coalesce(c.archived_at, '') = '' }}
RETURN k.fqn AS entry_fqn, k.{HELD_AUTHOR_LINES} AS author_lines, toString(k.updated_at) AS updated_at
ORDER BY entry_fqn
"""

#: Of the entries named, the text one author's line reads (`claim_line_text.line_text_scope`'s parameters) and whether
#: it was asked there already: an old-base request ever raised for this text on this incarnation, or a code task
#: standing for it. An entry the line reads as deleted is not asked.
AUTHOR_LINE_TEXTS_CYPHER = f"""
// claim-reviews:author-line-texts
UNWIND $entries AS entry_fqn
MATCH (k:KnowledgeEntry {{fqn: entry_fqn}})
CALL (k) {{ WITH k, {REVISED_TEXT} AS line_text RETURN line_text }}
WITH k, coalesce(line_text.content_hash, k.content_hash) AS entry_hash
  WHERE NOT coalesce(line_text.tombstone, false)
  AND NOT EXISTS {{
    MATCH (r:ClaimReviewRequest)
    WHERE r.project_id = $pid AND r.entry_fqn = k.fqn AND r.line_fqn = $line_fqn
      AND r.entry_hash = entry_hash AND coalesce(r.incarnation, '1') = $incarnation
      AND ($old_base IN coalesce(r.reasons, [])
           OR (r.status IN [$standing, $leased] AND coalesce(r.task, $code) = $code)) }}
RETURN k.fqn AS entry_fqn, entry_hash AS content_hash
"""


@dataclass(frozen=True)
class _Pass:
    """What one pass asks every author's line with, and the report it adds to."""

    project_id: str
    reading: Reading
    quiet_window: timedelta
    report: SweepReport


async def raise_on_author_lines(
    repo: Neo4jRepository,
    *,
    project_id: str,
    reading: Reading | None,
    report: SweepReport,
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
) -> None:
    """Raise a code task on each served author's line of each held entry the default line did not release.

    What it raised is added to ``report`` — the sweep's, which the RPC answers with: the requests raised, already
    standing or set aside, the old base's count, and the entries waiting for code as new as themselves. Nothing
    runs for a paused pass, nor without a reading (the old base's rule: the order is the requirement).
    """
    if report.paused or reading is None:
        return
    held = await repo.query(
        HELD_AFTER_THE_BASE_CYPHER, pid=project_id, history=sorted(HISTORY_TYPES),
        not_code_checked=sorted(KINDS_NOT_CHECKED_BY_CODE), uid="",
    )
    asked = _Pass(project_id, reading, quiet_window, report)
    specs: list[RequestSpec] = []
    for line in await _served_author_lines(repo, project_id) if held else []:
        specs += await _specs_on(repo, asked, line, held)
    if not specs:
        return
    raised, already, obsoleted = await _raise(repo, project_id, specs, datetime.now(UTC).isoformat())
    for spec in specs:
        report.count(spec.reasons)
    report.raised += raised
    report.already += already
    report.obsoleted += obsoleted


async def _specs_on(
    repo: Neo4jRepository, asked: _Pass, line: Mapping[str, Any], held: Sequence[Mapping[str, Any]],
) -> list[RequestSpec]:
    """The code tasks ``line`` is to be asked: of the held entries naming it, those not asked there at their text,
    once the line's code is as new as the entry (R-KR-01) — the others counted as waiting."""
    named = {str(row["entry_fqn"]): row for row in held if str(line["name"]) in held_lines(row["author_lines"])}
    checkout, committed_at = line_checkout(line)
    if not named or not checkout:
        return []
    specs: list[RequestSpec] = []
    for row in await _not_asked(repo, asked.project_id, line, sorted(named)):
        entry_fqn = str(row["entry_fqn"])
        updated_at = str(named[entry_fqn].get("updated_at") or "")
        if code_predates_claim(committed_at, updated_at) is not False:
            asked.report.old_base_waiting += 1
            continue
        spec = _spec(
            entry_fqn, line, str(row.get("content_hash") or ""), REASON_OLD_BASE, (REASON_OLD_BASE,), updated_at,
            asked.quiet_window,
        )
        specs.append(_weighed(asked.reading, spec))
    return specs


async def _served_author_lines(repo: Neo4jRepository, project_id: str) -> list[dict[str, Any]]:
    """The live lines other than a base line that the project's last pass served (KR-16), by fqn."""
    state = await repo.query(PAIRS_SINCE_CYPHER, fqn=review_state_fqn(project_id))
    served = set(state[0]["served"] or ()) if state else set()
    lines = await repo.query(ACTIVE_LINES_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE)
    return sorted(
        (line for line in lines if str(line["fqn"]) in served and not line.get("is_base")),
        key=lambda line: str(line["fqn"]),
    )


async def _not_asked(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], entries: Sequence[str],
) -> list[dict[str, Any]]:
    """`AUTHOR_LINE_TEXTS_CYPHER` for ``entries`` on ``line``, its text chosen by the line's own scope."""
    scope = await line_text_scope(repo, ReviewLine.of_branch(project_id, line))
    return await repo.query(
        AUTHOR_LINE_TEXTS_CYPHER, entries=list(entries), pid=project_id, line_fqn=str(line["fqn"]),
        incarnation=str(line.get("incarnation") or "1"), old_base=REASON_OLD_BASE, standing=REQUEST_PENDING,
        leased=REQUEST_LEASED, code=KNOWLEDGE_REVIEW_TASK_CODE, **scope.params(),
    )
