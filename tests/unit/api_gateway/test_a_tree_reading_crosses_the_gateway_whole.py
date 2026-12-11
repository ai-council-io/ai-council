"""A writer's tree reading crosses the gateway whole, and a refusal comes back as the caller's fault
(R-KR-55).

The gateway is a thin proxy: `POST /projects/{id}/knowledge-tree` validates the hook's body and hands
it to graph-service's RecordKnowledgeTree as `tree_json`. What graph-service reads from that JSON is
`uncommitted.TreeState.from_payload` — executed here on what the gateway sent, so a field the
gateway's model drops or renames shows as a reading graph-service does not take.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from api_gateway.routes.knowledge import KnowledgeTreeRecord, record_knowledge_tree
from fastapi import HTTPException
from graph_service.domain.uncommitted import TreeState
from grpclib import GRPCError
from grpclib.const import Status

#: `asyncio` is NOT here: the body-validation test below is synchronous, and a module-level
#: mark makes pytest-asyncio warn on every one of its parameters. Each coroutine carries it.
pytestmark = [pytest.mark.requirement("R-KR-55")]

BODY = {
    "fqns": ["p::knowledge%2Fnote%2Fa", "p::knowledge/note/b"],
    "tree": {"state": "read", "head": "abc1234", "root": "/w/checkout",
             "dirty": ["scripts/install.sh", "new.py"], "truncated": True,
             "fingerprints": {"scripts/install.sh": "0123456789abcdef0123456789abcdef", "new.py": ""}},
}


def _request(answer: object) -> SimpleNamespace:
    graph = SimpleNamespace(record_knowledge_tree=AsyncMock(side_effect=[answer]))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(grpc_pool=SimpleNamespace(graph=graph))))


@pytest.mark.asyncio
async def test_the_reading_reaches_graph_service_as_the_hook_sent_it() -> None:
    request = _request(DomainJsonResponse(json_payload=json.dumps({"recorded": ["p::knowledge/note/a"]})))

    answer = await record_knowledge_tree(request, "p", KnowledgeTreeRecord.model_validate(BODY))  # type: ignore[arg-type]

    sent = request.app.state.grpc_pool.graph.record_knowledge_tree.await_args.args[0]
    assert sent.project_id == "p"
    assert sent.fqns == ["p::knowledge/note/a", "p::knowledge/note/b"]
    assert TreeState.from_payload(json.loads(sent.tree_json)) == TreeState(
        state="read", head="abc1234", root="/w/checkout", dirty=("scripts/install.sh", "new.py"),
        truncated=True, fingerprints={"scripts/install.sh": "0123456789abcdef0123456789abcdef", "new.py": ""},
    )
    assert answer == {"recorded": ["p::knowledge/note/a"]}


@pytest.mark.asyncio
async def test_an_unknown_state_carries_nothing_else() -> None:
    request = _request(DomainJsonResponse(json_payload="{}"))

    body = KnowledgeTreeRecord.model_validate({"fqns": ["p::k"], "tree": {"state": "unknown"}})
    await record_knowledge_tree(request, "p", body)  # type: ignore[arg-type]

    sent = request.app.state.grpc_pool.graph.record_knowledge_tree.await_args.args[0]
    assert TreeState.from_payload(json.loads(sent.tree_json)) == TreeState(state="unknown")


@pytest.mark.asyncio
async def test_graph_service_s_refusal_is_the_caller_s_fault() -> None:
    request = _request(GRPCError(Status.INVALID_ARGUMENT, "a reading carries at most 2000 dirty paths"))

    with pytest.raises(HTTPException) as caught:
        await record_knowledge_tree(request, "p", KnowledgeTreeRecord.model_validate(BODY))  # type: ignore[arg-type]

    assert caught.value.status_code == 400 and "2000 dirty paths" in str(caught.value.detail)


@pytest.mark.parametrize("body", [
    {"fqns": [], "tree": {"state": "read"}},
    {"fqns": ["p::k"], "tree": {"state": "landed"}},
    {"fqns": ["p::k"]},
])
def test_a_body_no_hook_sends_is_refused_at_the_door(body: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        KnowledgeTreeRecord.model_validate(body)
