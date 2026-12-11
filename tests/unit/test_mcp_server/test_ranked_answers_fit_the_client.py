"""Two ranked answers whose declared bound did not hold: riskiest targets and similar code.

Found 2026-09-23 when `test_no_formatter_outgrows_the_client.py` stopped building its payload from
a hand-written list of section names and started deriving it from what each formatter reads. Both
tools carried a `Response size:` line that the AF-107 gate accepted as their bound, and both lines
were wrong about the data:

* `get_riskiest_problems` — "a problem row carries no free text". Each row prints the problem's
  `message` (a SonarQube message, a smell description), and graph-service sends up to 8 problems
  for each of up to 100 target files.
* `find_similar_implementations` — "each snippet clipped to 400 characters". True, and silent about
  the pattern names each result carries and the knowledge blocks printed beside the results.

A declared bound is a claim; these tests execute the renderer on the worst input the producer can
send and assert the answer still fits, with a control that a small answer is rendered whole (an
empty page is under any budget — the AF-107 trap). The payloads come from the producers' own
contracts, not from belief: the riskiest one is PRODUCED by graph-service's domain function over
rows shaped as its Cypher returns them, and the similar one is validated through the gateway
schema that is the last hop before the MCP client.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

from api_gateway.schemas.enforcement import FindSimilarResponse
from graph_service.domain.quality import GET_RISKIEST_PROBLEMS_CYPHER, get_riskiest_problems
from mcp_server.telemetry.fingerprints import result_extractor_for
from mcp_server.tools.enforcement import _fmt_similar
from mcp_server.tools.formatters import format_riskiest_problems
from mcp_server.tools.response_budget import (
    RESPONSE_TOKEN_BUDGET,
    SEARCH_RESPONSE_BUDGET_CHARS,
    estimate_tokens,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

# ---------------------------------------------------------------------------
# get_riskiest_problems — the payload is produced by graph-service itself
# ---------------------------------------------------------------------------

#: A real SonarQube message, of the length its rules print.
_SONAR = "Refactor this function to reduce its Cognitive Complexity from 31 to the 15 allowed."


def _row(rank: int, problems: int, path: str, message: str = _SONAR) -> dict[str, Any]:
    """One row of GET_RISKIEST_PROBLEMS_CYPHER, keyed exactly as its RETURN clause names them."""
    return {
        "file": path,
        "package": f"p::python_package/core.module_{rank}",
        "blast": 40,
        "problem_count": problems,
        "crit": 0, "high": problems, "medium": 0, "low": 0,
        "problems": [
            {
                "kind": "python:S3776", "origin": "base", "origin_scope": "p",
                "source": "sonarqube", "severity": "high", "message": message,
                "line": 10 + j, "rule": "python:S3776",
            }
            for j in range(problems)
        ],
        "risk_score": 10_000 - rank,
    }


class _Neo4j:
    """Answers the riskiest query with prepared rows, honouring its LIMIT as Neo4j would."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        assert cypher == GET_RISKIEST_PROBLEMS_CYPHER
        return self.rows[: params["limit"]]


def _repo(rows: list[dict[str, Any]]) -> Neo4jRepository:
    """The domain function asks the repository for exactly one thing — `query` — and gets rows."""
    return cast("Neo4jRepository", _Neo4j(rows))


def _short_path(rank: int) -> str:
    return f"services/core/src/core/module_{rank}/handler.py"


def _same_message(_rank: int) -> str:
    return _SONAR


def _second_target_cannot_fit(rank: int) -> str:
    """Every row of target 2 is larger than the whole page; every other row is short.

    The input on which "keep filling after a cut" answers wrongly: target 2 loses all its rows,
    and target 3's short rows would still fit in what is left. Measured 2026-09-23 — rows that
    merely alternate long and short let that mutation pass, because what a cut leaves over is
    not guaranteed to hold the next short row.
    """
    return "x" * (SEARCH_RESPONSE_BUDGET_CHARS * 2) if rank == 2 else "Unused import."


def _riskiest(
    targets: int, problems: int, path=_short_path, message=_same_message,
) -> dict[str, Any]:
    rows = [_row(rank, problems, path(rank), message(rank)) for rank in range(1, targets + 1)]
    return asyncio.run(get_riskiest_problems(_repo(rows), "p", limit=targets))


def _targets(out: str) -> list[tuple[int, bool, bool]]:
    """(rank, carries problem rows, lost rows to the budget) for every target on the page."""
    found = []
    for match in re.finditer(r'  <target rank="(\d+)"([^>]*?)(/?)>', out):
        found.append((int(match.group(1)), match.group(3) != "/", "budget_omitted" in match.group(2)))
    return found


