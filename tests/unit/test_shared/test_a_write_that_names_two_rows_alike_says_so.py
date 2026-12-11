"""A write whose rows name one node twice says so, at the one place every writer passes.

graph-service MERGEs a node row by (label, fqn): two rows with one key become one node, and the
later row's properties overwrite the earlier's. Measured on the stand from 2026-09-30: 4 642 of
14 597 node batches wrote fewer nodes than they carried — overloaded Java methods sharing a
`Class.method` fqn, PHP files keyed by their basename — and the only trace was a count in
graph-service's log. The sender is where the rows still differ, so the sender names them.

A stamp (`existing_only`) on a node the same write creates is not a collision: it is how a writer
marks what it has just written.
"""

from __future__ import annotations

import logging

import pytest
from ai_council_shared import graph_batch
from ai_council_shared.graph_batch import NodeRow, batch_upsert_requests

_LOGGER = graph_batch.__name__


def _row(fqn: str, label: str = "Function", **props: str) -> NodeRow:
    return NodeRow(fqn=fqn, label=label, project_id="pid", properties={"name": fqn, **props})


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_two_rows_with_one_key_are_named(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        batch_upsert_requests(nodes=[
            _row("pid::java_function/a.Maker.make", signature="make(String)"),
            _row("pid::java_function/a.Maker.make", signature="make(int)"),
            _row("pid::java_function/a.Maker.other"),
        ])

    (warning,) = _warnings(caplog)
    assert "1 row" in warning
    assert "Function" in warning
    assert "pid::java_function/a.Maker.make" in warning


def test_rows_sharing_a_key_across_requests_are_still_named(caplog: pytest.LogCaptureFixture) -> None:
    # Split into one row per request, the server counts each request apart and never sees fewer
    # than it was sent: only the sender, holding the whole write, can tell.
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        requests = batch_upsert_requests(
            nodes=[_row("pid::php_file/ru_RU.lang"), _row("pid::php_file/ru_RU.lang")],
            max_bytes=1,
        )

    assert len(requests) == 2
    (warning,) = _warnings(caplog)
    assert "pid::php_file/ru_RU.lang" in warning


def test_one_fqn_under_two_labels_is_two_nodes(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        batch_upsert_requests(nodes=[_row("pid::x", label="Class"), _row("pid::x", label="Function")])

    assert _warnings(caplog) == []


def test_a_stamp_on_a_node_the_write_creates_is_not_a_collision(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stamp = NodeRow(
        fqn="pid::ticket/github/7", label="Ticket", project_id="pid",
        properties={"distill_state": "distilled"}, existing_only=True,
    )
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        batch_upsert_requests(nodes=[_row("pid::ticket/github/7", label="Ticket"), stamp])

    assert _warnings(caplog) == []


def test_control_distinct_rows_are_quiet(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        batch_upsert_requests(nodes=[_row("pid::a"), _row("pid::b"), _row("pid::c")])

    assert _warnings(caplog) == []
