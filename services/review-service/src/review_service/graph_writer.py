"""Putting a run's ledger into the branch overlay, and reading what landed.

`domain/persist.compose_run` builds the nodes; this sends them. The pair exists
split because composition is a decision and transport is not — the composer has
no gRPC, and this has no opinion about what a ledger should contain.

## The counts are READ, and what they can and cannot prove is stated here

`BatchUpsertResponse` carried nothing until 2026-09-01: a write that landed
everything and one that landed nothing were byte-identical to the caller, and the
log printed `len(req.nodes)` — the input restated as a result. Both halves now
come back, and they are worth very different amounts:

    created_edges     LOAD-BEARING. `BATCH_CREATE_EDGES` MATCHes both ends, so an
                      edge whose target is absent produces no row and vanishes.
                      Only this count varies with the graph.
    upserted_nodes    A TAUTOLOGY FOR A CORRECT INPUT, and the qualification is
                      the whole of it. MERGE yields one node per row, so on
                      unique fqns the count equals the rows sent whenever the
                      query ran at all.

So a caller must NOT read `written == requested` on nodes as evidence that
anything landed correctly. What it does separate is "the write executed" from
"the servicer skipped it" — exactly what an empty response could not say, and
exactly what a review state silently missing from a line looks like.

**One input makes it non-tautological, and it is this module's own hazard.**
Both queries return `count(DISTINCT …)`, so two rows carrying ONE fqn — the
address collision `test_two_units_do_not_share_one_stored_result` guards against
— come back as `written < requested` instead of passing as two. Without DISTINCT
this check was structurally blind to precisely the defect the address discipline
exists to prevent: the composer keeps it from happening, and the count could not
have confirmed that it had not.

That distinction is written here rather than only in the tracker, because the
next reader of this module is the one who will be tempted to trust the ratio.

## Three answers, and a partial write is not a success

    stored        every row the query was given came back
    incomplete    fewer did. On nodes that means the query did not run as sent;
                  on edges it means an end was missing from the graph
    unreachable   the call failed, and the reason travels

A store that reported success on a partial write would let a line read as
reviewed while its ledger never arrived — the same silence the teardown defect
(D3) kept for months, and the reason those counts exist at all.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    QueryRequest,
    QueryResponse,
)
from ai_council_shared.graph_batch import NodeRow, upsert_rows
from ai_council_shared.graph_query import query_rows
from ai_council_shared.overlays import branch_overlay_id

from review_service.domain.persist import STATE_LABEL, OverlayNode
from review_service.domain.run import FindingRetirement
from review_service.line_findings import line_findings_match

logger = logging.getLogger(__name__)

#: The units a finding speaks FOR, newline-joined, as Cypher over a finding bound to `f`. ONE
#: definition, read by the retirement below and by the finality read
#: (`graph_reader.READ_UNITS_AWAITING_SECOND_PASS`, ADR-170): a unit that read sends back to the
#: reviewer must be one whose new verdict the retirement can close, or a retry judges the unit, the
#: finding stays, and the next run sends the unit back again.
#:
#: `review_units` (`domain.authored.REVIEW_UNITS`) when the finding carries it. A finding written
#: before ADR-156 carries no units and no verdicts — the stamp, `review_units` and
#: `review_verdicts` arrived in one change — and a placed one speaks for the file it is PLACED in:
#: its `file_path`. One of those placed nowhere names no unit, so nothing judges it again and
#: nothing retires it (measured 2026-09-27: 12 on the stand; production holds no model finding at
#: all). Verdicts without units is a shape no writer produced, and names no unit either.
FINDING_UNITS = (
    "CASE WHEN coalesce(f.review_units, '') <> '' THEN f.review_units "
    "WHEN coalesce(f.review_verdicts, '') = '' THEN coalesce(f.file_path, '') "
    "ELSE '' END"
)

#: Retires the model findings of a line that no current verdict stands behind.
#:
#: A finding records the unit verdicts that produced it (`review_verdicts`, unit
#: fingerprints). It is retired when NONE of them is still the verdict of a unit of
#: this incarnation — for a placed finding, when its unit was judged again; for one
#: placed nowhere, only when EVERY unit of its call was, since the finding is about
#: the call as a whole. Idempotent: run after every write, so a retirement that
#: failed once is repeated by the next run instead of sticking.
#:
#: A verdict id is not the only way a verdict is replaced (ADR-170). A unit judged again
#: under UNCHANGED inputs — its stored verdict was not final, a finding of it never
#: confirmed by the second pass — keeps its verdict id, so a finding this run did not
#: raise again would read as stood behind forever, and its unit would go back to the
#: reviewer on every run. So a finding EVERY unit of which (`FINDING_UNITS`) this run
#: judged (`$rejudged` — units CHECKED by this run, never one whose call failed) and
#: that this run did not raise (`$keep`) is superseded too. One of two units judged
#: again is not enough: the other one still stands behind it. Measured live on
#: 2026-09-27: PROJ-10387's unconfirmed finding survived the retry that judged its unit
#: and did not raise it.
#:
#: A finding written before verdicts were recorded carries none, so only that second
#: rule reaches it: `FINDING_UNITS` names the unit it is PLACED in, and one placed
#: nowhere names none and is never retired.
#:
#: The third rule is the line's change itself (ADR-171): on a run handed the line's WHOLE
#: change (`$whole_change`), a finding NONE of whose units is in it (`$change`) is about
#: files the line no longer changes. Its verdicts went with `RETIRE_DEPARTED_UNIT_RESULTS`
#: just before, so the first rule would take it too — the third reaches the finding
#: written before verdicts were recorded. A finding placed nowhere stays while ANY unit of
#: its call is still in the change. Until ADR-171 the graph's overlay prune did this, by
#: the overlay's measure (the base's TIP), and it took the review of every merged line.
#:
#: `$keep` is this run's own findings. Labels are literal, not interpolated, so the
#: query that runs is the query a reader of this file sees; the two interpolations are
#: the line's findings (`line_findings`, found by their address rather than by a scan
#: of every finding in the store) and `FINDING_UNITS`, just above.
RETIRE_SUPERSEDED_FINDINGS = f"""
// review:retire-superseded-findings
{line_findings_match('f', '$overlay_scope')}AND NOT f.fqn IN $keep
OPTIONAL MATCH (u:ReviewUnitResult {{project_id: $overlay_scope, incarnation: $incarnation}})
WHERE coalesce(f.review_verdicts, '') <> ''
  AND u.fingerprint IN split(f.review_verdicts, '\\n')
