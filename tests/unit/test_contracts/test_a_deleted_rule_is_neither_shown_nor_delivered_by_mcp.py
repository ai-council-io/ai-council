"""A rule an operator deleted is neither shown nor delivered by any MCP surface.

Measured 2026-10-23 on keycloak-bench (`knowledge/note/dd91a61772fa4cb18f035aed318d1a46`): four
rules removed with `delete_convention` ("Convention deleted.") kept appearing in every
`create_convention` answer's `<existing_conventions>`, printed exactly like live rules, and the
count included them (24 against 20 in force). The delete had worked — the hook and
`check_conventions_before_editing` no longer carried them — so the listing lied about it. An author
reads that list to avoid a duplicate, and a deleted rule shown as existing says either that the
delete failed or that the rule about to be written is already there.

The cause is one read. Every MCP road that shows or delivers rules from the PROJECT LISTING
(`GET /projects/{id}/conventions`) receives the operator's view, which keeps a deleted rule on
purpose: the Conventions page has a bin where a person restores it. Each consumer decided for
itself what to do with that: `create_convention` printed it, `list_conventions` printed it with
`status="deleted"`, and the reflection prompts (`think_about_*`) delivered its whole body under
"Applicable Conventions". Only the completion checkpoint filtered — and its filter dropped a
RESTORED rule as well, because a restore keeps `deleted_at` as history.

Driven end to end with only Neo4j a double: the real graph-service domain and servicer list the
rules, the real gateway route validates them through its `response_model`, the real MCP client reads
them over HTTP, and the real tools and templates render them. The stored shapes are what each
writer's Cypher sets, and those writers are pinned first: a fixture typed from belief is how the
checkpoint's own test certified a "deleted" rule with `enabled=True`, a shape no writer produces.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from fastapi import FastAPI, Request
from graph_service.domain import conventions as conv
from httpx import ASGITransport

PID = "p-deleted"
USER = "u-1"

LIVE = "Live rule"
DELETED = "Deleted rule"
RESTORED = "Restored rule"
RETIRED = "Retired rule"


def _created(name: str) -> dict[str, Any]:
    """A node as `create_convention` writes it — the real builder, not a typed copy."""
    props = conv._build_convention_props(  # noqa: SLF001 — the writer is the fixture's source
        name=name, description=f"{name} body.", severity="must", category="architecture",
        binding_conditions=None, scope="project", project_id=PID,
    )
    return {**props, "fqn": f"{PID}::convention/{name.lower().replace(' ', '-')}"}


def _soft_deleted(node: dict[str, Any]) -> dict[str, Any]:
    """What `SOFT_DELETE_CONVENTION_CYPHER` sets — pinned in `test_the_stored_shapes_...`."""
    return {**node, "enabled": "false", "deleted_at": "2026-10-23T09:00:00Z", "deleted_by": USER}


def _restored(node: dict[str, Any]) -> dict[str, Any]:
    """What a restore (`update_convention(enabled=True)`) sets: the switch, and nothing else."""
    return {**node, "enabled": "true"}


def _retired(node: dict[str, Any]) -> dict[str, Any]:
    """What `_RETIRE_CONVENTION_CYPHER` sets."""
    return {
        **node, "enabled": "false", "retired_by": "default-conventions",
        "superseded_by_fqn": f"{PID}::convention/live-rule",
    }


def _store() -> list[dict[str, Any]]:
    return [
        _created(LIVE),
        _soft_deleted(_created(DELETED)),
        _restored(_soft_deleted(_created(RESTORED))),
        _retired(_created(RETIRED)),
    ]


def test_the_stored_shapes_are_the_ones_the_writers_write() -> None:
    """Every state above is what a real writer leaves, or the tests below prove nothing."""
    delete = conv.SOFT_DELETE_CONVENTION_CYPHER
    assert "SET c.enabled = 'false'" in delete, "a delete no longer switches the rule off"
    assert "c.deleted_at =" in delete and "c.deleted_by =" in delete

    sets, params = conv._build_update_sets({}, True)  # noqa: SLF001 — the restore's own SET
    assert sets == ["c.enabled = $enabled"] and params == {"enabled": "true"}, (
        "a restore now touches more than the switch; `_restored` no longer describes it"
    )

    retire = conv._RETIRE_CONVENTION_CYPHER  # noqa: SLF001
    assert "SET c.enabled = 'false'" in retire and "c.retired_by = $marker" in retire

    listing = conv.LIST_CONVENTIONS_CYPHER
    for column in ("c.enabled AS enabled", "c.deleted_at AS deleted_at",
                   "c.retired_by AS retired_by"):
        assert column in listing, f"the listing stopped projecting {column!r}"


class _Neo4j:
    """Answers the listing query the way Neo4j would for the nodes it holds."""

    def __init__(self, nodes: list[dict[str, Any]]) -> None:
        self.nodes = nodes

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if cypher != conv.LIST_CONVENTIONS_CYPHER:
            return []
        return [{**node, "bound_count": 0} for node in self.nodes]


def _gateway(neo4j: _Neo4j) -> FastAPI:
    """The real conventions routes over the real graph-service servicer."""
    from api_gateway.routes import conventions as routes
    from graph_service.servicer import GraphServiceImpl

    servicer = GraphServiceImpl(repository=neo4j)  # type: ignore[arg-type]

    async def _create(_request: Any, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        return DomainJsonResponse(json_payload=json.dumps(
            {"fqn": f"{PID}::convention/new-rule", "bound_count": 0},
        ))

    async def _list(request: Any, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        return await servicer.get_conventions(request)

    class _GraphStub:
        get_conventions = staticmethod(_list)
        create_convention = staticmethod(_create)

    class _Pool:
        graph = _GraphStub()

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._view.dependency] = lambda: None  # noqa: SLF001
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


@pytest.fixture
async def mcp_client() -> AsyncIterator[Any]:
    """The real MCP gateway client, talking HTTP to the real routes."""
    from mcp_server.gateway_client import AsyncHTTPClient

    client = AsyncHTTPClient(base_url="http://gateway")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — swap the transport, keep the client
        transport=ASGITransport(app=_gateway(_Neo4j(_store()))), base_url="http://gateway",
    )
    with patch("mcp_server.gateway_client.incoming_authorization", return_value="Bearer t"):
        yield client
    await client.close()


def _tools_patched(client: Any):  # noqa: ANN202, ANN401
    return (
        patch("mcp_server.tools.conventions_tool.resolve_project",
              new=AsyncMock(return_value=PID)),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


@pytest.mark.asyncio
async def test_the_operator_listing_still_holds_the_deleted_rule(mcp_client: Any) -> None:
    """The control: the bin on the Conventions page reads this route and must keep working.

    Without it, the tests below would pass just as well if the delete had become a hard one.
    """
    raw = await mcp_client._request("GET", f"/api/v1/projects/{PID}/conventions")  # noqa: SLF001
    raw.raise_for_status()
    body = raw.json()

    deleted = [c for c in body["conventions"] if c["name"] == DELETED]
    assert deleted and deleted[0]["deleted_at"], "the operator can no longer find what to restore"
    assert body["deleted"] == 1


@pytest.mark.asyncio
async def test_create_convention_lists_no_deleted_rule_among_the_existing(mcp_client: Any) -> None:
    from mcp_server.tools.conventions_tool import create_convention

    resolve, get_client = _tools_patched(mcp_client)
    with resolve, get_client:
        out = await create_convention(
            name="New rule", description="d", project=PID, scope="project",
        )

    existing = ET.fromstring(out).find("existing_conventions")
    assert existing is not None, out
    listed = {node.text: node.attrib for node in existing.findall("convention")}
    assert DELETED not in listed, "the create answer showed a deleted rule as an existing one"
    assert existing.attrib["count"] == str(len(listed)) == "3", existing.attrib
    assert {LIVE, RESTORED, RETIRED} <= set(listed), "a rule still in the book went missing"
    assert listed[RETIRED].get("status") == "retired", (
        "a retired rule is listed among the existing ones exactly like a live one"
    )
    assert listed[RESTORED].get("status") == "active", "a restored rule is listed as inactive"


@pytest.mark.asyncio
async def test_list_conventions_shows_no_deleted_rule(mcp_client: Any) -> None:
    from mcp_server.tools.conventions_tool import list_conventions

    resolve, get_client = _tools_patched(mcp_client)
    with resolve, get_client:
        out = await list_conventions(project=PID)

    root = ET.fromstring(out)
    names = [node.findtext("name") or "" for node in root.findall("convention")]
    assert DELETED not in names, "list_conventions showed a rule an operator deleted"
    assert sorted(names) == sorted([LIVE, RESTORED, RETIRED])
    assert root.attrib["total"] == "3"
    assert 'status="deleted"' not in out


@pytest.mark.asyncio
async def test_the_reflection_prompts_deliver_only_rules_in_force(mcp_client: Any) -> None:
    """The completion checklist delivers whole bodies as the project's rules: none may be deleted or off.

    And the restored rule MUST arrive: its `deleted_at` is history, not state.
    """
    from mcp_server.prompts import get_prompt_factory
    from mcp_server.reflection_core import fetch_context

    with patch("mcp_server.reflection_core.get_client", return_value=mcp_client):
        ctx = await fetch_context(PID)

    assert sorted(c["name"] for c in ctx["must_conventions"]) == sorted([LIVE, RESTORED]), (
        ctx["must_conventions"]
    )

    factory = get_prompt_factory()
    for template in factory.template_names():
        rendered = factory.render(template, **ctx)
        assert f"{LIVE} body." in rendered, f"{template}: the control rule did not arrive"
        assert f"{RESTORED} body." in rendered, f"{template}: a restored rule was not delivered"
        assert f"{DELETED} body." not in rendered, f"{template} delivered a deleted rule"
        assert f"{RETIRED} body." not in rendered, (
            f"{template} delivered a retired rule as one of the project's rules"
        )
