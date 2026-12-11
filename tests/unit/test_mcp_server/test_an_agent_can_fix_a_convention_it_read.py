"""An agent fixes a convention through `update_convention`, over the body it read (ADR-148).

Until ADR-148 no MCP tool edited a convention: an agent whose rule bound nothing could only delete
it and create it again — losing its authorship and history — or ask a person. The tool is a thin
PUT over the gateway, with one thing the gateway alone cannot give it: the compare-and-set hash
is REQUIRED here, because an agent composes an edit over text it read minutes ago, and the tool's
answer is only honest if the edit was made over that text. `list_conventions` prints the hash.

What these tests do NOT cover: the merged-state judgement and the 409 itself, which graph-service
and the gateway own (`tests/unit/test_contracts/test_a_stale_convention_edit_is_refused_end_to_end.py`).
Here the gateway is a double; its refusals are fed in as the responses it really sends.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from ai_council_shared.convention_binding import BindingConditions
from api_gateway.schemas.conventions import ConventionResponse
from mcp_server.tools.conventions_tool import list_conventions, update_convention

FQN = "pid::convention/services-keep-their-own-store"
CONDITIONS = {"operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "services/.*"}]}
#: What FastMCP hands the tool after validating the argument against the shared model.
BINDING = BindingConditions.model_validate(CONDITIONS)


def _row(**fields: object) -> dict[str, object]:
    """A listing row built with the gateway's own schema — an undeclared field cannot be fed in."""
    return ConventionResponse(**fields).model_dump(mode="json")  # type: ignore[arg-type]


def _refusal(status: int, message: str) -> httpx.HTTPStatusError:
    """The shape `graph_json_write` answers with: ``{"detail": {"error", "message"}}``."""
    request = httpx.Request("PUT", f"http://gw/api/v1/projects/pid/conventions/{FQN}")
    response = httpx.Response(
        status, json={"detail": {"error": "x", "message": message}}, request=request,
    )
    return httpx.HTTPStatusError(message, request=request, response=response)


def _client(*, updated: dict[str, object] | None = None, error: Exception | None = None) -> AsyncMock:
    client = AsyncMock()
    if error is not None:
        client.update_convention = AsyncMock(side_effect=error)
    else:
        client.update_convention = AsyncMock(return_value=updated or {})
    return client


