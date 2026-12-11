"""What this agent tells Council it can do, by name (``AgentHello.capabilities``).

Council reads it before relying on a behaviour an older toolkit lacks. Today there is one: acting
as a task's owner (RN-3.1) — an agent without it reaches Council as its machine, so Council refuses
it a turn of anyone else's task (RN-3.1c). agent-gateway spells the same name on its side
(``agent_gateway.toolkit_gate``); the two packages share no code, and a test holds them alike.
"""

from __future__ import annotations

TASK_IDENTITY = "task_identity"

AGENT_CAPABILITIES: tuple[str, ...] = (TASK_IDENTITY,)

__all__ = ["AGENT_CAPABILITIES", "TASK_IDENTITY"]
