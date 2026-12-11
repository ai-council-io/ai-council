"""A brief names the file its target lives in — produced by rag-service, carried to the reader.

`brief_me_on` resolved a class name to its entity and said nothing about where that entity is,
although rag-service had the answer in hand (`_resolve_target` reads the entity's `file_path`).
Two readers needed it, measured 2026-10-27 on keycloak (`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`):
the agent, who asked about `DefaultBruteForceProtector` and then had to find its file itself; and
the KB-first gate, which opens per PLACE — a question by class name opened nothing, so the agent
was refused reading the very file it had just asked about (`council-hooks kb-marker` now opens the place a
brief names, `test_a_brief_opens_the_place_it_resolved_to.py`).

The value crosses four hops, and the gateway hop projects field by field, so each is driven with
the REAL code of the hop and the answer of the one before it — never a value typed by this test:
`BriefingHandler.brief` (graph-service doubled at its transport) → `rag_service.servicer._brief_response`
→ the gateway's `_brief_response` and its `response_model` → mcp-server's `_fmt_brief`.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from ai_council_proto.ai_council.rag.v1 import BriefMeOnResponse as ProtoBrief
from ai_council_proto.ai_council.vector.v1 import SearchResponse
from api_gateway.routes.enforcement import _brief_response as gateway_brief
from api_gateway.schemas.enforcement import BriefMeOnResponse
from graph_service.domain.claim_delivery import briefing_payload
from mcp_server.tools.enforcement import _fmt_brief
from rag_service.enforcement import BriefingHandler
from rag_service.servicer import _brief_response as rag_brief

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
STORED = "keycloak/services/src/main/java/org/keycloak/services/managers/DefaultBruteForceProtector.java"
CLASS = "java_class/org.keycloak.services.managers.DefaultBruteForceProtector"


def _graph(*, file: dict[str, str] | None, rows: tuple[dict[str, Any], ...] = ()) -> MagicMock:
    graph = MagicMock()
    graph.resolve_file_paths = AsyncMock(side_effect=lambda req: DomainJsonResponse(json_payload=json.dumps(
        {"files": {req.paths[0]: file}, "ambiguous": {}})))
    graph.query = AsyncMock(return_value=query_reply(*rows))
    empty = DomainJsonResponse(json_payload="[]")
    for method in ("get_entity_conventions", "get_conventions_for_path"):
        setattr(graph, method, AsyncMock(return_value=empty))
    graph.get_knowledge_for_briefing = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps(briefing_payload([], []))),
    )
    return graph


async def _brief(graph: MagicMock, target: str) -> dict[str, Any]:
    vector = MagicMock()
    vector.search = AsyncMock(return_value=SearchResponse(results=[]))
    stubs = iter([(graph, MagicMock()), (vector, MagicMock())])
    with (
        patch("rag_service.enforcement.create_stub", lambda *_a, **_k: next(stubs)),
        patch("rag_service.enforcement.close_channel_safely", AsyncMock()),
    ):
        return await BriefingHandler().brief(PID, target)


def _to_reader(result: dict[str, Any]) -> tuple[BriefMeOnResponse, str]:
    """Every hop after the producer, each one the real code: rag's proto mapping, the wire, the
    gateway's projection and response model, the MCP formatter."""
    wire = ProtoBrief().parse(bytes(rag_brief(result)))
    served = BriefMeOnResponse.model_validate(gateway_brief(wire).model_dump())
    return served, _fmt_brief(served.model_dump())


@pytest.mark.asyncio
async def test_a_class_brief_names_the_file_the_class_is_in() -> None:
    graph = _graph(file=None, rows=({"fqn": f"{PID}::{CLASS}", "name": "DefaultBruteForceProtector",
                                     "labels": ["Entity", "Class"], "file_path": STORED, "start_line": 40},))

    result = await _brief(graph, "DefaultBruteForceProtector")
    served, rendered = _to_reader(result)

    assert result["target_file"] == STORED, "rag-service resolved the file and did not say so"
    assert served.target_file == STORED, "a hop between rag-service and the reader dropped the file"
    assert rendered.splitlines()[0].endswith(f'file="{STORED}">'), rendered.splitlines()[0]


@pytest.mark.asyncio
async def test_a_file_brief_names_the_file_as_the_project_stores_it() -> None:
    """Asked by any spelling, the brief names the STORED path — the one the graph and the hooks
    agree on."""
    absolute = f"/home/dev/projects/keycloak/{STORED.removeprefix('keycloak/')}"
    graph = _graph(file={"fqn": f"{PID}::file/{STORED}", "path": STORED, "layer": PID})

    served, rendered = _to_reader(await _brief(graph, absolute))

    assert served.target_file == STORED
    assert f'file="{STORED}"' in rendered.splitlines()[0]


@pytest.mark.asyncio
async def test_a_target_in_no_file_names_none() -> None:
    """The control: a package lives in no file, and the brief must not invent one."""
    graph = _graph(file=None, rows=({"fqn": f"{PID}::java_package/org.keycloak.services.managers",
                                     "name": "managers", "labels": ["Entity", "Package"],
                                     "file_path": None, "start_line": None},))

    served, rendered = _to_reader(await _brief(graph, "org.keycloak.services.managers"))

    assert served.target_file == ""
    assert "file=" not in rendered.splitlines()[0], rendered.splitlines()[0]
