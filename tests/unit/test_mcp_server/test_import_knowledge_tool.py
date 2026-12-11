"""Tests for the import_project_knowledge MCP tool (T12.2.d; dispatched since ADR-215).

Pins:
  * resolve_project is called with the user-supplied identifier;
  * the gateway client receives the bundle as UTF-8 bytes (not str);
  * the import is started, then READ BACK until it stops running — the tool never waits on the POST;
  * every field of the import's result reaches the agent, derived from the proto, not listed here;
  * a run still going at the ceiling, a run with no record, and a failed run each say what to do next.
"""
from __future__ import annotations

from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.rag.v1 import ImportProjectKnowledgeResult

_SAMPLE_BUNDLE_TEXT = '{"format_version":"1.3","conventions":[]}\n'


def _distinct_result() -> dict[str, Any]:
    """The JSON the gateway renders for a result, every field a value of its own."""
    out: dict[str, Any] = {}
    for i, f in enumerate(fields(ImportProjectKnowledgeResult), start=1):
        if f.name == "repository_renames":
            out[f.name] = {"keycloak": "keycloak-bench"}
        elif f.name == "unmapped_repositories":
            out[f.name] = ["docs"]
        elif f.name == "repositories_named":
            out[f.name] = True
        else:
            out[f.name] = 100 + i
    return out


def _run(state: str, **extra: Any) -> dict[str, Any]:
    return {
        "run_id": "run-1", "state": state, "kind": "import", "phase": "importing",
        "entries_done": 4, "entries_total": 10, "result": None, "copy": None,
        "failure_reason": "", **extra,
    }


async def _call(started: dict[str, Any], reads: list[dict[str, Any]]) -> tuple[str, MagicMock]:
    from mcp_server.tools.import_knowledge import import_project_knowledge

    client = MagicMock()
    client.import_project_knowledge = AsyncMock(return_value=started)
    client.get_knowledge_import_run = AsyncMock(side_effect=reads)
    with (
        patch("mcp_server.tools.import_knowledge.resolve_project", new=AsyncMock(return_value="proj-uuid-1")),
        patch("mcp_server.tools.import_knowledge.get_client", return_value=client),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        text = await import_project_knowledge(project="ai-council", bundle=_SAMPLE_BUNDLE_TEXT)
    return text, client


@pytest.mark.asyncio
async def test_the_import_is_started_then_read_back_until_it_is_done() -> None:
    result = _distinct_result()
    text, client = await _call(
        _run("RUNNING"), [_run("RUNNING"), _run("COMPLETED", entries_done=10, phase="done", result=result)],
    )
    call = client.import_project_knowledge.await_args
    assert call.args == ("proj-uuid-1", _SAMPLE_BUNDLE_TEXT.encode("utf-8"))
    assert client.get_knowledge_import_run.await_count == 2
    assert client.get_knowledge_import_run.await_args.args == ("proj-uuid-1", "run-1")
    assert text.startswith('<import_run state="COMPLETED" run_id="run-1" entries="10/10" phase="done">')


@pytest.mark.asyncio
async def test_every_field_of_the_result_reaches_the_agent() -> None:
    result = _distinct_result()
    text, _ = await _call(_run("RUNNING"), [_run("COMPLETED", result=result)])
    for f in fields(ImportProjectKnowledgeResult):
        assert f"{f.name}=" in text, f"{f.name} is not rendered"
    assert "repository_renames=keycloak->keycloak-bench" in text
    assert "unmapped_repositories=docs" in text
    assert "repositories_named=true" in text
    assert f"imported_conventions={result['imported_conventions']}" in text


@pytest.mark.asyncio
async def test_a_field_the_table_does_not_name_is_still_printed() -> None:
    result = {**_distinct_result(), "brand_new_counter": 7}
    text, _ = await _call(_run("RUNNING"), [_run("COMPLETED", result=result)])
    assert "brand_new_counter=7" in text


@pytest.mark.asyncio
async def test_a_run_still_going_at_the_ceiling_says_to_call_again_with_the_same_bundle() -> None:
    with patch("mcp_server.tools.import_knowledge.mcp_collect_ceiling_seconds", return_value=0.0):
        text, client = await _call(_run("RUNNING"), [_run("RUNNING")])
    assert client.get_knowledge_import_run.await_count == 1
    assert 'state="RUNNING"' in text
    assert 'entries="4/10"' in text
    assert "SAME bundle" in text


@pytest.mark.asyncio
async def test_a_run_with_no_record_says_how_to_finish() -> None:
    text, _ = await _call(_run("RUNNING"), [{"run_id": "", "state": "UNKNOWN"}])
    assert 'state="UNKNOWN"' in text
    assert "NO RECORD" in text


@pytest.mark.asyncio
async def test_a_failed_run_names_its_cause() -> None:
    text, _ = await _call(
        _run("RUNNING"),
        [_run("FAILED", failure_reason="the knowledge import did not complete: graph down")],
    )
    assert 'state="FAILED"' in text
    assert "cause: the knowledge import did not complete: graph down" in text


@pytest.mark.asyncio
async def test_unicode_bundle_encoded_as_utf8() -> None:
    """A bundle with multibyte characters must reach the gateway as its UTF-8 bytes."""
    from mcp_server.tools.import_knowledge import import_project_knowledge

    unicode_bundle = '{"title":"Конвенция — 日本語"}'
    client = MagicMock()
    client.import_project_knowledge = AsyncMock(return_value=_run("COMPLETED", result=_distinct_result()))
    client.get_knowledge_import_run = AsyncMock()
    with (
        patch("mcp_server.tools.import_knowledge.resolve_project", new=AsyncMock(return_value="p")),
        patch("mcp_server.tools.import_knowledge.get_client", return_value=client),
    ):
        await import_project_knowledge(project="x", bundle=unicode_bundle)
    assert client.import_project_knowledge.await_args.args[1] == unicode_bundle.encode("utf-8")
    # Already COMPLETED in the start's own answer: nothing to read back.
    client.get_knowledge_import_run.assert_not_awaited()
