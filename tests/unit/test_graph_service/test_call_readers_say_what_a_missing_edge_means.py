"""Every reader of CALLS says, beside its answer, what a missing call edge means (ADR-158, part B).

Measured on Keycloak, 2026-09-23: CALLS held 10 edges for 73 818 Java methods, and the ego graph of a
method, `find_usages` and `find_path` answered empty and successfully — an absence that reads as
"this code calls nothing". Call edges now exist for some languages and not others, and even an
exact resolver leaves calls without an edge, so each reader names, per language it shows, whether
its calls are exact, heuristic or not built at all (`ai_council_shared.call_coverage`).

Which languages: the ones the reader SHOWS — the centre and the nodes of an ego graph, the target
of `find_usages`, both ends of `find_path`. The whole-project view reads the languages of the
project's functions instead: a language whose analysis builds no call edges contributes no node
to that view at all, so the view's own nodes would omit exactly the language that needs the note.

Which verdict: what the project's stored functions of that language say about themselves — the
`call_coverage` stamp the analysis wrote on each — never what today's analysis would build. The
same day, on a stand rebuilt with the Java resolver, the ego graph of a Keycloak method declared
"java: exact" beside zero edges: its graph had been written by the analysis before.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.call_coverage import CALL_COVERAGE_PROPERTY
from graph_service.domain.call_coverage import LANGUAGES_OF_CYPHER, PROJECT_WRITTEN_CYPHER, WRITTEN_CYPHER
from graph_service.domain.graph_view import get_project_graph
from graph_service.domain.paths import find_path
from graph_service.domain.search import USAGES_CYPHER, find_usages

_JAVA = "p1::java_function/app.A.a"
_JAVA_B = "p1::java_function/app.A.b"
_KOTLIN = "p1::kotlin_function/app.B.b"
_LANGUAGE = {_JAVA: "java", _JAVA_B: "java", _KOTLIN: "kotlin"}


#: What a project's stored functions say about themselves: (language, stamp, functions).
_Written = tuple[tuple[str, str | None, int], ...]
_STAMPED: _Written = (("java", "exact", 2), ("kotlin", "not_built", 1))


class _Repo:
    """Answers the readers' queries from a tiny fixed graph; records what was asked."""

    def __init__(self, *, edges: list[tuple[str, str]], written: _Written = _STAMPED) -> None:
        self._edges = edges
        self._written = written
        self.asked: list[str] = []
        self.languages_asked: list[list[str]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.asked.append(cypher)
        if cypher == LANGUAGES_OF_CYPHER:
            return [{"language": _LANGUAGE[fqn]} for fqn in dict.fromkeys(params["fqns"]) if fqn in _LANGUAGE]
        if cypher == WRITTEN_CYPHER:
            self.languages_asked.append(list(params["languages"]))
            return [{"language": lang, "stamp": stamp, "functions": n}
                    for lang, stamp, n in self._written if lang in params["languages"]]
        if cypher == PROJECT_WRITTEN_CYPHER:
            return [{"language": lang, "stamp": stamp, "functions": n} for lang, stamp, n in self._written]
        if cypher == USAGES_CYPHER:
            return [{"usages": [], "total": 0, "hidden_test_usages": 0}]
        if "shortestPath" in cypher:
            src, dst = params["src"], params["dst"]
            return [{"nodes": [{"fqn": src, "labels": ["Function"]}, {"fqn": dst, "labels": ["Function"]}],
                     "edges": [{"type": "CALLS", "source": src, "target": dst}], "length": 1}]
        if "type(r)" in cypher and "edge_type" not in cypher:
            return [
                {"a_fqn": a, "a_name": a, "a_type": "Function", "b_fqn": b, "b_name": b, "b_type": "Function",
                 "rel_type": "CALLS", "weight": 1}
                for a, b in self._edges
            ]
        if "fqn: $fqn" in cypher and "LIMIT 1" in cypher and "type(r)" not in cypher:
            fqn = params.get("fqn", "")
            return [{"a_fqn": fqn, "a_name": fqn, "a_type": "Function", "fqn": fqn}] if fqn in _LANGUAGE else []
        return []


def test_the_fake_rows_are_what_the_queries_project() -> None:
    """The fake answers by these three names; the queries must ask the store for exactly them, and
    read the stamp by the name the analysis writes it under."""
    for cypher in (WRITTEN_CYPHER, PROJECT_WRITTEN_CYPHER):
        assert "AS language" in cypher
        assert "AS stamp" in cypher
        assert "AS functions" in cypher
        assert f"f.{CALL_COVERAGE_PROPERTY} AS stamp" in cypher


def _told(answer: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c["language"], c["coverage"]) for c in answer["call_coverage"]]


