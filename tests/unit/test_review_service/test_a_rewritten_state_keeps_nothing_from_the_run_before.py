"""A line's stored review state says only what the LAST run said.

`BatchUpsert` merges — `SET n += properties` — so a key a later write leaves out keeps
whatever an earlier run wrote there. The state node writes several properties only when
they hold (the failure index, the rule reach, the unmeasurable reason, the truncation),
and a clean run after a failing one therefore carried the failing run's reasons forward.
Measured 2026-09-23 on git_test: `review/block6-acceptance` read "1 of 1 unit reviewed ·
100% covered" and, beneath it, "Not checked: 1 — this exact review is already running",
a sentence left by a duplicate run that had finished a minute before the clean one.

The composer now NAMES what it did not write (`OverlayNode.absent`), the writer hands the
names to graph-service as `absent_properties`, and graph-service removes each — pinned on
that side in `tests/unit/test_graph_service/test_an_absent_property_is_removed.py`.

The optional set is DERIVED here from the composer's own behaviour: everything a run with
every optional input writes and a bare run does not. A property made conditional later
cannot be left out of `absent` without this file going red — a list typed into this test
would be written by the author who forgot the property.
"""

from __future__ import annotations

from typing import TypedDict

import pytest
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest, BatchUpsertResponse
from ai_council_shared.graph_batch import NodeRow, decode_rows
from review_service.domain.persist import OverlayNode, compose_run
from review_service.domain.reconcile import Ledger, Outcome, RuleReach
from review_service.domain.unit_identity import DiffFile, Fingerprint, select_units
from review_service.graph_writer import GraphReviewStateWriter


def _sent_nodes(request: BatchUpsertRequest) -> list[NodeRow]:
    """The nodes a request carries, read by the decoder graph-service itself uses."""
    return decode_rows(request.rows)[0]


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks
    against EVERY keyword parameter of the callee, so the day `store` grew `retire`
    this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}

#: The control for the derivation below: properties known to be written only
#: sometimes. If the derived set does not contain them, the derivation is broken
#: and its equality with `absent` would hold over nothing.
_KNOWN_CONDITIONAL = {
    "failure_reasons", "rules_with", "unmeasurable_reason", "truncated",
    "reviewed_sha", "reviewer_model", "answered_by", "rechecked_because",
}


def _state(*, everything: bool) -> OverlayNode:
    units = select_units([
        DiffFile(operation="modified", path="src/a.py"),
        DiffFile(operation="modified", path="src/b.py"),
    ])
    ledger = Ledger(units)
    first, second = units
    # Who answered (ADR-166) is written only when somebody was named.
    ledger.record(
        first.key, Outcome.CHECKED, answered_as="qwen3-coder-plus" if everything else "",
    )
    if everything:
        ledger.record(second.key, Outcome.FAILED, reason="the reply was empty")
    else:
        ledger.record(second.key, Outcome.CHECKED)
    prints = {u.key: Fingerprint(value=f"fp-{u.key.path}") for u in units}
    nodes = compose_run(
        **_LINE, incarnation="1", ledger=ledger, fingerprints=prints,
        reach=RuleReach(
            with_rules=1, without_rules=1, unknown=0, entity_rules_could_not_bind=1,
        ) if everything else None,
        truncated="the run stopped at its ceiling" if everything else "",
        unmeasurable="there was no denominator" if everything else "",
        reviewed_sha="675321f0" if everything else "",
        reviewer_model="claude-opus-5" if everything else "",
        # The range the review judged (ADR-169): its start and the merge that closed it.
        reviewed_from_sha="b4d45975" if everything else "",
        merged_in_sha="4ef529ea" if everything else "",
        # Why units were judged rather than reused (ADR-170) — written only when some were.
        rechecked_because=(
            {"a finding it raised was never confirmed by the second pass": 1} if everything else {}
        ),
    )
    [state] = [node for node in nodes if node.label == nodes[0].label]
    return state


def test_every_property_the_state_writes_only_sometimes_is_named_when_it_does_not() -> None:
    full, bare = _state(everything=True), _state(everything=False)
    optional = set(full.properties) - set(bare.properties)

    assert optional >= _KNOWN_CONDITIONAL, (
        f"the derivation found {sorted(optional)} — it lost properties known to be "
        "conditional, so comparing it with `absent` would prove nothing"
    )
    assert set(bare.absent) == optional, (
        f"a run that did not write {sorted(optional - set(bare.absent))} must say so: "
        "the store merges, and an unnamed key keeps what the run before wrote there"
    )
    assert not set(full.absent), "a property that WAS written is not absent"
    assert not set(bare.absent) & set(bare.properties)


def test_a_unit_stored_without_its_optional_facts_names_them_absent() -> None:
    """Same merge, one node down: a unit re-reviewed without a reason — or answered by a
    model nobody named (ADR-166) — must not keep what an earlier run stored for it."""
    units = select_units([DiffFile(operation="modified", path="src/a.py")])
    prints = {u.key: Fingerprint(value="fp") for u in units}

    def unit_node(reason: str, answered_as: str) -> OverlayNode:
        ledger = Ledger(units)
        ledger.record(units[0].key, Outcome.CHECKED, reason=reason, answered_as=answered_as)
        nodes = compose_run(
            **_LINE, incarnation="1", ledger=ledger, fingerprints=prints, reach=None,
        )
        [unit] = [node for node in nodes if node.label != nodes[0].label]
        return unit

    full = unit_node("judged against a guessed base", "qwen3-coder-plus")
    bare = unit_node("", "")
    optional = set(full.properties) - set(bare.properties)

    assert optional == {"reason", "answered_as"}, sorted(optional)
    assert set(bare.absent) == optional
    assert not full.absent


class _Graph:
    def __init__(self) -> None:
        self.requests: list[BatchUpsertRequest] = []

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        self.requests.append(request)
        return BatchUpsertResponse(upserted_nodes=len(_sent_nodes(request)), created_edges=0)


@pytest.mark.asyncio
async def test_the_writer_hands_the_absent_names_to_the_store() -> None:
    """The composer's naming is worth nothing unless it reaches the one place that can
    act on it — the upsert request graph-service turns into removals."""
    graph = _Graph()
    bare = _state(everything=False)

    await GraphReviewStateWriter(graph).store(**_LINE, nodes=[bare])  # type: ignore[arg-type]

    [sent] = _sent_nodes(graph.requests[0])
    assert set(sent.absent_properties) == set(bare.absent)
    assert set(bare.absent), "the control: a bare run has absent properties to send"
