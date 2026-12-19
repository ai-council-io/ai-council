"""Every key `find_usages` produces must survive the gateway hop, nested ones included.

`UsagesResponse` is a `response_model`, and a response model is a filter: a key graph-service returns
and the schema does not declare is dropped between the two services, with no error anywhere. The
answer grew `call_coverage` (ADR-158) — the one field that says "no caller listed" is not "nothing
calls it" where call edges are not built — so the expected keys are COMPUTED here by running the
producer, never listed by the person who might forget one.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.graph import CallCoverageItem
from api_gateway.schemas.usages import UsageItem, UsagesResponse
from graph_service.domain.call_coverage import LANGUAGES_OF_CYPHER, WRITTEN_CYPHER
from graph_service.domain.search import USAGES_CYPHER, find_usages

_TARGET = "p1::java_function/app.A.b"
_USAGE_ROW: dict[str, Any] = {
    "fqn": "p1::java_function/app.A.a", "name": "a", "node_type": "Function", "edge_type": "CALLS",
    "provenance": "EXTRACTED", "file_path": "src/A.java", "start_line": "3",
}


class _Repo:
    def __init__(self, *, usages: list[dict[str, Any]], language: str | None) -> None:
        self._usages = usages
        self._language = language

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == LANGUAGES_OF_CYPHER:
            return [{"language": self._language}] if self._language else []
        if cypher == WRITTEN_CYPHER:
            return [{"language": language, "stamp": None, "functions": 3} for language in params["languages"]]
        if cypher == USAGES_CYPHER:
            return [{"usages": self._usages, "total": len(self._usages), "hidden_test_usages": 0}]
        if "LIMIT 1" in cypher:
            return [{"fqn": params.get("fqn", _TARGET)}]
        return []


#: A call the arity could not pin to one overload is drawn to each candidate, and the edge says how many
#: (ADR-197). The graph stores the count as text, like every edge property.
_CANDIDATE_ROW: dict[str, Any] = {**_USAGE_ROW, "provenance": "INFERRED", "candidates": "2"}

_SCENARIOS = [
    ("callers found", [_USAGE_ROW], "java"),
    ("a call drawn to candidates", [_CANDIDATE_ROW], "java"),
    ("no caller, calls not built", [], "kotlin"),
    ("not code", [], None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "usages", "language"), _SCENARIOS, ids=[s[0] for s in _SCENARIOS])
async def test_every_key_the_producer_returns_is_declared(
    name: str, usages: list[dict[str, Any]], language: str | None,
) -> None:
    produced = await find_usages(_Repo(usages=usages, language=language), "p1", _TARGET)  # type: ignore[arg-type]

    assert set(produced) <= set(UsagesResponse.model_fields), (
        f"{name}: undeclared {sorted(set(produced) - set(UsagesResponse.model_fields))}"
    )
    for usage in produced["usages"]:
        assert set(usage) <= set(UsageItem.model_fields)
    for told in produced["call_coverage"]:
        assert set(told) <= set(CallCoverageItem.model_fields)
    assert UsagesResponse.model_validate(produced).model_dump()["call_coverage"] == produced["call_coverage"], (
        "the declared shape must carry the values through, not just the names"
    )


@pytest.mark.asyncio
async def test_the_declaration_reaches_the_response_for_a_language_without_call_edges() -> None:
    produced = await find_usages(_Repo(usages=[], language="kotlin"), "p1", _TARGET)  # type: ignore[arg-type]

    dumped = UsagesResponse.model_validate(produced).model_dump()
    assert dumped["usages"] == []
    assert [(c["language"], c["coverage"]) for c in dumped["call_coverage"]] == [("kotlin", "not_built")]


@pytest.mark.asyncio
async def test_a_candidate_call_reaches_the_reader_with_its_count() -> None:
    # The fixture row stands in for the store's answer, so the projection must ASK for the count.
    assert " AS candidates" in USAGES_CYPHER, "the usages query does not read r.candidates"

    produced = await find_usages(_Repo(usages=[_CANDIDATE_ROW], language="java"), "p1", _TARGET)  # type: ignore[arg-type]

    (usage,) = UsagesResponse.model_validate(produced).model_dump()["usages"]
    assert (usage["provenance"], usage["candidates"]) == ("INFERRED", 2)
    (exact,) = (await find_usages(_Repo(usages=[_USAGE_ROW], language="java"), "p1", _TARGET))["usages"]  # type: ignore[arg-type]
    assert exact.get("candidates") is None, "an exact call names one target: no count"
