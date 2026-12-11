"""GetRequirementCoverage carries the report whole — every break the domain decided (KC-2.13, R-KR-45).

The servicer is driven over the REAL `requirement_coverage.coverage_for` on a store that answers the
three reads, and the response is compared with the report the domain builds from the same rows: a
field the message drops, or a break the servicer re-derives, differs here.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import GetRequirementCoverageRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import requirement_coverage
from graph_service.domain.claim_line_text import REVISIONS_IN_THE_PROJECT_CYPHER
from graph_service.domain.entry_requirements import requirement_props
from graph_service.domain.requirement_coverage import ITEMS_CYPHER, REQUIREMENTS_CYPHER, TESTS_CYPHER
from graph_service.servicer import GraphServiceImpl
from grpclib.exceptions import GRPCError

pytestmark = pytest.mark.requirement("R-KR-45")

PID = "pid"
ROWS: dict[str, list[dict[str, Any]]] = {
    REQUIREMENTS_CYPHER: [
        {"fqn": f"{PID}::r1", "title": "R-KR-01 · tested", "tags": json.dumps(["requirement", "implemented"])},
        {"fqn": f"{PID}::r2", "title": "R-KR-02 · untested", "tags": json.dumps(["requirement", "implemented"])},
        {"fqn": f"{PID}::r3", "title": "R-KR-03 · lagging", "tags": json.dumps(["requirement", "not-implemented"])},
        {"fqn": f"{PID}::r3b", "title": "R-KR-03 · twice", "tags": json.dumps(["requirement", "not-implemented"])},
    ],
    # As the writer stores an item's numbers — through its own function — and `ITEMS_CYPHER` returns them.
    ITEMS_CYPHER: [
        {"fqn": f"{PID}::i1", "title": "KC-1 · item", "tags": json.dumps(["kc-item", "status-done"]),
         "named": requirement_props("- Требования: R-KR-01, R-KR-03.")["requirements_named"], "chars": None},
        {"fqn": f"{PID}::i2", "title": "KC-2 · item", "tags": json.dumps(["kc-item"]),
         "named": requirement_props("- Требования: R-KR-01.")["requirements_named"], "chars": None},
    ],
    TESTS_CYPHER: [{"files": [
        {"path": "tests/test_a.py", "refs": json.dumps([
            {"id": "R-KR-01", "test": "test_a", "line": 3},
            {"id": "R-KR-03", "test": "<module>", "line": 1},
            {"id": "R-KR-99", "test": "test_ghost", "line": 9},
        ])},
    ], "unread": 0}],
}
#: The second world: one file whose marks could not be read and two never read — "untested" is unknown.
PARTLY_READ: dict[str, list[dict[str, Any]]] = {
    **ROWS,
    TESTS_CYPHER: [{
        "files": [*ROWS[TESTS_CYPHER][0]["files"], {"path": "tests/test_broken.py", "refs": "{"}],
        "unread": 2,
    }],
}


class _Store:
    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        if cypher == REVISIONS_IN_THE_PROJECT_CYPHER:
            return []  # a project without revisions: the report reads its heads (BR-4.4e)
        return self.rows[cypher]


def _servicer(rows: dict[str, list[dict[str, Any]]] = ROWS) -> GraphServiceImpl:
    return GraphServiceImpl(repository=_Store(rows), audit=NullAuditEmitter())  # type: ignore[arg-type]


async def test_the_response_is_the_report() -> None:
    report = await requirement_coverage.coverage_for(_Store(ROWS), PID)  # type: ignore[arg-type]
    breaks = report.breaks()

    answer = await _servicer().get_requirement_coverage(GetRequirementCoverageRequest(project_id=PID))

    assert [(r.id, r.fqn, r.title, r.status) for r in answer.requirements] == [
        (r.id, r.fqn, r.title, r.status) for r in report.requirements
    ]
    assert [[(t.path, t.test, t.line) for t in r.tests] for r in answer.requirements] == [
        [(t.path, t.test, t.line) for t in r.tests] for r in report.requirements
    ]
    assert [[(i.fqn, i.title, i.status) for i in r.items] for r in answer.requirements] == [
        [(i.fqn, i.title, i.status) for i in r.items] for r in report.requirements
    ]
    unknown = [(u.id, u.path, u.test, u.line) for u in answer.unknown_references]
    assert unknown == [("R-KR-99", "tests/test_a.py", "test_ghost", 9)]
    duplicates = [(d.id, [e.fqn for e in d.entries]) for d in answer.duplicates]
    assert duplicates == [("R-KR-03", [f"{PID}::r3", f"{PID}::r3b"])]
    assert list(answer.untested) == breaks["untested"] == ["R-KR-02"]
    assert list(answer.unnamed) == breaks["unnamed"] == ["R-KR-02"]
    # R-KR-03 is not built and only a done item names it (KC-2.23).
    assert list(answer.no_open_item) == breaks["no_open_item"] == ["R-KR-03"]
    assert [(i.fqn, i.status) for i in answer.items_without_status] == [
        (i.fqn, i.status) for i in report.items_without_status
    ] == [(f"{PID}::i2", "unstated")]
    assert list(answer.tested_but_not_implemented) == ["R-KR-03"]
    assert list(answer.unreadable_files) == []
    assert answer.untested_unknown == report.untested_unknown() == ""
    assert answer.items_read == 2 and answer.reason == ""


async def test_an_unknown_untested_crosses_as_its_cause_not_as_an_empty_list() -> None:
    report = await requirement_coverage.coverage_for(_Store(PARTLY_READ), PID)  # type: ignore[arg-type]

    answer = await _servicer(PARTLY_READ).get_requirement_coverage(GetRequirementCoverageRequest(project_id=PID))

    assert report.untested() is None
    assert list(answer.untested) == []
    assert answer.untested_unknown == report.untested_unknown() != ""
    assert "2 files" in answer.untested_unknown and "1 file could not be read" in answer.untested_unknown
    assert list(answer.unreadable_files) == ["tests/test_broken.py"]


async def test_a_request_without_a_project_is_refused() -> None:
    with pytest.raises(GRPCError) as refused:
        await _servicer().get_requirement_coverage(GetRequirementCoverageRequest(project_id=""))
    assert "project_id" in str(refused.value.message)
