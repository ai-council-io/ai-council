"""get_requirement_coverage renders every list the gateway answers, empty ones included (KC-2.13, R-KR-45).

The payload is validated by the gateway's own response model, and the keys the tool must render are
read off that model — a key added there and not here fails, whatever this file lists. An empty break
still renders and says it is empty: "no untested requirements" and "untested was never computed"
must not read alike — so an untested list graph-service could not decide renders as not measurable,
with its cause, and never as "none".
"""
from __future__ import annotations

import re
from typing import Any

import pytest
from ai_council_shared.requirements import requirements_named
from api_gateway.schemas.requirements import RequirementCoverageReport
from grpclib.const import Status
from mcp_server.tools import knowledge_tool
from mcp_server.tools import requirements as tool

from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

pytestmark = pytest.mark.requirement("R-KR-45")

PID = "11111111-1111-1111-1111-111111111111"
PAYLOAD = RequirementCoverageReport.model_validate({
    "requirements": [
        {"id": "R-KR-01", "fqn": f"{PID}::r1", "title": "R-KR-01 · tested", "status": "implemented",
         "tests": [{"path": "tests/test_a.py", "test": "test_a", "line": 3}],
         "items": [{"fqn": f"{PID}::i1", "title": "KC-1 · item", "status": "done"}]},
        {"id": "R-KR-02", "fqn": f"{PID}::r2", "title": "R-KR-02 · untested", "status": "implemented",
         "tests": [], "items": []},
        {"id": "R-KR-03", "fqn": f"{PID}::r3", "title": "R-KR-03 · lagging", "status": "not-implemented",
         "tests": [{"path": "tests/test_a.py", "test": "<module>", "line": 1}],
         "items": [{"fqn": f"{PID}::i1", "title": "KC-1 · item", "status": "done"},
                   {"fqn": f"{PID}::i2", "title": "KC-2 · item", "status": "unstated"}]},
    ],
    "unknown_references": [{"id": "R-KR-99", "path": "tests/test_a.py", "test": "test_ghost", "line": 9}],
    "duplicates": [{"id": "R-KR-03", "entries": [
        {"fqn": f"{PID}::r3", "title": "R-KR-03 · lagging", "status": ""},
        {"fqn": f"{PID}::r3b", "title": "R-KR-03 · twice", "status": ""},
    ]}],
    "untested": ["R-KR-02"],
    "unnamed": ["R-KR-02"],
    "no_open_item": ["R-KR-04"],
    "items_without_status": [{"fqn": f"{PID}::i2", "title": "KC-2 · item", "status": "unstated"}],
    "tested_but_not_implemented": ["R-KR-03"],
    "unreadable_files": ["tests/test_broken.py"],
    "untested_unknown": "",
    "reason": "",
    "items_read": 1,
}).model_dump()
UNKNOWN = "2 files on the analysed default line were stored before test marks were read — a full analysis reads them"


class _Client:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    async def get_requirement_coverage(self, project_id: str) -> dict[str, Any]:
        assert project_id == PID
        return self.payload


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    fake = _Client(PAYLOAD)
    monkeypatch.setattr(tool, "get_client", lambda: fake)

    async def resolve(project: str | None) -> str:
        return PID

    monkeypatch.setattr(tool, "resolve_project", resolve)
    return fake


async def test_every_list_the_gateway_answers_is_rendered(client: _Client) -> None:
    out = await tool.get_requirement_coverage(project="ai_council")

    for key in RequirementCoverageReport.model_fields:
        assert f"<{key}" in out, (key, out)
    assert 'untested count="1"' in out and "R-KR-02" in out
    assert "R-KR-99" in out and "tests/test_a.py" in out and "test_ghost" in out
    assert "R-KR-03 · twice" in out and "tests/test_broken.py" in out


async def test_the_item_line_an_unnamed_break_asks_for_is_one_the_notation_reads(client: _Client) -> None:
    """The break tells a reader which line to write. Every word it names must be one the notation reads
    (`requirements_named`), and the English one must be among them: a reader sent only to «Требования:»
    does not learn that the «Requirements:» line they would write in English is read just as well."""
    out = await tool.get_requirement_coverage(project="ai_council")

    means = re.search(r'<unnamed count="1" means="([^"]*)"', out)
    assert means, out
    words = re.findall(r"«([^»]+)»", means.group(1))
    assert "Requirements:" in words, means.group(1)
    for word in words:
        assert requirements_named(f"- {word} R-KR-07") == {"R-KR-07"}, word


async def test_a_requirement_no_open_item_closes_and_an_item_without_status_are_rendered(
    client: _Client,
) -> None:
    """KC-2.23: the gap nobody will close, and the item whose status is not written, each said."""
    out = await tool.get_requirement_coverage(project="ai_council")

    assert '<no_open_item count="1"' in out and "<number>R-KR-04</number>" in out
    assert '<items_without_status count="1">' in out and "KC-2 · item" in out
    assert 'id="R-KR-03" status="not-implemented"' in out and 'items="2" open_items="0"' in out