class TestTheRiskiestPayloadIsTheProducers:
    def test_the_rows_carry_only_what_the_query_returns(self) -> None:
        returned = GET_RISKIEST_PROBLEMS_CYPHER.split("RETURN", 1)[1]
        for key in _row(1, 1, "a.py"):
            assert re.search(rf"\b{key}\b", returned), f"the query returns no `{key}`"

    def test_the_producer_sends_at_most_eight_problems_and_a_hundred_targets(self) -> None:
        assert "[..8] AS problems" in GET_RISKIEST_PROBLEMS_CYPHER
        assert _riskiest(targets=3, problems=1)["limit"] == 3
        capped = asyncio.run(get_riskiest_problems(_repo([]), "p", limit=10_000))
        assert capped["limit"] == 100


class TestRiskiestTargets:
    def test_the_producers_worst_case_fits(self) -> None:
        out = format_riskiest_problems(_riskiest(targets=100, problems=8))
        assert len(out) <= SEARCH_RESPONSE_BUDGET_CHARS + 2_000, len(out)
        assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET

    def test_every_target_is_named_riskiest_first(self) -> None:
        """The ranking IS the answer; the problems are its detail."""
        out = format_riskiest_problems(_riskiest(targets=100, problems=8))
        assert [rank for rank, _, _ in _targets(out)] == list(range(1, 101))
        assert '<riskiest_targets total="100" ranked_by=' in out, (
            "every target fitted, so the page must not claim targets were cut"
        )

    def test_the_detail_goes_to_the_riskiest_targets(self) -> None:
        out = format_riskiest_problems(_riskiest(targets=100, problems=8))
        targets = _targets(out)
        with_rows = [has_rows for _, has_rows, _ in targets]
        assert with_rows[0], "the riskiest target lost its problems"
        first_empty = with_rows.index(False)
        assert not any(with_rows[first_empty:]), (
            "problems were shown for a target ranked below one that had none — detail must be a "
            "prefix of the ranking"
        )
        assert out.count("<problem ") >= 8, "the riskiest target's rows were not all kept"
        assert all(cut for _, has_rows, cut in targets if not has_rows), (
            "a target without rows must say they were cut, or it reads as a clean file"
        )
        assert "<note>" in out

    def test_detail_stops_at_the_first_target_that_lost_rows(self) -> None:
        """Rows a lower target could still fit are not shown once a riskier target was cut."""
        out = format_riskiest_problems(
            _riskiest(targets=10, problems=8, message=_second_target_cannot_fit),
        )
        targets = _targets(out)
        assert targets[0][1], "the riskiest target's short rows fit and must be shown"
        assert not targets[1][1] and targets[1][2], "target 2 cannot fit a row and must say so"
        assert not any(has_rows for _, has_rows, _ in targets[2:]), (
            "a target below one that lost its rows was given rows — detail is no longer a prefix "
            "of the ranking"
        )

    def test_when_even_the_names_do_not_fit_the_tail_is_dropped_and_counted(self) -> None:
        def long_path(rank: int) -> str:
            return "services/src/main/java/org/keycloak/" + "deep/" * 40 + f"Target{rank}.java"

        out = format_riskiest_problems(_riskiest(targets=100, problems=8, path=long_path))
        head = re.search(r'<riskiest_targets total="100" shown="(\d+)" budget_omitted="(\d+)"', out)
        assert head, "targets were cut and the page does not say how many"
        shown, omitted = int(head.group(1)), int(head.group(2))
        assert shown + omitted == 100
        assert [rank for rank, _, _ in _targets(out)] == list(range(1, shown + 1))
        assert len(out) <= SEARCH_RESPONSE_BUDGET_CHARS + 2_000, len(out)

    def test_a_small_answer_is_rendered_whole(self) -> None:
        """The control: nothing is cut when everything fits."""
        out = format_riskiest_problems(_riskiest(targets=3, problems=2))
        assert "budget_omitted" not in out
        assert "<note>" not in out
        assert out.count("<target ") == 3
        assert out.count("<problem ") == 6


# ---------------------------------------------------------------------------
# find_similar_implementations — the payload passes the gateway's schema
# ---------------------------------------------------------------------------

#: Pattern TYPE names: `_enrich_with_patterns` in rag-service collects the distinct `type` of the
#: :DetectedPattern nodes a result implements, never their FQNs.
_PATTERN_TYPES = ["repository", "factory", "strategy", "adapter", "facade", "observer"]


