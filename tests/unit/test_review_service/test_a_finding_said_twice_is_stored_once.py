"""A finding the model says twice is ONE node, and it never costs the line its review (ADR-169).

A model finding is addressed by what it says — its rule and the fragment it quotes
(`domain/authored.py`, `ai_council_shared.finding_identity`) — and the design records that two
findings with one identity are one thing said twice, held by one node. The run did not collapse
them: it handed the writer both nodes at one address, and the writer refused the WHOLE review
state, because a collision is what a composer defect looks like (before ADR-169 the same pair came
back as `written < requested` and was not stored either). Measured live 2026-09-27 on the stand,
the merged line of the review-range leg: one file, the reviewer quoting one line twice —

    the review state of smoke/merged-line was not stored: 1 node address(es) were composed twice

— and the line's stored review read as never reviewed.

Held here, through `run_review` with only the judge replaced:

* the same finding twice in one reply composes one node, and no address twice;
* one identity quoted in two files composes one node that speaks for BOTH units, so a later
  verdict on either retires it (`FindingRetirement`).

**What collapsing gives up**, by the address's design rather than by this change: the second
wording of a finding said twice, and the second file's place when two files quote one fragment
under one rule. The address has room for neither — it is what keeps a finding's identity stable
across edits above it.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest
from ai_council_shared.agent_job_contract import REVIEW_FINDING_FIELDS, REVIEW_FINDINGS_KEY
from review_service.domain.authored import REVIEW_UNITS
from review_service.domain.persist import FINDING_LABEL
from review_service.domain.run import GroupJudgement
from review_service.domain.second_pass import SecondPassVerdict
from review_service.domain.unit_identity import DiffFile

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _hunk,
    _Judge,
    _rules,
    _run,
)


def _finding(file: str, comment: str) -> dict[str, str]:
    return {
        REVIEW_FINDING_FIELDS["file_path"]: file,
        REVIEW_FINDING_FIELDS["fragment"]: "cursor.execute(sql)",
        REVIEW_FINDING_FIELDS["comment"]: comment,
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }


@pytest.mark.asyncio
async def test_the_same_finding_twice_in_one_reply_is_one_node() -> None:
    files = [DiffFile(operation="modified", path="src/api/a.py")]
    reply = json.dumps({REVIEW_FINDINGS_KEY: [
        _finding("src/api/a.py", "reaches the database"),
        _finding("src/api/a.py", "reaches the database"),
    ]})

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py")], rules=_rules("src/api/a.py"),
        judge=_Judge(src_api=GroupJudgement(reply=reply)),
    )

    findings = [n for n in report.nodes if n.label == FINDING_LABEL]
    assert len(findings) == 1, f"{len(findings)} nodes for one finding said twice"
    twice = [a for a, n in Counter((n.label, n.fqn) for n in report.nodes).items() if n > 1]
    assert not twice, f"the run composed an address twice and the writer refuses it: {twice}"


@pytest.mark.asyncio
async def test_one_identity_in_two_files_is_one_node_speaking_for_both() -> None:
    files = [DiffFile(operation="modified", path="src/api/a.py"),
             DiffFile(operation="modified", path="src/api/b.py")]
    reply = json.dumps({REVIEW_FINDINGS_KEY: [
        _finding("src/api/a.py", "reaches the database"),
        _finding("src/api/b.py", "also reaches the database"),
    ]})

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py"), _hunk("src/api/b.py")],
        rules=_rules("src/api/a.py", "src/api/b.py"),
        judge=_Judge(src_api=GroupJudgement(reply=reply)),
    )

    findings = [n for n in report.nodes if n.label == FINDING_LABEL]
    assert len(findings) == 1
    assert set(findings[0].properties[REVIEW_UNITS].split("\n")) == {
        "src/api/a.py", "src/api/b.py",
    }, "a later verdict on b must still retire the finding b's reviewer raised"
    assert report.retirement is not None
    assert findings[0].fqn in report.retirement.keep


class _FirstCopyUnchecked:
    """A pass in parts whose part carrying the FIRST copy did not answer (ADR-169).

    The first, not the second: a merge that let the LAST copy's stamp stand would read
    `not_performed` by accident if the unchecked copy came last, and pass this test broken.
    """

    async def __call__(self, findings: object, hunks: object) -> SecondPassVerdict:
        return SecondPassVerdict(unchecked=frozenset({0}), unreadable_reason="a part did not answer")


@pytest.mark.asyncio
async def test_one_identity_with_one_copy_unchecked_is_stored_unconfirmed() -> None:
    """The weaker stamp wins (ADR-170): one node speaks for both files, and a node reading
    `performed` while one of its copies stood unchecked would keep its units from being judged
    again — the finding would pass for confirmed where half of it was never looked at."""
    files = [DiffFile(operation="modified", path="src/api/a.py"),
             DiffFile(operation="modified", path="src/api/b.py")]
    reply = json.dumps({REVIEW_FINDINGS_KEY: [
        _finding("src/api/a.py", "reaches the database"),
        _finding("src/api/b.py", "also reaches the database"),
    ]})

    report = await _run(
        files=files, hunks=[_hunk("src/api/a.py"), _hunk("src/api/b.py")],
        rules=_rules("src/api/a.py", "src/api/b.py"),
        judge=_Judge(src_api=GroupJudgement(reply=reply)), second_pass=_FirstCopyUnchecked(),
    )

    [node] = [n for n in report.nodes if n.label == FINDING_LABEL]
    assert node.properties["second_pass"] == "not_performed"
