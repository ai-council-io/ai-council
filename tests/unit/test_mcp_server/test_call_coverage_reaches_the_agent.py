"""What a missing call edge means reaches the agent's page, through every hop (ADR-158, part B).

The chain is run as it runs in production, with only the store faked: graph-service's domain
function produces the answer, the gateway's `response_model` filters it (a key it does not declare
is dropped with no error), and the MCP formatter renders it. The assertion is on the TEXT the agent
reads — a key that crosses two hops and dies at the renderer is the failure this project has
measured more than once. The sentence expected on the page is the shared producer's own
(`call_coverage`), not a literal: a literal went stale the day Kotlin gained its resolver.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.call_coverage import call_coverage
from api_gateway.schemas.graph import GraphDataResponse
from api_gateway.schemas.usages import UsagesResponse
from graph_service.domain.call_coverage import LANGUAGES_OF_CYPHER, PROJECT_WRITTEN_CYPHER, WRITTEN_CYPHER
from graph_service.domain.graph_view import get_project_graph
from graph_service.domain.paths import find_path
from graph_service.domain.search import USAGES_CYPHER, find_usages
from mcp_server.tools.formatters import format_graph, format_path, format_usages
from mcp_server.xml_text import xml_text

_JAVA = "p1::java_function/app.A.a"
_KOTLIN = "p1::kotlin_function/app.B.b"
_LANGUAGE = {_JAVA: "java", _KOTLIN: "kotlin"}
#: What the stored functions say about the analysis that wrote them: (language, stamp, functions).
#: The Kotlin functions were written by an analysis that built no call edges for Kotlin.
_WRITTEN = (("java", "exact", 2), ("kotlin", "not_built", 1))


class _Repo:
    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == USAGES_CYPHER:
            return [{"usages": [], "total": 0, "hidden_test_usages": 0}]
        if cypher == LANGUAGES_OF_CYPHER:
            return [{"language": _LANGUAGE[f]} for f in params["fqns"] if f in _LANGUAGE]
        if cypher in (WRITTEN_CYPHER, PROJECT_WRITTEN_CYPHER):
            wanted = params.get("languages")
            return [{"language": lang, "stamp": stamp, "functions": n} for lang, stamp, n in _WRITTEN
                    if wanted is None or lang in wanted]
        if "LIMIT 1" in cypher and "type(r)" not in cypher:
            fqn = params.get("fqn", "")
            return [{"fqn": fqn, "a_fqn": fqn, "a_name": fqn, "a_type": "Function"}] if fqn in _LANGUAGE else []
        return []


def _names_every_language(page: str, languages: dict[str, str]) -> None:
    for language, coverage in languages.items():
        assert f'language="{language}"' in page
        assert f'calls="{coverage}"' in page
    assert "<call_coverage>" in page
    for told in call_coverage(languages, [row for row in _WRITTEN if row[0] in languages]):
        assert xml_text(told["note"]) in page, f"the {told['language']} sentence did not reach the page"


class TestTheAgentReadsIt:
    @pytest.mark.asyncio
    async def test_the_dependency_graph_at_function_level(self) -> None:
        produced = await get_project_graph(_Repo(), project_id="p1", level="function")  # type: ignore[arg-type]
        over_rest = GraphDataResponse.model_validate(produced).model_dump()

        page = format_graph(over_rest, level="function")

        _names_every_language(page, {"java": "exact", "kotlin": "not_built"})
        assert "does not mean there is no call" in page
        assert "built no call edges" in page

    @pytest.mark.asyncio
    async def test_find_usages(self) -> None:
        produced = await find_usages(_Repo(), "p1", _KOTLIN)  # type: ignore[arg-type]
        over_rest = UsagesResponse.model_validate(produced).model_dump()

        page = format_usages(over_rest)

        _names_every_language(page, {"kotlin": "not_built"})

    @pytest.mark.asyncio
    async def test_find_path_when_there_is_none(self) -> None:
        produced = await find_path(_Repo(), "p1", _JAVA, _KOTLIN)  # type: ignore[arg-type]

        page = format_path(produced)  # the route has no response_model: the dict crosses whole

        assert 'found="false"' in page
        _names_every_language(page, {"java": "exact", "kotlin": "not_built"})


@pytest.mark.asyncio
async def test_a_level_that_reads_no_calls_says_nothing_about_them() -> None:
    """Control: the package view reads DEPENDS_ON only; a coverage block there would be noise, and
    `level="package"` already says calls were not asked about."""
    produced = await get_project_graph(_Repo(), project_id="p1", level="package")  # type: ignore[arg-type]

    page = format_graph(GraphDataResponse.model_validate(produced).model_dump(), level="package")

    assert "call_coverage" not in page