class TestTheGraphViews:
    @pytest.mark.asyncio
    async def test_an_ego_graph_of_calls_names_its_languages(self) -> None:
        answer = await get_project_graph(
            _Repo(edges=[(_JAVA, _JAVA_B)]), project_id="p1", level="function", start_fqn=_JAVA,  # type: ignore[arg-type]
        )

        assert _told(answer) == [("java", "exact")]
        assert "does not mean" in answer["call_coverage"][0]["note"]

    @pytest.mark.asyncio
    async def test_a_lone_function_in_a_language_without_call_edges_says_so(self) -> None:
        answer = await get_project_graph(
            _Repo(edges=[]), project_id="p1", level="function", start_fqn=_KOTLIN,  # type: ignore[arg-type]
        )

        assert answer["edges"] == []
        assert _told(answer) == [("kotlin", "not_built")]

    @pytest.mark.asyncio
    async def test_the_whole_project_view_names_the_languages_that_drew_nothing(self) -> None:
        """Kotlin has functions and no call edges: the view shows no Kotlin node, and must still
        say that Kotlin's calls are not built."""
        answer = await get_project_graph(
            _Repo(edges=[(_JAVA, _JAVA_B)]), project_id="p1", level="function",  # type: ignore[arg-type]
        )

        assert {n["fqn"] for n in answer["nodes"]} == {_JAVA, _JAVA_B}
        assert _told(answer) == [("java", "exact"), ("kotlin", "not_built")]

    @pytest.mark.asyncio
    async def test_a_graph_written_before_the_resolver_is_not_told_its_calls_are_exact(self) -> None:
        """Keycloak on 2026-09-23: 71 878 Java functions written by the analysis before Java had call
        edges — no stamp on any — while today's analysis would build exact ones."""
        answer = await get_project_graph(
            _Repo(edges=[], written=(("java", None, 71878),)),  # type: ignore[arg-type]
            project_id="p1", level="function", start_fqn=_JAVA,
        )

        assert answer["edges"] == []
        assert _told(answer) == [("java", "not_built")]

    @pytest.mark.asyncio
    async def test_the_verdict_is_read_only_for_the_languages_shown(self) -> None:
        repo = _Repo(edges=[(_JAVA, _JAVA_B)])

        await get_project_graph(repo, project_id="p1", level="function", start_fqn=_JAVA)  # type: ignore[arg-type]

        assert repo.languages_asked == [["java"]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", ["package", "module"])
    async def test_a_level_that_reads_no_calls_declares_nothing_and_asks_nothing(self, level: str) -> None:
        repo = _Repo(edges=[])

        answer = await get_project_graph(repo, project_id="p1", level=level)  # type: ignore[arg-type]

        assert answer["call_coverage"] == []
        assert PROJECT_WRITTEN_CYPHER not in repo.asked
        assert WRITTEN_CYPHER not in repo.asked


class TestUsagesAndPaths:
    @pytest.mark.asyncio
    async def test_find_usages_names_the_targets_language(self) -> None:
        answer = await find_usages(_Repo(edges=[]), "p1", _KOTLIN)  # type: ignore[arg-type]

        assert answer["usages"] == []
        assert _told(answer) == [("kotlin", "not_built")]

    @pytest.mark.asyncio
    async def test_find_path_names_both_ends(self) -> None:
        answer = await find_path(_Repo(edges=[]), "p1", _JAVA, _KOTLIN)  # type: ignore[arg-type]

        assert _told(answer) == [("java", "exact"), ("kotlin", "not_built")]

    @pytest.mark.asyncio
    async def test_a_target_that_is_not_code_declares_nothing(self) -> None:
        answer = await find_usages(_Repo(edges=[]), "p1", "p1::table/owners")  # type: ignore[arg-type]

        assert answer["call_coverage"] == []
