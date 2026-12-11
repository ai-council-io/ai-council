"""Every op an agent can ask Council has a handler wired at agent-gateway startup.

The hub registers ops one typed method at a time and ``main`` wires them by hand — a list a new
op can miss. A missed one is not an error anywhere: the agent's request comes back as "no
handler registered for op …", and for RN-3.1's ``request_task_identity`` that would leave every
task without its owner's identity. The ops are read off the generated ``AgentRpcRequest`` oneof,
not listed here.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.main import _register_agent_questions
from ai_council_proto.ai_council.agent.v1 import AgentRpcRequest

#: Wired elsewhere on purpose: ``main`` registers it only once NATS answered at startup, because
#: the handler's only job is to publish there.
_WIRED_WITH_NATS = {"task_diff_changed"}


def _agent_ops() -> set[str]:
    meta = AgentRpcRequest._betterproto  # noqa: SLF001 — the generated oneof map is the source of truth
    return {field.name for field in meta.oneof_field_by_group["payload"]}


def test_the_ops_are_read_off_the_proto() -> None:
    assert {"request_push_credential", "filter_live_tasks", "request_task_identity"} <= _agent_ops()


def test_every_agent_op_has_a_handler_after_startup_wiring() -> None:
    hub = AgentRpcHandlerHub()
    _register_agent_questions(hub, AsyncMock(), AsyncMock(), "test-secret-at-least-32-bytes-long-xxxxx")

    unwired = sorted(op for op in _agent_ops() - _WIRED_WITH_NATS if not hub.has_handler(op))

    assert unwired == [], f"agent ops with no handler at startup: {unwired}"
