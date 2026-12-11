"""A knowledge entry bound to a path is never listed as NOT bound to it by check_conventions.

`check_conventions_before_editing` ends with `<not_bound_here>`: entries semantically near a file
of this kind that are NOT bound to the checked paths — the safety net for a rule whose bindings
point at the wrong files (`knowledge/decision/3a1d955e4f02481a8cf612129e3c268a`). Bound entries
are for the Read/Edit hook and `brief_me_on` to deliver, so the block leaves them out and says so
in its own note: "NOT bound to these paths".

It could not leave them out. The exclusion in mcp-server read `results[].knowledge`, a field no
producer ever emitted: rag-service's `_check_path` kept the rules, smells and findings of
graph-service's path context and dropped its knowledge, the proto message had no field for it and
the gateway schema none either. Its unit test handed the exclusion a result built by hand with the
field in it — the author's belief about the payload, not the payload. Measured 2026-09-30 on
keycloak: both entries bound to `GzipResourceEncodingProvider` (#53238, #52802) were listed as NOT
bound to its file.

So the road is driven here with the real code of every hop and only the stores faked:
graph-service's `get_context_for_path` over a repository double, its JSON into rag-service's
`ConventionCheckHandler` and the servicer's proto mapping, the proto through the gateway route over
ASGI, and the gateway's JSON into mcp-server's exclusion. A field dropped at any hop turns it red.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.rag.v1 import CheckConventionsRequest
from graph_service.domain.context import get_context_for_path
from httpx import ASGITransport, AsyncClient
from mcp_server.tools.enforcement import _fmt_check, _retrieve_nearby_knowledge
from mcp_server.writer_line import NO_LINE, ReaderLine
from rag_service.enforcement import ConventionCheckHandler
from rag_service.servicer import RagServiceImpl

from tests.unit.api_gateway.routes.test_enforcement import _make_app, _make_pool
from tests.unit.test_graph_service.context_repository import context_repository
from tests.unit.test_rag.test_enforcement import (
    FakeDomainJsonResponse,
    _fake_create_stub,
    _make_graph_stub,
    _make_vector_stub,
)

_PID = "12e860e7-5b33-4bdf-969b-978719d3c8af"
_PATH = "services/src/main/java/org/keycloak/encoding/GzipResourceEncodingProvider.java"
_BOUND = f"{_PID}::knowledge/note/104f94b71eb74a13b3846f08222dc1f3"
_UNBOUND = f"{_PID}::knowledge/note/c718a967292147f1b4d43efedb75350a"


def _knowledge_row(fqn: str, title: str, candidates: int) -> dict[str, Any]:
    return {"fqn": fqn, "type": "note", "title": title, "content": "body", "candidates": candidates}


async def _through_every_hop(candidates: int = 1) -> dict[str, Any]:
    """The gateway's answer for one Java file whose class carries one entry of knowledge."""
    # graph-service: the path context, as the producer builds it.
    repo = context_repository(
        _PID, path=_PATH, file_fqn=f"{_PID}::file/keycloak/{_PATH}",
        modules=[f"{_PID}::java_file/keycloak/{_PATH}"],
        contents=[f"{_PID}::java_class/org.keycloak.encoding.GzipResourceEncodingProvider"],
        knowledge_rows=[_knowledge_row(_BOUND, "Ticket #53238", candidates)],
    )
    context = await get_context_for_path(repo, _PID, _PATH)
    payload = json.dumps(context, default=str)

    # rag-service: the check handler over that JSON, then the servicer's proto mapping.
    with (
        patch("rag_service.enforcement.create_stub", _fake_create_stub),
        patch("rag_service.enforcement.GraphServiceStub") as graph_cls,
        patch("rag_service.enforcement.VectorServiceStub") as vector_cls,
    ):
        graph_cls.return_value = _make_graph_stub(
            context_for_path_response=FakeDomainJsonResponse(json_payload=payload),
        )
        vector_cls.return_value = _make_vector_stub()
        checked = await ConventionCheckHandler().check(_PID, paths=[_PATH], intent="")

    servicer = RagServiceImpl.__new__(RagServiceImpl)
    servicer._convention_check = AsyncMock()  # noqa: SLF001 — the handler ran above, for real
    servicer._convention_check.check = AsyncMock(return_value=checked)  # noqa: SLF001
    proto = await servicer.check_conventions_before_editing(
        CheckConventionsRequest(project_id=_PID, paths=[_PATH]),
    )

    # api-gateway: the route, over ASGI, maps the proto into its response model.
    pool = _make_pool()
    pool.rag.check_conventions_before_editing = AsyncMock(return_value=proto)
    async with AsyncClient(transport=ASGITransport(app=_make_app(pool)), base_url="http://t") as http:
        answer = await http.post(
            "/api/v1/check-conventions", json={"project_id": _PID, "paths": [_PATH]},
        )
    assert answer.status_code == 200, answer.text
    return answer.json()


class _Nearby:
    """The vector search: both entries sit next to a file of this kind, as they did live."""

    async def find_similar_knowledge(  # noqa: PLR6301
        self, project_id: str, query: str, *, limit: int, bar: str, line: ReaderLine,
    ) -> dict[str, Any]:
        del project_id, query, limit, bar, line
        return {"results": [
            {"title": "Ticket #53238", "type": "note", "score": 0.67, "fqn": _BOUND},
            {"title": "Ticket #53037", "type": "note", "score": 0.67, "fqn": _UNBOUND},
        ]}


@pytest.mark.asyncio
async def test_an_entry_bound_to_the_path_is_left_out_of_not_bound_here() -> None:
    result = await _through_every_hop()

    nearby = await _retrieve_nearby_knowledge(_Nearby(), _PID, [_PATH], result, line=NO_LINE)

    fqns = [entry["fqn"] for entry in nearby]
    assert _BOUND not in fqns, "an entry bound to the path was called NOT bound to it"
    # The control the other way: the net still carries what no binding reaches.
    assert fqns == [_UNBOUND]


@pytest.mark.asyncio
async def test_the_path_says_which_entries_are_bound_to_it() -> None:
    result = await _through_every_hop()

    (path_result,) = result["results"]
    assert path_result["bound_knowledge_fqns"] == [_BOUND]
    assert path_result["bound_knowledge_count"] == 1


@pytest.mark.asyncio
async def test_a_bound_set_cut_by_the_delivery_cap_says_so_where_the_block_is_read() -> None:
    """The context names at most `DELIVERY_CANDIDATES` entries; the count covers all of them. When
    the two differ, some bound entry is unknown here and could still be listed — the block's note
    has to stop claiming otherwise."""
    result = await _through_every_hop(candidates=148)

    rendered = _fmt_check(
        result, nearby=await _retrieve_nearby_knowledge(_Nearby(), _PID, [_PATH], result, line=NO_LINE),
    )

    head = rendered[rendered.index("<not_bound_here"):].split(">", 1)[0]
    assert "Up to 147 entries bound to these paths were counted but not named" in head, head


@pytest.mark.asyncio
async def test_a_complete_bound_set_keeps_the_plain_note() -> None:
    result = await _through_every_hop()

    rendered = _fmt_check(
        result, nearby=await _retrieve_nearby_knowledge(_Nearby(), _PID, [_PATH], result, line=NO_LINE),
    )

    head = rendered[rendered.index("<not_bound_here"):].split(">", 1)[0]
    assert "NOT bound to these paths" in head
    assert "counted but not named" not in head, head
