"""A finding the run REPORTS is a finding the overlay will HOLD.

## What this does NOT check

It does not check that anything writes the node to Neo4j — `compose_run` composes,
the caller upserts. And it says nothing about the unified problem feed's own
query: that reader is `graph_reader.py:145`, and whether a stored node reaches a
screen is a different measurement.

## Why the seam was open

Measured 2026-09-10: `author_finding` (`domain/authored.py:119`) composes exactly
the node the branch overlay wants, is covered by tests, and had **zero production
importers**. The control that makes that a finding rather than a grep result: the
sibling domain function `compose_run` has one (`domain/run.py`). So the search can
find a caller when there is one.

The consequence was not "no findings on a screen" — it was that the reader could
not tell an empty feed from a broken one:

    MATCH (f:Finding {source_kind:'model'})   ->  0
    the only assignment of `source_kind`       ->  inside the unimported module

so no run, however good, could produce a node the reader matches. The reader has
been ready since it was written (`graph_reader.py:145`, `:208`).

## Where the call belongs, and why not later

`author_finding` needs the model's `fragment` — it is what the fingerprint is
taken over — and `ReviewFinding` does not carry one. The pair `(raw, anchor)`
exists in exactly one place, `_findings_of`, one iteration at a time. Authoring
anywhere later would need the pair reconstructed, and a positional join against
`anchors` is broken by the second pass, which FILTERS.

So the node is composed beside the finding, and the second pass filters both
through the finding's own `fingerprint` — a real key, not an index.
"""
from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
)
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import ReviewFinding
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import FINDING_LABEL, OverlayNode
from review_service.domain.run import GroupJudgement, RunReport, run_review
from review_service.domain.second_pass import SecondPassVerdict
from review_service.domain.unit_identity import DiffFile, supplied_files

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _reply,
    _rules,
    _run,
)


def _finding_nodes(report: RunReport) -> list[OverlayNode]:
    """Nodes this run composed FOR FINDINGS, told apart by their label.

    By label rather than by counting what is left after the unit nodes: a count
    is right until the run composes a third kind of node, and then it is wrong
    with no symptom.
    """
    return [n for n in report.nodes if n.label == FINDING_LABEL]


@pytest.mark.asyncio
async def test_a_placed_finding_leaves_a_node_addressed_to_it() -> None:
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py")],
        rules=_rules("src/api/a.py"), judge=judge,
    )

    assert len(report.findings) == 1, "precondition: the run reported one finding"
    nodes = _finding_nodes(report)
    assert len(nodes) == 1, (
        "the run reported a finding and composed no node for it — the unified "
        "feed's reader matches `source_kind: 'model'` and would see nothing"
    )
    assert nodes[0].properties["source_kind"] == "model"
    assert _LINE["branch"] in nodes[0].fqn, (
        "the node must be addressed to the LINE it was found on: a finding stored "
        "under the base scope would be shown to everyone, on every branch"
    )


@pytest.mark.asyncio
async def test_a_run_that_found_nothing_composes_no_finding_node() -> None:
    """The control. Without it, a composer that emitted a node unconditionally —
    or one that emitted the same stub every run — passes the test above."""
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    judge = _Judge(src_api=GroupJudgement(reply='{"findings": []}'))

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py")],
        rules=_rules("src/api/a.py"), judge=judge,
    )

    assert report.findings == ()
    assert _finding_nodes(report) == []


@pytest.mark.asyncio
async def test_the_finding_and_its_node_agree_on_the_finding_s_identity() -> None:
    """The join that survives the second pass, asserted as a join.

    `fingerprint` is what tells one finding from another across runs, so it is
    also what says WHICH finding a node belongs to. Asserting the two carry the
    same value is what makes the filtering in the previous tests a join on a key
    rather than a coincidence of ordering.
    """
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    judge = _Judge(src_api=GroupJudgement(
        reply=_reply(file="src/api/a.py", quote="cursor.execute(sql)"),
    ))

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py")],
        rules=_rules("src/api/a.py"), judge=judge,
    )

    finding = report.findings[0]
    node = _finding_nodes(report)[0]
    assert finding.fingerprint, (
        "the domain finding carries no fingerprint, so nothing can say which "
        "node belongs to it — the proto declares the field and nobody assigns it"
    )
    assert node.properties["fingerprint"] == finding.fingerprint


# --- the input where a broken join can answer wrongly ------------------------


def _reply_pair(*, file: str) -> str:
    """Two findings in one reply, told apart by their fragment.

    The fingerprint is taken over the fragment, so two different fragments are
    what make the two authored nodes distinguishable — which is the whole point
    of the input below.
    """
    def one(fragment: str, comment: str) -> dict[str, str]:
        return {
            REVIEW_FINDING_FIELDS["file_path"]: file,
            REVIEW_FINDING_FIELDS["fragment"]: fragment,
            REVIEW_FINDING_FIELDS["comment"]: comment,
            REVIEW_FINDING_FIELDS["category"]: "layering",
            REVIEW_FINDING_FIELDS["severity"]: "high",
        }

    return json.dumps({REVIEW_FINDINGS_KEY: [
        one("cursor.execute(sql)", "reaches the database"),
        one("json.dumps(payload)", "serialises in the gateway"),
    ]})


@pytest.mark.asyncio
async def test_a_finding_the_second_pass_removed_leaves_no_node_behind() -> None:
    """The discriminating input, and the reason the join exists at all.

    Every test above reports ONE finding and keeps it, so the authored list and
    the surviving list are parallel — and on parallel lists a composer that
    ignored the key entirely, emitting a node per authored finding, answers
    exactly like the correct one. Measured: with the filter removed, the whole
    review-service suite stayed green.

    Here the second pass refutes the FIRST of two. A run that composed nodes
    without joining would store a node for a comment it decided not to stand
    behind — the reader's feed would then show a finding the run itself removed,
    and nothing in the report would say where it came from.
    """
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    hunks = [Hunk(
        file_path="src/api/a.py", new_start=1,
        lines=(" import os", "+cursor.execute(sql)", "+json.dumps(payload)"),
    )]
    judge = _Judge(src_api=GroupJudgement(reply=_reply_pair(file="src/api/a.py")))

    async def _refute_the_first(
        findings: Sequence[ReviewFinding], _hunks: Sequence[Hunk],
    ) -> SecondPassVerdict:
        assert len(findings) == 2, "precondition: the pass was shown both findings"
        return SecondPassVerdict(refuted=frozenset({0}))

    report = await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks,
        rules=_rules("src/api/a.py"), reviewer=_REVIEWER, overlay=_OVERLAY,
        stored={}, judge=judge, allow_reuse=True, second_pass=_refute_the_first,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY, whole_change=False,
    )

    assert len(report.findings) == 1, (
        "precondition: the second pass removed one of the two findings"
    )
    survivor = report.findings[0]
    nodes = _finding_nodes(report)
    assert len(nodes) == 1, (
        f"the run stands behind one finding and composed {len(nodes)} nodes — a "
        "node for a removed finding is a comment the run itself refuted, stored "
        "where a reader will act on it"
    )
    assert nodes[0].properties["fingerprint"] == survivor.fingerprint, (
        "the surviving node belongs to the REMOVED finding: the join is on "
        "position, and the second pass is exactly what breaks position"
    )
