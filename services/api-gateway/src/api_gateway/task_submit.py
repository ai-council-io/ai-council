"""One definition of "submit a workspace prompt", for every transport.

A composed message reaches the orchestrator by one of two roads: the task
WebSocket, or ``POST /api/v1/tasks/{id}/messages`` when the socket is not
usable (see ``use-task-ws.ts``). Both end at the same orchestrator choke point,
``submit_user_prompt``, which owns the ``user_message`` history row — so the
turn a fallback produces is indistinguishable from the turn the socket
produces.

What is NOT free is everything the gateway does *before* that call. The budget
gate lived in the WebSocket handler alone, so the REST route submitted turns a
capped task should not have been allowed to run — harmless while nothing called
it, a hole in the cap the moment it became the fallback. Hence this module: the
gate and the dispatch are one function, and a transport that skips it has to
skip it visibly.

## The budget: caps per kind of token (owner decision 2026-10-28)

``backend_config_json.token_caps`` names a cap for any of the kinds in
:data:`CAP_KINDS`, each a positive whole number of tokens, summed over every
model. No price: the product keeps none (``knowledge/decision/504bfc4e910c410599ed3b153eea3795``).
A turn is refused when ANY named cap has been reached by the task's turns so far
(``state.GetTaskTokenSummary``).

What it does NOT do:

- Stop a turn midway. The CLI stops itself only on a dollar figure; the check
  runs before each turn, so the turn that crosses a cap runs to its end.
- Count a turn whose client reported no tokens of its own. The sums are then a
  lower bound, and the refusal says how many turns it could not count.
- Take a dollar cap. ``budget_usd_cap`` is refused when a task is created, and
  state-service migration 082 removed the ones stored before 2026-10-28: without
  prices there is nothing to translate it into.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from ai_council_proto.ai_council.orchestrator.v1 import SubmitUserPromptRequest
from ai_council_proto.ai_council.state.v1 import (
    GetTaskRequest,
    GetTaskTokenSummaryRequest,
)

logger = logging.getLogger(__name__)

#: The kinds a cap may name: the sums ``GetTaskTokenSummaryResponse`` carries.
CAP_KINDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
_LABELS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache read",
    "cache_creation_tokens": "cache write",
}


@dataclass(frozen=True)
class Reached:
    kind: str
    cap: int
    spent: int


class BudgetExceededError(Exception):
    """A token cap of the task has been reached; the turn was not submitted."""

    def __init__(self, reached: list[Reached], turns_without_tokens: int) -> None:
        self.reached = reached
        self.turns_without_tokens = turns_without_tokens
        caps = ", ".join(f"{_LABELS[r.kind]} {r.spent:,} of {r.cap:,}" for r in reached)
        unmeasured = (
            f" {turns_without_tokens} turns reported no tokens and are not counted."
            if turns_without_tokens else ""
        )
        super().__init__(f"Token cap reached — {caps}; turn not sent.{unmeasured}")


def parse_token_caps(value: object) -> dict[str, int]:
    """The caps a ``token_caps`` value names; raises ``ValueError`` on one that cannot mean a limit.

    Absent (``None``) or empty is "no cap". A kind outside :data:`CAP_KINDS`, or
    a count that is not a positive whole number, is refused rather than dropped:
    a cap read as "no cap" is a limit the person believes is there.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("token_caps must be an object of {kind: tokens}")
    caps: dict[str, int] = {}
    for kind, cap in value.items():
        if kind not in CAP_KINDS:
            raise ValueError(f"token_caps names {kind!r}; a cap is one of {', '.join(CAP_KINDS)}")
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            raise ValueError(f"token_caps.{kind} must be a positive whole number of tokens, not {cap!r}")
        caps[kind] = cap
    return caps


def refuse_budget_config(config: dict[str, Any]) -> None:
    """Raise ``ValueError`` on a new task's config whose budget cannot mean a limit.

    A dollar cap is named rather than dropped: nothing reads it, so a task created with one would
    carry a limit the person believes is in force.
    """
    if "budget_usd_cap" in config:
        raise ValueError(
            "budget_usd_cap is not read: a task's budget is token_caps, a cap per kind of token "
            f"({', '.join(CAP_KINDS)})",
        )
    parse_token_caps(config.get("token_caps"))


def token_caps_of(backend_config_json: str) -> dict[str, int]:
    """The caps a task's stored config names; raises ``ValueError`` on a config that is not JSON or a
    ``token_caps`` that cannot mean a limit (refused at creation, so only a row written another way)."""
    cfg = json.loads(backend_config_json) if backend_config_json else {}
    return parse_token_caps(cfg.get("token_caps")) if isinstance(cfg, dict) else {}


async def check_budget(
    grpc_pool: Any,  # noqa: ANN401
    task_id: str,
) -> BudgetExceededError | None:
    """The refusal for the task's next turn, or ``None`` when it may run.

    Fail-OPEN: an error reading the caps or the spend is logged and lets the
    turn go. The caps are a guardrail — a state-service hiccup must not block
    the developer's work; the next turn checks again.
    """
    try:
        task_resp = await grpc_pool.state.get_task(GetTaskRequest(task_id=task_id))
        caps = token_caps_of(task_resp.task.backend_config_json)
        if not caps:
            return None
        summary = await grpc_pool.state.get_task_token_summary(
            GetTaskTokenSummaryRequest(task_id=task_id),
        )
    except Exception:  # noqa: BLE001 — the budget is a guardrail, never block on error
        logger.warning(
            "budget check failed for task=%s — allowing turn (fail-open)",
            task_id, exc_info=True,
        )
        return None
    reached = [
        Reached(kind, cap, getattr(summary, kind))
        for kind, cap in caps.items() if getattr(summary, kind) >= cap
    ]
    return BudgetExceededError(reached, summary.turns_without_tokens) if reached else None


async def submit_task_prompt(
    grpc_pool: Any,  # noqa: ANN401
    task_id: str,
    content: str,
    attachment_paths: list[str],
) -> str:
    """Gate on the token caps, then submit the prompt. Returns the minted request id.

    Raises ``BudgetExceededError`` when a cap has been reached, and propagates
    ``GRPCError`` from the orchestrator untouched so each transport can render
    it in its own vocabulary (a typed WS frame, an HTTP status).
    """
    refusal = await check_budget(grpc_pool, task_id)
    if refusal is not None:
        raise refusal
    resp = await grpc_pool.orchestrator.submit_user_prompt(
        SubmitUserPromptRequest(
            task_id=task_id,
            message=content,
            attachment_paths=attachment_paths,
        ),
    )
    return resp.prompt_request_id