def _similar(results: int, patterns: int, knowledge: int, matched: int) -> dict[str, Any]:
    return {
        "total_searched": results + matched,
        "results": [
            {
                "fqn": f"p::python_class/pkg.module_{i}.Handler{i}",
                "name": f"Handler{i}",
                "node_type": "Class",
                "file_path": f"services/x/src/module_{i}/handler.py",
                "start_line": 10,
                "score": round(0.95 - i / 1000, 3),
                # rag-service clips a snippet to 500 characters; the renderer prints 400 of them.
                "snippet": ("def handle(self, request):\n    return self.dispatch(request)\n" * 10)[:500],
                "patterns": _PATTERN_TYPES[:patterns],
                "knowledge": [
                    {
                        "fqn": f"p::knowledge/decision/{i:04d}{k:028d}", "type": "decision",
                        "title": f"Decision {i}.{k}: why handlers dispatch through one registry "
                                 f"instead of a chain of conditionals",
                        # rag-service clips linked knowledge to 200 characters.
                        "content": ("Handlers register themselves at import time. " * 8)[:200],
                        "created_at": "2026-09-01T00:00:00Z",
                    }
                    for k in range(knowledge)
                ],
            }
            for i in range(results)
        ],
        "matched_knowledge": [
            {
                "fqn": f"p::knowledge/note/{k:032d}", "type": "note",
                "title": f"Written about this kind of code, entry {k}",
                "content": ("Body of a note about handlers. " * 10)[:200],
            }
            for k in range(matched)
        ],
    }


# `limit` reaches 50 and the description search takes half of it (`effective_limit // 2`).
_WORST = _similar(results=50, patterns=6, knowledge=12, matched=25)


class TestTheSimilarPayloadPassesTheGateway:
    def test_every_key_the_fixture_feeds_is_declared_at_the_last_hop(self) -> None:
        """A key the gateway schema does not declare never reaches the renderer (pydantic drops it)."""
        passed = FindSimilarResponse.model_validate(_WORST).model_dump()
        for i, result in enumerate(_WORST["results"]):
            for key, value in result.items():
                if key == "knowledge":
                    for k, entry in enumerate(value):
                        for field, text in entry.items():
                            assert passed["results"][i]["knowledge"][k][field] == text, field
                else:
                    assert passed["results"][i][key] == value, key
        for k, entry in enumerate(_WORST["matched_knowledge"]):
            for field, text in entry.items():
                assert passed["matched_knowledge"][k][field] == text, field


class TestSimilarImplementations:
    def test_the_worst_case_fits(self) -> None:
        out = _fmt_similar(_WORST)
        assert len(out) <= SEARCH_RESPONSE_BUDGET_CHARS + 2_000, len(out)
        assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET

    def test_every_section_survives_and_the_cut_is_named(self) -> None:
        out = _fmt_similar(_WORST)
        assert "<result " in out
        assert "<shared_knowledge " in out
        assert "<knowledge_about_this_description " in out
        head = re.search(r'<similar_implementations [^>]*total="50" shown="(\d+)" budget_omitted="(\d+)"', out)
        assert head, "results were cut and the page does not say how many"
        assert int(head.group(1)) + int(head.group(2)) == 50
        assert out.count("<result ") == int(head.group(1))

    def test_the_best_results_are_the_ones_kept(self) -> None:
        out = _fmt_similar(_WORST)
        shown = re.findall(r'<result fqn="[^"]*Handler(\d+)"', out)
        assert [int(i) for i in shown] == list(range(len(shown))), (
            "results are ranked by score; the page must keep a prefix of that ranking"
        )

    def test_linked_knowledge_belongs_to_a_result_on_the_page(self) -> None:
        """An entry linked only to a result that did not fit is a body with nothing to belong to.

        Judged by the COUNT as well as by the rows: the rows kept first belong to the first results
        whichever way the block is built, so only `count` tells "the shown results link N entries"
        from "the search's results link N entries".
        """
        out = _fmt_similar(_WORST)
        refs = re.findall(r"<knowledge_refs>(.*?)</knowledge_refs>", out)
        referenced = {title for line in refs for title in line.split("; ")}
        linked = re.findall(r'<knowledge title="([^"]*)"[^>]*match="linked"', out)
        assert linked, "no linked entry survived"
        assert all(title in referenced for title in linked)
        count = re.search(r'<shared_knowledge count="(\d+)"', out)
        assert count and int(count.group(1)) == len(referenced), (
            "the linked block counts entries of results that are not on the page"
        )

    def test_telemetry_counts_what_the_search_found_not_what_fitted(self) -> None:
        """The "found nothing" column reads `entries`; a page cut by size must not shrink it."""
        out = _fmt_similar(_WORST)
        assert out.count("<result ") < 50
        assert result_extractor_for("find_similar_implementations")(out)["entries"] == 50

    def test_a_small_answer_is_rendered_whole(self) -> None:
        out = _fmt_similar(_similar(results=2, patterns=2, knowledge=1, matched=1))
        assert "budget_omitted" not in out
        assert out.count("<result ") == 2
        assert out.count("<pattern>") == 4
        assert result_extractor_for("find_similar_implementations")(out)["entries"] == 2