async def test_an_empty_break_says_it_is_empty(client: _Client) -> None:
    client.payload = {
        **PAYLOAD, "untested": [], "unnamed": [], "unknown_references": [], "duplicates": [], "no_open_item": [],
        "items_without_status": [],
    }

    out = await tool.get_requirement_coverage(project="ai_council")

    assert '<untested count="0">none</untested>' in out
    assert '<unknown_references count="0">none</unknown_references>' in out
    assert '<no_open_item count="0">none</no_open_item>' in out
    assert '<items_without_status count="0">none</items_without_status>' in out


async def test_an_untested_list_that_could_not_be_decided_is_not_measurable(client: _Client) -> None:
    client.payload = {**PAYLOAD, "untested": [], "untested_unknown": UNKNOWN}

    out = await tool.get_requirement_coverage(project="ai_council")

    assert '<untested count="unknown">not measurable</untested>' in out
    assert f"<untested_unknown>{UNKNOWN}</untested_unknown>" in out
    assert '<untested count="0">' not in out
    # A test found is a fact; "no test found" is not one while files are unread.
    assert 'id="R-KR-01" status="implemented" tests="1"' in out
    assert 'id="R-KR-02" status="implemented" tests="unknown"' in out


async def test_a_decided_untested_list_says_every_file_was_read(client: _Client) -> None:
    out = await tool.get_requirement_coverage(project="ai_council")

    assert '<untested count="1"' in out
    assert "<untested_unknown>no — every file that can carry a mark was read</untested_unknown>" in out


async def test_a_project_without_requirements_says_why(client: _Client) -> None:
    client.payload = {**PAYLOAD, "requirements": [], "reason": "no requirements"}

    out = await tool.get_requirement_coverage(project="ai_council")

    assert "<reason>no requirements</reason>" in out and 'requirement' in out


@pytest.mark.asyncio
async def test_a_taken_number_is_not_told_to_re_read_the_entry() -> None:
    """graph-service raises ALREADY_EXISTS for a number another entry holds; the refusal is built by
    the gateway's own code, so the shape is the one the tool really meets."""
    refusal = await gateway_refusal(
        Status.ALREADY_EXISTS, "R-KR-07 is already the number of «R-KR-07 · holds».",
    )
    report = knowledge_tool._rejection_report(refusal)  # noqa: SLF001

    assert report is not None and "R-KR-07 is already" in report and 'kind="already_exists"' in report
    assert "Re-read the entry" not in report


@pytest.mark.asyncio
async def test_a_stale_body_is_still_told_to_re_read() -> None:
    refusal = await gateway_refusal(Status.ABORTED, "the entry changed since it was read")
    report = knowledge_tool._rejection_report(refusal)  # noqa: SLF001

    assert report is not None and "Re-read the entry" in report
    assert 'kind="changed_since_read"' in report


def _at_scale() -> dict[str, Any]:
    """Ten times the largest spec measured (`tests/scale_profile.py`), every list at once."""
    from tests.scale_profile import HEADROOM, REQUIREMENT_MARKS_LARGEST, REQUIREMENTS_LARGEST

    requirements = HEADROOM * REQUIREMENTS_LARGEST
    marks = HEADROOM * REQUIREMENT_MARKS_LARGEST
    numbers = [f"R-KR-{n:04d}" for n in range(requirements)]
    return {
        **PAYLOAD,
        "requirements": [
            {"id": number, "fqn": f"{PID}::knowledge/decision/{number.lower()}",
             "title": f"{number} · a requirement whose wording runs as long as the spec's do",
             "status": "partially-implemented",
             "tests": [{"path": "tests/unit/test_something_rather_long.py", "test": "test_it_holds", "line": 3}],
             "items": [{"fqn": f"{PID}::i", "title": "KC-2.20 · an item", "status": "done"}]}
            for number in numbers
        ],
        "unknown_references": [
            {"id": f"R-ZZ-{n}", "path": "tests/unit/test_somewhere_far.py", "test": f"test_case_{n}", "line": n}
            for n in range(marks)
        ],
        "untested": numbers, "unnamed": numbers, "no_open_item": numbers,
        "tested_but_not_implemented": numbers,
        "unreadable_files": [f"tests/unit/test_unreadable_{n}.py" for n in range(marks)],
        "items_without_status": [
            {"fqn": f"{PID}::knowledge/note/{n}", "title": f"KC-9.{n} · an item without status", "status": "unstated"}
            for n in range(requirements)
        ],
    }


@pytest.mark.requirement("R-KR-42")
async def test_a_spec_ten_times_the_largest_fits_the_client_and_says_what_it_left_out(client: _Client) -> None:
    """The page's size is set by the project, not by an argument: every list shares one budget,
    each says what it left out, and every count is what the project has."""
    from mcp_server.tools.response_budget import REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS

    client.payload = _at_scale()

    out = await tool.get_requirement_coverage(project="ai_council")

    assert len(out) <= REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS, len(out)
    requirements = len(client.payload["requirements"])
    assert f'<requirement_coverage requirements="{requirements}">' in out
    for key in ("requirements", "unknown_references", "no_open_item", "items_without_status", "unreadable_files"):
        assert f"<{key} count=" in out and "budget_omitted=" in out.split(f"<{key} count=", 1)[1].split(">", 1)[0], key


async def test_a_spec_that_fits_is_rendered_whole(client: _Client) -> None:
    out = await tool.get_requirement_coverage(project="ai_council")

    assert "budget_omitted" not in out
    assert out.count("<requirement id=") == len(PAYLOAD["requirements"])
