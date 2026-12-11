"""A review finding is checked against the open defects of the reader's line (ADR-234, DF-7.6).

The review tools hand an agent findings about its own change. When one of them is a defect the register already
holds, the agent must be told so — or it files a duplicate; when none is, it is offered the `create_defect` call with
the tags the register asks for. The review itself writes nothing: the gateway double below fails on any write.

The search is `defects_tool.near_open_defects`, the one `create_defect` asks before filing — not a second one. Its
double answers by the words of the query, so a check that sent the wrong text (or none) finds nothing and the
"names the open defect" tests go red; a closed defect the search returns must not be named, because only the listing
of the reader's line says what is open.

What the check may never do is turn a register it could not read into "no open defect": that would invite the
duplicate the check exists to stop. A failure and a timeout are each said in words, and the findings stay whole.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from ai_council_shared.agent_budgets import MCP_COLLECT_MARGIN_SECONDS
from api_gateway.routes.review import CoverageSchema
from graph_service.domain.knowledge import defect_tags
from mcp_server.tools import local_review, review_defects
from mcp_server.tools.branch_anchors import LineUnderReview

_PATH = "services/billing/src/billing_core/ledger.py"
_PATCH = (
    f"diff --git a/{_PATH} b/{_PATH}\n"
    f"--- a/{_PATH}\n"
    f"+++ b/{_PATH}\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    "-removed\n"
)
_NUMSTAT = f"1\t1\t{_PATH}\n"

_OPEN = "p::knowledge/note/1a2b3c4d00000000"
_CLOSED = "p::knowledge/note/9f8e7d6c00000000"


def _defect(fqn: str, status: str, title: str) -> dict[str, Any]:
    return {"fqn": fqn, "title": title, "type": "note", "created_at": "2026-12-01T10:00:00Z",
            "tags": ["defect", f"defect-status-{status}", "defect-severity-major", "defect-component-billing-core"]}


_LISTING = [
    _defect(_OPEN, "open", "Defect: the ledger total drops refunds — billing-core"),
    _defect(_CLOSED, "fixed", "Defect: the ledger rounds half cents down — billing-core"),
]


def _finding(title: str, judgement: str, severity: str = "high") -> dict[str, Any]:
    return {"title": title, "judgement": judgement, "severity": severity, "category": "correctness",
            "rule": "", "suggestion": "", "reasoning": "", "places": [{"file_path": _PATH, "line": 2}]}


def _completed(findings: list[dict[str, Any]]) -> dict[str, Any]:
    return {"state": "COMPLETED", "run_id": "r1", "result": {
        "coverage": CoverageSchema(selected=1, reused=0, checked=1, failed=0, waived=0, verdict="covered",
                                   rate=1.0, reviewer_model="m", answered_by={"m": 1}).model_dump(),
        "findings": findings, "stored": True, "degraded": "",
        "second_pass": {"outcome": "performed", "dropped_by_model": 0, "dropped_mechanically": 0},
    }}


class _Gateway:
    """Dispatches one review, answers the register's reads, and fails on any write."""

    def __init__(self, findings: list[dict[str, Any]], *, listing_fails: bool = False,
                 search_hangs: bool = False) -> None:
        self.findings = findings
        self.listing_fails = listing_fails
        self.search_hangs = search_hangs
        self.queries: list[str] = []
        self.listings = 0

    async def get_project(self, project_id: str) -> dict[str, Any]:
        return {"id": project_id, "repositories": [{"id": "repo", "name": "repo", "canonical_url": ""}]}

    async def resolve_review_bases(self, _pid: str, _repo: str, *, wanted: list[str]) -> dict[str, Any]:
        return {"resolvable": list(wanted), "unreadable_reason": "", "unresolved_reason": "",
                "unaddressable_reason": "", "deepened": False}

    async def run_review(self, *_a: object, **_kw: object) -> dict[str, Any]:
        return {"run_id": "r1", "unavailable_reason": ""}

    async def review_supplied_diff(self, *_a: object, **_kw: object) -> dict[str, Any]:
        return {"run_id": "r1", "unavailable_reason": ""}

    async def get_review_run(self, _pid: str, _run: str) -> dict[str, Any]:
        return _completed(self.findings)

    async def get_session_branch(self, _pid: str, **_kw: object) -> dict[str, Any]:
        return {"branch": "stable", "source": "tree"}

    async def defect_register(self, _pid: str, *, line: object, rows: bool) -> dict[str, Any]:
        assert rows, "the open defects are looked up among the register's rows"
        self.listings += 1
        if self.listing_fails:
            request = httpx.Request("GET", "http://gateway/defects")
            raise httpx.HTTPStatusError("boom", request=request, response=httpx.Response(503, request=request))
        return {"counts": defect_tags.register_counts(e["tags"] for e in _LISTING), "rows": _LISTING}

    async def find_similar_knowledge(self, _pid: str, query: str, **_kw: object) -> dict[str, Any]:
        """Near by WORDS: the open defect for refunds, the closed one for rounding, nothing otherwise."""
        self.queries.append(query)
        if self.search_hangs:
            await asyncio.sleep(10)
        hits = []
        if "refund" in query.lower():
            hits.append(_OPEN)
        if "round" in query.lower():
            hits.append(_CLOSED)
        return {"results": [{"fqn": f, "score": 0.9} for f in hits]}

    async def get_component_vocabulary(self, _pid: str) -> dict[str, Any]:
        return {"analysed": True, "groups": ["billing-core"], "path_segments": ["services"],
                "components": ["billing-core", "services"]}

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 — any other call is a write the review must not make
        raise AssertionError(f"the review called {name} — it must write nothing")