def _patched(client: AsyncMock):  # noqa: ANN202
    return (
        patch("mcp_server.tools.conventions_tool.resolve_project",
              new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


async def _update(client: AsyncMock, **kwargs: object) -> str:
    p1, p2 = _patched(client)
    with p1, p2:
        return await update_convention(convention_fqn=FQN, project="p", **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Refused before a single network call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_edit_without_the_hash_it_was_composed_over_is_refused() -> None:
    client = _client()
    out = await _update(client, expected_content_hash="  ", description="New wording.")
    assert out.startswith("<error>"), out
    assert "list_conventions" in out and "content_hash" in out, (
        "the refusal must say where the hash is read — otherwise the agent guesses one"
    )
    client.update_convention.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_edit_that_changes_nothing_is_refused() -> None:
    client = _client()
    out = await _update(client, expected_content_hash="h-read")
    assert out.startswith("<error>"), out
    client.update_convention.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_pairing_the_request_itself_contradicts_is_refused_before_the_call() -> None:
    # Knowable from the request alone — the same rule the gateway and graph-service apply.
    client = _client()
    out = await _update(
        client, expected_content_hash="h-read", scope="project", binding_conditions=BINDING,
    )
    assert out.startswith("<error>") and "binding_conditions" in out, out
    client.update_convention.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_globs_are_refused_before_the_call() -> None:
    client = _client()
    out = await _update(client, expected_content_hash="h-read", path_globs='{"not": "a list"}')
    assert out.startswith("<error>") and "path_globs" in out, out
    client.update_convention.assert_not_awaited()


# ---------------------------------------------------------------------------
# What reaches the gateway, and what comes back
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_only_what_was_named_is_sent_with_the_hash() -> None:
    client = _client(updated={
        "fqn": FQN, "scope": "path", "path_globs": ["services/*/src/**"],
        "content_hash": "h-after", "name": "Services keep their own store",
    })
    out = await _update(
        client, expected_content_hash="h-read", scope="path", path_globs=["services/*/src/**"],
    )

    client.update_convention.assert_awaited_once()
    project_id, fqn, body = client.update_convention.await_args.args
    assert (project_id, fqn) == ("pid", FQN)
    assert body == {
        "scope": "path", "path_globs": ["services/*/src/**"], "expected_content_hash": "h-read",
    }, "an unsent field must stay unsent — a partial update resets nothing it was not told to"
    root = ET.fromstring(out)
    assert root.tag == "convention_updated"
    assert root.get("content_hash") == "h-after", "the next edit needs the new hash"
    assert "including files that do not exist yet" in out


@pytest.mark.asyncio
async def test_an_empty_glob_list_is_sent_as_an_instruction_not_dropped() -> None:
    client = _client(updated={"fqn": FQN, "scope": "project", "content_hash": "h2"})
    await _update(client, expected_content_hash="h-read", scope="project", path_globs=[])
    _, _, body = client.update_convention.await_args.args
    assert body["path_globs"] == []


@pytest.mark.asyncio
async def test_an_entity_rule_that_binds_nothing_after_the_edit_is_said_so() -> None:
    client = _client(updated={
        "fqn": FQN, "scope": "entity", "bound_count": 0, "content_hash": "h2",
        "binding_conditions": CONDITIONS,
    })
    out = await _update(client, expected_content_hash="h-read", binding_conditions=BINDING)
    assert 'bound_count="0"' in out
    assert "matched 0 entities" in out
    assert "update_convention" in out, "the remedy for a dead pattern is now this tool"


@pytest.mark.asyncio
async def test_a_body_that_moved_since_it_was_read_is_answered_with_how_to_reread() -> None:
    sentence = "The convention changed since you read it — its body is now abc…, you sent h-read…."
    client = _client(error=_refusal(409, sentence))
    out = await _update(client, expected_content_hash="h-read", description="Mine.")
    assert out.startswith("<error>"), out
    assert "changed since you read it" in out
    assert "list_conventions" in out, "the agent must be told where to read the current body"


@pytest.mark.asyncio
async def test_a_missing_rule_is_named() -> None:
    client = _client(error=_refusal(404, f"Convention not found: {FQN}"))
    out = await _update(client, expected_content_hash="h-read", description="Mine.")
    assert out.startswith("<error>") and FQN in out, out


@pytest.mark.asyncio
async def test_a_merged_state_refusal_reaches_the_enforcement_layer_unchanged() -> None:
    """A 400 from graph-service is the contract sentence; the enforcement wrapper renders it."""
    client = _client(error=_refusal(400, "scope='path' needs at least one entry in path_globs"))
    with pytest.raises(httpx.HTTPStatusError):
        await _update(client, expected_content_hash="h-read", scope="path")


# ---------------------------------------------------------------------------
# list_conventions prints what an edit needs, and what is wrong with a stored rule
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_listing_carries_the_hash_and_the_contract_issue() -> None:
    issue = "binding_conditions apply to scope='entity' only — drop them, or set scope='entity'."
    rows = [
        _row(fqn="pid::convention/ok", name="Coherent rule", scope="project", content_hash="h-ok"),
        _row(fqn="pid::convention/bad", name="Off-contract rule", scope="project",
             content_hash="h-bad", contract_issue=issue),
    ]
    client = AsyncMock()
    client.get_conventions = AsyncMock(return_value={"conventions": rows, "total_bindings": 0})
    p1, p2 = _patched(client)
    with p1, p2:
        out = await list_conventions(project="p")

    root = ET.fromstring(out)
    by_name = {c.findtext("name"): c for c in root.findall("convention")}
    assert by_name["Coherent rule"].get("content_hash") == "h-ok"
    assert by_name["Off-contract rule"].get("content_hash") == "h-bad"
    assert by_name["Off-contract rule"].findtext("contract_issue") == issue
    assert by_name["Coherent rule"].find("contract_issue") is None, (
        "a coherent rule carries no contract_issue — an empty element would read as a finding"
    )


@pytest.mark.asyncio
async def test_the_listing_shows_the_binding_an_edit_would_replace() -> None:
    """update_convention REPLACES the half of the binding it is sent: adding one glob means sending
    all of them. The listing is where an agent reads a rule before editing it, so the current
    binding has to be there — without it the edit is composed over a guess. Measured live
    2026-09-23: the listing printed the hash and no glob of a path rule at all."""
    rows = [
        _row(fqn="pid::convention/place", name="Place rule", scope="path",
             path_globs=["services/*/src/**", "scripts/hooks/**"], content_hash="h1"),
        _row(fqn="pid::convention/entities", name="Entity rule", scope="entity",
             binding_conditions=CONDITIONS, content_hash="h2"),
        _row(fqn="pid::convention/everywhere", name="Project rule", scope="project",
             content_hash="h3"),
    ]
    client = AsyncMock()
    client.get_conventions = AsyncMock(return_value={"conventions": rows, "total_bindings": 0})
    p1, p2 = _patched(client)
    with p1, p2:
        out = await list_conventions(project="p")

    by_name = {c.findtext("name"): c for c in ET.fromstring(out).findall("convention")}
    place, entity, project = by_name["Place rule"], by_name["Entity rule"], by_name["Project rule"]
    assert [g.text for g in place.findall("path_globs/glob")] == [
        "services/*/src/**", "scripts/hooks/**",
    ], out
    assert json.loads(entity.findtext("binding_conditions") or "") == rows[1]["binding_conditions"]
    assert project.find("path_globs") is None and project.find("binding_conditions") is None, (
        "a rule that binds by neither prints neither — an empty element would read as a binding"
    )


def test_the_gateway_row_declares_what_the_listing_prints() -> None:
    """The control for the test above: its rows are built by the gateway schema, so both fields
    must be declared there — or the listing would print them only in this test."""
    row = json.loads(json.dumps(_row(content_hash="h", contract_issue="x")))
    assert row["content_hash"] == "h"
    assert row["contract_issue"] == "x"


# ---------------------------------------------------------------------------
# A path rule's answer says what its globs name today (ADR-148)
# ---------------------------------------------------------------------------


def _path_result(preview: dict[str, object]) -> dict[str, object]:
    return {
        "fqn": FQN, "scope": "path", "path_globs": ["services/*/src/**"], "content_hash": "h2",
        "name": "Rule", "glob_preview": preview,
    }


@pytest.mark.asyncio
async def test_the_answer_names_the_files_the_globs_reach() -> None:
    client = _client(updated=_path_result({
        "matched": 2, "files_known": 40,
        "sample": ["ai-council/services/a/src/x.py", "ai-council/services/b/src/y.py"],
    }))
    out = await _update(client, expected_content_hash="h-read", path_globs=["services/*/src/**"])

    root = ET.fromstring(out)
    preview = root.find("glob_preview")
    assert preview is not None, out
    assert (preview.get("matched"), preview.get("files_known")) == ("2", "40")
    assert "ai-council/services/a/src/x.py" in out


@pytest.mark.asyncio
async def test_a_glob_that_names_no_analysed_file_is_read_as_a_spelling_first() -> None:
    """Defect f98e1d65: the answer called the zero normal first, and an author writing a rule for
    future files took that and moved on with a rule that reached nobody. Against analysed files the
    spelling leads; "files not created yet" is the exception said last."""
    client = _client(updated=_path_result({"matched": 0, "files_known": 40, "sample": []}))
    out = await _update(client, expected_content_hash="h-read", path_globs=["servics/**"])

    preview = ET.fromstring(out).find("glob_preview")
    assert preview is not None and preview.get("matched") == "0", out
    text = "".join(preview.itertext())
    assert "40 analysed files" in text
    assert text.index("spelling") < text.index("not exist yet"), text
    assert "repository root" in text
    assert "That is right" not in text


@pytest.mark.asyncio
async def test_a_dead_glob_beside_live_ones_is_named() -> None:
    client = _client(updated=_path_result({
        "matched": 2, "files_known": 40,
        "sample": ["ai-council/services/a/src/x.py", "ai-council/services/b/src/y.py"],
        "unmatched_globs": ["servics/**"],
    }))
    out = await _update(client, expected_content_hash="h-read", path_globs=["services/*/src/**"])

    preview = ET.fromstring(out).find("glob_preview")
    assert preview is not None, out
    assert [e.text for e in preview.findall("unmatched_glob")] == ["servics/**"]


@pytest.mark.asyncio
async def test_an_unanalysed_project_is_not_read_as_a_miss() -> None:
    client = _client(updated=_path_result({"matched": 0, "files_known": 0, "sample": []}))
    out = await _update(client, expected_content_hash="h-read", path_globs=["services/**"])

    preview = ET.fromstring(out).find("glob_preview")
    assert preview is not None and preview.get("files_known") == "0", out
    assert "no analysed files" in "".join(preview.itertext())
