"""A knowledge write the gateway's schema refuses reaches the agent as field, rule and size.

Measured 2026-10-21: 36 `update_knowledge` calls in 30 days ended as a text refusal, every one
carrying a `title`, and the gateway log shows the PUT answered 422 in ~13 ms without reaching
graph-service. `KnowledgeUpdate.title` is capped at 500 characters, and agents lengthen titles
when they amend an entry ("[ПОПРАВКА …]"); the two traced cases succeeded minutes later with
titles of 424 and 455. The refusal reached the model as `str()` of pydantic's error list — the
rule buried in a repr, the whole rejected title echoed back, and the length it would have to
cut to never stated.

The 422 body here is produced by FastAPI from the gateway's REAL request models, not typed in
this file, so a renderer that only understood a hand-made shape could not pass.
"""

from __future__ import annotations

import httpx
from api_gateway.schemas.knowledge import KnowledgeCreate, KnowledgeUpdate
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp_server.tools import knowledge_tool as kt

_TITLE = "Поправка к записи о доставке " + "т" * 490


def _gateway_422(method: str, body: dict) -> httpx.Response:
    """What api-gateway answers for this body, by FastAPI's own validation of the real model."""
    app = FastAPI()

    @app.put("/knowledge")
    def _update(payload: KnowledgeUpdate) -> dict:  # noqa: ARG001
        return {}

    @app.post("/knowledge")
    def _create(payload: KnowledgeCreate) -> dict:  # noqa: ARG001
        return {}

    answered = TestClient(app).request(method, "/knowledge", json=body)
    assert answered.status_code == 422, answered.text
    request = httpx.Request(method, "http://gateway/knowledge")
    return httpx.Response(422, request=request, json=answered.json())


def _report(response: httpx.Response) -> str:
    error = httpx.HTTPStatusError("422", request=response.request, response=response)
    return kt._rejection_report(error) or ""  # noqa: SLF001


def test_an_overlong_title_names_the_field_the_limit_and_what_was_sent() -> None:
    report = _report(_gateway_422("PUT", {"title": _TITLE}))

    assert "title" in report
    assert "500" in report, report
    assert f"sent {len(_TITLE)} characters" in report, report
    assert "Nothing was written" in report, report


def test_the_refused_value_is_not_echoed_back() -> None:
    """The title is the agent's own text; repeating 519 characters of it buries the rule."""
    report = _report(_gateway_422("PUT", {"title": _TITLE}))

    assert "т" * 50 not in report, report
    assert "string_too_long" not in report, "the reader gets the sentence, not pydantic's code"


def test_every_refused_field_is_named_not_only_the_first() -> None:
    report = _report(_gateway_422("PUT", {"title": _TITLE, "format": "html"}))

    assert "title" in report and "format" in report, report


def test_a_create_refused_the_same_way_reads_the_same() -> None:
    """`store_knowledge` meets the same cap on `KnowledgeCreate.title` through the same renderer."""
    report = _report(_gateway_422("POST", {"title": _TITLE, "content": "body"}))

    assert f"sent {len(_TITLE)} characters" in report, report


def test_a_sentence_refusal_is_still_passed_through_whole() -> None:
    """Control: a refusal the server phrased itself keeps its own words."""
    request = httpx.Request("PUT", "http://gateway/knowledge")
    response = httpx.Response(
        422, request=request, json={"detail": {"message": "Mermaid line 3: unknown arrow"}},
    )

    assert "Mermaid line 3: unknown arrow" in _report(response)