Wire = Callable[[_Gateway], None]


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Wire:
    def install(gateway: _Gateway) -> None:
        monkeypatch.setattr(local_review, "get_client", lambda: gateway)

        async def _project(_name: str) -> str:
            return "p"

        async def _line(*_a: object, **_kw: object) -> LineUnderReview:
            return LineUnderReview(branch="stable")

        monkeypatch.setattr(local_review, "resolve_project", _project)
        monkeypatch.setattr(local_review, "review_branch", _line)
        monkeypatch.setattr(local_review, "review_poll_ceiling_seconds", lambda *_a, **_kw: 0.05)

    return install


async def _local() -> str:
    return await asyncio.wait_for(local_review.review_local_changes(
        project="p", base_sha="abc123", patch=_PATCH, numstat=_NUMSTAT), timeout=5)


async def _supplied() -> str:
    return await asyncio.wait_for(local_review.review_supplied_diff(project="p", patch=_PATCH), timeout=5)


class TestAFindingMeetsTheRegister:
    async def test_a_finding_like_an_open_defect_names_it_and_files_nothing(self, wired: Wire) -> None:
        gateway = _Gateway([_finding("Refunds vanish from the total", "The new sum skips refund rows.")])
        wired(gateway)
        out = await _local()
        assert "1a2b3c4d" in out, out
        assert "update_defect" in out, out
        assert "create_defect(" not in out, "a finding the register holds must not be offered as a new defect"
        assert any("Refunds vanish" in q and "skips refund rows" in q for q in gateway.queries), gateway.queries

    async def test_a_finding_on_clean_ground_is_offered_create_defect_with_the_register_s_tags(
        self, wired: Wire,
    ) -> None:
        gateway = _Gateway([_finding("Overdraft is never flagged", "The limit check was removed.", "critical")])
        wired(gateway)
        out = await _local()
        assert "create_defect(" in out, out
        assert 'component="billing-core"' in out, "the deepest directory that is an architecture group"
        assert 'severity="blocker"' in out, "critical becomes the register's blocker"
        assert f'affected_patterns=["{_PATH}"]' in out, out
        assert "1a2b3c4d" not in out

    async def test_a_closed_defect_the_search_returns_is_not_called_open(self, wired: Wire) -> None:
        gateway = _Gateway([_finding("Half cents round down", "Rounding truncates.", "medium")])
        wired(gateway)
        out = await _local()
        assert "9f8e7d6c" not in out, "only the reader's listing says what is open"
        assert "create_defect(" in out and 'severity="major"' in out, out

    async def test_the_supplied_diff_road_checks_too(self, wired: Wire) -> None:
        gateway = _Gateway([_finding("Refunds vanish from the total", "The new sum skips refund rows.")])
        wired(gateway)
        out = await _supplied()
        assert "1a2b3c4d" in out, out

    async def test_the_register_is_read_once_for_every_finding(self, wired: Wire) -> None:
        gateway = _Gateway([
            _finding("Refunds vanish from the total", "The new sum skips refund rows."),
            _finding("Overdraft is never flagged", "The limit check was removed."),
        ])
        wired(gateway)
        await _local()
        assert gateway.listings == 1
        assert len(gateway.queries) == 2


class TestTheCheckNeverInventsAnAnswer:
    async def test_no_finding_asks_nothing(self, wired: Wire) -> None:
        gateway = _Gateway([])
        wired(gateway)
        out = await _local()
        assert gateway.listings == 0 and not gateway.queries
        assert "defect register" not in out.lower()

    async def test_a_register_that_could_not_be_read_is_said_and_the_findings_stay(self, wired: Wire) -> None:
        gateway = _Gateway([_finding("Overdraft is never flagged", "The limit check was removed.")], listing_fails=True)
        wired(gateway)
        out = await _local()
        assert "Overdraft is never flagged" in out
        assert "NOT CHECKED" in out and "503" in out, out
        assert "create_defect(" not in out, "an unread register cannot say there is no such defect"

    async def test_a_check_out_of_time_is_said(self, wired: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(review_defects, "REGISTER_CHECK_SECONDS", 0.05)
        gateway = _Gateway([_finding("Overdraft is never flagged", "The limit check was removed.")], search_hangs=True)
        wired(gateway)
        out = await _local()
        assert "NOT CHECKED" in out and "time" in out, out
        assert "create_defect(" not in out


def test_the_check_fits_inside_the_margin_the_poll_keeps_for_its_answer() -> None:
    """The poll stops `MCP_COLLECT_MARGIN_SECONDS` before the proxy cuts the call, so the answer is sent in the tool's
    own words; the register check runs after the poll and must end well inside that margin, or the review is lost."""
    assert review_defects.REGISTER_CHECK_SECONDS * 2 <= MCP_COLLECT_MARGIN_SECONDS