WITH f, count(u) AS standing, {FINDING_UNITS} AS units
WHERE (coalesce(f.review_verdicts, '') <> '' AND standing = 0)
   OR (units <> '' AND all(unit IN split(units, '\\n') WHERE unit IN $rejudged))
   OR ($whole_change = 'true' AND units <> ''
       AND none(unit IN split(units, '\\n') WHERE unit IN $change))
DETACH DELETE f
RETURN count(*) AS retired
"""

#: Retires the stored verdicts of files the line no longer changes (ADR-171).
#:
#: Sent only by a run handed the line's WHOLE change (`FindingRetirement.change`), before
#: `RETIRE_SUPERSEDED_FINDINGS`: a unit's verdict outside the change is about a file the
#: branch reverted, or one its measured range no longer holds, and a finding standing
#: behind it then has no standing verdict. Scoped to this line (`$overlay_scope`) and this
#: incarnation — an earlier incarnation's results are unreachable by address already
#: (`persist.unit_address`) and go with the line.
#:
#: This is the REVIEW's measure of the change — from the fork point, ADR-169 — and not the
#: overlay's (the base's tip). The two disagree on a merged branch on every file, which is
#: why the graph's prune no longer touches review nodes at all.
RETIRE_DEPARTED_UNIT_RESULTS = """
// review:retire-departed-unit-results
MATCH (u:ReviewUnitResult {project_id: $overlay_scope, incarnation: $incarnation})
WHERE NOT u.path IN $change
DETACH DELETE u
RETURN count(*) AS departed
"""


@dataclass(frozen=True)
class StoreOutcome:
    """What a write did, in the three states a caller must tell apart.

    ``reason`` is non-empty exactly when the write did not complete, and it names
    which of the two failures happened. "Wrote nothing because there was nothing
    to write" and "wrote nothing because the call failed" are the same number and
    opposite facts, so the number alone is never the answer.
    """

    requested: int
    written: int
    reason: str = ""
    #: Model findings retired after the write — superseded by a unit's newer verdict.
    retired: int = 0
    #: Stored unit verdicts retired because their file left the line's change (ADR-171).
    #: Zero on a run that was not handed the whole change: it has no ground to retire on.
    departed: int = 0
    #: Why the retirement did not run, when it did not. NOT part of `stored`: the
    #: run's own nodes landed and the line is reviewed; what failed is the clean-up,
    #: so findings an older verdict raised may still show beside the new ones until
    #: the next run's write repeats it.
    retire_reason: str = ""

    @property
    def stored(self) -> bool:
        """Whether the whole ledger reached the graph.

        Deliberately NOT `written > 0`: a run whose selection was empty writes
        one state node and nothing else, and a run that lost half its units also
        writes something. Only "all of it" is a completed write.
        """
        return not self.reason and self.written == self.requested


#: The most nodes one write carries. A run's result went in ONE `BatchUpsert` — one message and
#: one Neo4j transaction — until ADR-169; at ten times big-crm's largest run that is ~9 000 nodes
#: (2 700 unit results, up to 5 970 findings, the state), and ADR-168 measured what one oversized
#: write does to graph-service and to Neo4j's heap. A thousand keeps every transaction small.
REVIEW_STATE_WRITE_CHUNK = 1000


class GraphReviewStateWriter:
    """Sends composed overlay nodes to graph-service.

    Takes a stub for the same reason the reader does: the service opens one
    channel for its lifetime, and a writer opening its own would be a second
    place deciding the transport deadline.
    """

    def __init__(self, graph: GraphServiceStub) -> None:
        self._graph = graph

    async def store(
        self,
        *,
        project_id: str,
        repo_id: str,
        branch: str,
        nodes: Sequence[OverlayNode],
        retire: FindingRetirement | None = None,
    ) -> StoreOutcome:
        """Write ``nodes`` into the branch's overlay and report what landed.

        With ``retire``, the findings no current verdict stands behind are removed
        AFTER the write lands and never before: the other order loses a line's
        findings whenever the write fails, and this one merely leaves superseded
        ones in place until the next run.

        The scope is COMPOSED here from project, repository and branch — the same
        call the composer makes — rather than parsed back out of a node's fqn. An
        overlay fqn's `split('::')[1]` is the overlay KEY, not a path, so anything
        that reverse-parses one eventually reads one for the other.
        """
        if not nodes:
            # Not an error and not a no-op worth hiding: a run that composed
            # nothing has nothing to store, and saying so beats a zero the caller
            # has to interpret.
            return StoreOutcome(requested=0, written=0)

        # Two nodes at one address would merge into one and lose an intention in
        # silence. graph-service counts DISTINCT nodes per request, which catches that
        # inside one request; since the write goes in parts, a collision across two
        # parts would pass that count, so the whole run is checked here first.
        shared = sorted(
            f"{label}:{fqn}"
            for (label, fqn), count in Counter((n.label, n.fqn) for n in nodes).items()
            if count > 1
        )
        if shared:
            logger.warning(
                "review state of %s/%s not written: %d address(es) shared, e.g. %s",
                repo_id, branch, len(shared), shared[0],
            )
            return StoreOutcome(
                requested=len(nodes), written=0,
                reason=(
                    f"the review state of {branch} was not stored: {len(shared)} node "
                    f"address(es) were composed twice ({', '.join(shared[:3])}), and "
                    f"writing both would keep one in silence. Nothing was written. Root "
                    f"cause: a defect of review-service's composer, not of this change"
                ),
            )

        scope = branch_overlay_id(project_id, repo_id, branch)
        # In parts of `REVIEW_STATE_WRITE_CHUNK`, and the line's STATE alone and last:
        # it is what says "this line was reviewed", so a write that stops part-way must
        # never have written it (ADR-169).
        state = [n for n in nodes if n.label == STATE_LABEL]
        rest = [n for n in nodes if n.label != STATE_LABEL]
        parts = [
            rest[start:start + REVIEW_STATE_WRITE_CHUNK]
            for start in range(0, len(rest), REVIEW_STATE_WRITE_CHUNK)
        ]
        if state:
            parts.append(state)

        written = 0
        for part in parts:
            rows = [
                NodeRow(
                    fqn=node.fqn,
                    label=node.label,
                    # The OVERLAY scope, never the base project. A review state
                    # written under the base id would be visible to every reader of
                    # the project and would outlive the line it describes.
                    project_id=scope,
                    properties=dict(node.properties),
                    # Removed by graph-service: the write merges, and a property this
                    # run did not hold must not keep the value an earlier run wrote.
                    absent_properties=tuple(node.absent),
                )
                for node in part
            ]
            try:
                response = await upsert_rows(self._graph, nodes=rows)
            except Exception as exc:  # noqa: BLE001 - every failure is one answer
                logger.warning(
                    "review state write failed for %s/%s after %d of %d nodes",
                    repo_id, branch, written, len(nodes), exc_info=True,
                )
                return StoreOutcome(
                    requested=len(nodes), written=written,
                    reason=f"the review state of {branch} was not stored: {exc}",
                )
            written += response.nodes
            if response.nodes != len(part):
                # Reported, not raised. The run's other work stands; what a caller
                # must not do is treat this line as reviewed, and it needs the
                # numbers to say why.
                logger.warning(
                    "review state write incomplete for %s/%s: %d of %d nodes",
                    repo_id, branch, written, len(nodes),
                )
                return StoreOutcome(
                    requested=len(nodes), written=written,
                    reason=(
                        f"only {written} of {len(nodes)} review-state nodes were "
                        f"written, so this line must not be reported as reviewed"
                    ),
                )
        if retire is None:
            return StoreOutcome(requested=len(nodes), written=written)
        # The verdicts of files that left the line's change first, so a finding standing
        # behind one of them has no standing verdict when the findings are judged next.
        # Each half is idempotent and the next run repeats it, so a failure of one is
        # named and does not stop the other.
        departed, departed_reason = (
            await self._retire_departed(scope, branch, retire)
            if retire.change is not None else (0, "")
        )
        retired, retire_reason = await self._retire(scope, branch, retire)
        if departed:
            logger.info(
                "review of %s retired %d verdict(s) of files the line no longer changes",
                branch, departed,
            )
        return StoreOutcome(
            requested=len(nodes), written=written,
            retired=retired, departed=departed,
            retire_reason="; ".join(r for r in (departed_reason, retire_reason) if r),
        )

    async def _retire_departed(
        self, scope: str, branch: str, retire: FindingRetirement,
    ) -> tuple[int, str]:
        try:
            response = await self._graph.query(QueryRequest(
                cypher=RETIRE_DEPARTED_UNIT_RESULTS,
                parameters={
                    "overlay_scope": scope,
                    "incarnation": retire.incarnation,
                    "change": json.dumps(sorted(retire.change or ())),
                },
                project_id=scope,
                write=True,
            ))
        except Exception as exc:  # noqa: BLE001 - the write stands; say why this did not
            logger.warning(
                "retiring review verdicts of files that left %s failed", branch,
                exc_info=True,
            )
            return 0, (
                f"the stored verdicts of files {branch} no longer changes were not "
                f"retired, so their findings may still show until the next run: {exc}"
            )
        return _count(response, "departed"), ""

    async def _retire(
        self, scope: str, branch: str, retire: FindingRetirement,
    ) -> tuple[int, str]:
        try:
            response = await self._graph.query(QueryRequest(
                cypher=RETIRE_SUPERSEDED_FINDINGS,
                parameters={
                    "overlay_scope": scope,
                    "incarnation": retire.incarnation,
                    # JSON lists: graph-service parses `[`-prefixed parameters back
                    # into native lists (`_parse_query_params`), which `IN` needs.
                    "rejudged": json.dumps(sorted(retire.rejudged)),
                    "keep": json.dumps(sorted(retire.keep)),
                    # The third rule reads both; a slice sends an empty list and says it
                    # is not the whole, rather than an empty change that would mean
                    # "everything left" (`FindingRetirement.change`).
                    "whole_change": "true" if retire.change is not None else "false",
                    "change": json.dumps(sorted(retire.change or ())),
                },
                project_id=scope,
                write=True,
            ))
        except Exception as exc:  # noqa: BLE001 - the write stands; say why this did not
            logger.warning(
                "retiring superseded review findings failed for %s", branch,
                exc_info=True,
            )
            return 0, (
                f"findings superseded by a newer verdict on {branch} were not "
                f"retired, so they may still show beside the new ones until the "
                f"next run: {exc}"
            )
        return _count(response, "retired"), ""


def _count(response: QueryResponse, column: str) -> int:
    """The one count a retirement query returns; ``0`` when it returned none."""
    for row in query_rows(response):
        raw = str(row.get(column, "")).strip()
        if raw.isdigit():
            return int(raw)
    return 0
