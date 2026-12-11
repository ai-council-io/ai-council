"""MCP-side permission-error mapping (ADR-041 phase 7.1).

The api-gateway is the **single source of truth** for RBAC enforcement: every MCP
tool reaches the backend through the gateway carrying the process's
company-bound ``aic_`` token, and the gateway already denies cross-company and
unpermitted requests (Phase 3 — ``require_project_permission`` etc.). This module
deliberately does **not** duplicate that lattice (that would violate the
"no distributed monolith / single source of truth" convention and risk drift).

Its only job is UX: turn the gateway's caller-fault (4xx) HTTP errors — which
otherwise surface to the agent as an opaque ``httpx.HTTPStatusError`` carrying a
status and a URL — into a clear, actionable message: the permission a 403 needs,
the fields a 422 names, and for every other 4xx the server's own reason. The hint
registry below is **display-only**: a stale hint is a cosmetic message bug, never
a security hole, because the gateway, not this map, makes the allow/deny call.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

_AsyncToolFn = Callable[..., Awaitable[Any]]

# Display-only hints: tool name -> "feature:action" the gateway checks. Mirrors
# the gateway's per-route mapping (api-gateway ``main.py`` include_router
# dependencies) for human-readable messages ONLY. Tools absent from this map
# (task-scoped, local, or composite tools) fall back to a generic message.
TOOL_PERMISSION_HINTS: dict[str, str] = {
    # project_feature : view
    "explore_entity": "code:view",
    "find_usages": "code:view",
    # Mirrors the gateway: the architecture router is gated at compliance:view.
    "architecture_as_of": "compliance:view",
    "brief_me_on": "code:view",
    "search_code": "code:view",
    "grep_code": "code:view",
    "get_technology_stack": "code:view",
    "get_stack_guidance": "code:view",
    "find_similar_implementations": "code:view",
    "get_dependency_graph": "graph:view",
    "get_architecture_overview": "compliance:view",
    "get_quality_dashboard": "quality:view",
    "get_riskiest_problems": "quality:view",
    "get_problems_of_kind": "quality:view",
    "list_problem_kinds": "quality:view",
    "get_project_overview": "quality:view",
    "get_analysis_progress": "quality:view",
    "list_conventions": "conventions:view",
    "check_conventions_before_editing": "conventions:view",
    "check_diff_conventions": "conventions:view",
    "get_knowledge": "knowledge:view",
    "list_knowledge": "knowledge:view",
    # project_feature : edit
    "create_convention": "conventions:edit",
    "update_convention": "conventions:edit",
    "delete_convention": "conventions:edit",
    "store_knowledge": "knowledge:edit",
    "store_knowledge_files": "knowledge:edit",
    "batch_store_knowledge": "knowledge:edit",
    "update_knowledge": "knowledge:edit",
    "delete_knowledge": "knowledge:edit",
    "supersede_knowledge": "knowledge:edit",
    "merge_knowledge": "knowledge:edit",
}


def _denied_message(tool_name: str, status: int) -> str:
    """Build a clear permission/visibility/auth message for a gateway 401/403/404."""
    hint = TOOL_PERMISSION_HINTS.get(tool_name)
    if status == httpx.codes.UNAUTHORIZED:
        # The forwarded credential was missing, empty, or rejected by the
        # gateway. The MCP server holds no token of its own — the caller's
        # ``Authorization`` header (from ``.mcp.json``) is what authenticates.
        return (
            f"🔑 Not authenticated for '{tool_name}': your AI Council token is "
            "missing or invalid. Dev: create a key under Profile → API Keys and "
            "set AI_COUNCIL_API_TOKEN in ~/.claude/settings.json, then restart "
            "Claude Code. VM: re-run the council-agent install to refresh the "
            "agent token."
        )
    if status == httpx.codes.FORBIDDEN:
        need = f" It requires the '{hint}' permission." if hint else ""
        return (
            f"🔒 Permission denied for '{tool_name}' in your company.{need} "
            "A company manager can grant it under Roles & Permissions."
        )
    # A 404 here has several causes this map cannot tell apart: a mistyped or
    # mangled identifier that matched no route/row (e.g. an FQN carrying
    # trailing junk), a genuinely absent resource, or a cross-company project
    # the gateway hides as 404 (existence-hiding). Lead with the only
    # caller-fixable cause — a wrong identifier, by far the most common — and
    # keep cross-company last so a plain not-found is not misread as a
    # permissions/visibility problem (which sends debugging down the wrong path).
    return (
        f"Not found for '{tool_name}': no project or resource matched the "
        "identifiers you passed. First check they are exact and complete — a "
        "truncated or malformed FQN / project id (the most common cause) does "
        "not exist. If they are correct, the resource may be genuinely absent, "
        "or it may belong to a different company and be hidden from you."
    )


def _named_absence(response: httpx.Response) -> str:
    """The sentence a domain service wrote for a 404, or "" when no domain service wrote one.

    A domain refusal reaches the agent as ``{"error": "not_found", "message": ...}`` (one table,
    ``grpc_error_to_http``) and names the address it did not find — since 2026-10-14 that includes
    a read of an absent knowledge entry or rule, which used to be a 200 carrying ``error``. The
    other 404s carry a bare string: a route that matched nothing ("Not Found") and a project the
    caller may not see ("Project not found", existence-hiding). Those keep the generic message on
    purpose, so a hidden project stays indistinguishable from an absent one.
    """
    try:
        detail = response.json().get("detail")
    except Exception:  # noqa: BLE001 — a non-JSON error body names nothing
        return ""
    message = detail.get("message") if isinstance(detail, dict) else None
    return message.strip() if isinstance(message, str) else ""


def gateway_refusal_detail(response: httpx.Response) -> str:
    """The reason a gateway refusal gives, rendered for an agent — or "" when it gives none.

    FastAPI puts it in ``detail``, in one of three shapes: a list of field problems for a
    validation failure; the domain service's sentence as a plain string (``grpc_error_to_http_text``);
    or ``{"error": <stable code>, "message": <the sentence>}`` from ``grpc_error_to_http`` — the
    shape of every convention and knowledge write (``graph_json_write``). The sentence is what an
    agent acts on: ``str()`` of that dict handed it a Python repr instead, found on the live stand
    2026-09-23 while every fixture here carried a string. A body that is not JSON gives no reason,
    never a crash in the error path.
    """
    try:
        detail = response.json().get("detail")
    except Exception:  # noqa: BLE001 — a non-JSON error body is still an error
        detail = None

    if isinstance(detail, list):
        problems = []
        for item in detail:
            if not isinstance(item, dict):
                problems.append(str(item))
                continue
            # ``loc`` starts with the request part ("body"/"query"); the field
            # path is what the caller can act on.
            location = [str(p) for p in item.get("loc", [])][1:]
            field = ".".join(location) or "(request)"
            problems.append(f"{field}: {item.get('msg', 'invalid')}")
        return "; ".join(problems)
    if isinstance(detail, dict):
        message = detail.get("message")
        if isinstance(message, str) and message.strip():
            return message
        # A servicer that raised without a message leaves only the stable code to say why.
        code = detail.get("error")
        return str(code) if code else json.dumps(detail, ensure_ascii=False)
    return str(detail) if detail else ""


def _invalid_argument_message(tool_name: str, response: httpx.Response) -> str:
    """Turn a gateway 422 into "which argument is wrong, and why".

    A bare ``422 Unprocessable Entity`` tells the agent that something in a body
    it just wrote is invalid without saying which part — so the only way
    forward is guessing (hit on 2026-07-24: a mis-shaped ``binding_conditions``
    was correctly rejected and the reason never reached the caller).
    """
    rendered = gateway_refusal_detail(response) or "the request body did not pass validation"
    return f"Invalid arguments for '{tool_name}' — {rendered}"


def _refusal_message(tool_name: str, response: httpx.Response) -> str:
    """Any other caller-fault status, with the server's own reason.

    Until 2026-09-23 only 422 was lifted, so a 409 for a convention name already taken
    (ADR-141) — or any 400/412/429 a domain service phrased for its caller — reached the agent
    as ``Client error '409 Conflict' for url …``: a status and an address, with the one
    sentence that said what to do left in the body nobody read.
    """
    rendered = gateway_refusal_detail(response) or "the server gave no reason"
    return (
        f"Refused by the server for '{tool_name}' "
        f"({response.status_code} {response.reason_phrase}) — {rendered}"
    )


def wrap_tool_with_enforcement(tool_name: str, fn: _AsyncToolFn) -> _AsyncToolFn:
    """Wrap a tool ``fn`` so a gateway 4xx becomes a message the agent can act on.

    401/403/404 get their own messages (the permission or identifier to check); 422 names the
    fields; every other 4xx carries the server's reason. Each is raised as the SDK's
    ``ToolError`` — an anticipated failure, which the SDK hands to the client as written and logs
    without a traceback. A 5xx and every non-HTTP exception pass through unchanged, so genuine
    failures keep their original type and detail (``CouncilMCPServer.call_tool`` still hands their
    text to the agent, and logs the traceback).
    """

    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        try:
            return await fn(**kwargs)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == httpx.codes.NOT_FOUND and (named := _named_absence(exc.response)):
                raise ToolError(f"Not found for '{tool_name}': {named}") from exc
            if status in (
                httpx.codes.UNAUTHORIZED,
                httpx.codes.FORBIDDEN,
                httpx.codes.NOT_FOUND,
            ):
                raise ToolError(_denied_message(tool_name, status)) from exc
            if status == httpx.codes.UNPROCESSABLE_ENTITY:
                raise ToolError(
                    _invalid_argument_message(tool_name, exc.response),
                ) from exc
            if httpx.codes.is_client_error(status):
                raise ToolError(_refusal_message(tool_name, exc.response)) from exc
            raise

    return outer


def wrap_all_tools_with_enforcement(mcp_instance: MCPServer) -> int:
    """Wrap every registered tool with the permission-error mapper.

    Runs after the telemetry wrap so it is the **outermost** layer: a tool's
    gateway ``HTTPStatusError`` propagates out through the telemetry wrapper
    (which records the failure and re-raises) and is rewritten here. Returns the
    number of tools wrapped.
    """
    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    tools = tool_manager._tools  # noqa: SLF001
    wrapped = 0
    for name, tool in tools.items():
        tool.fn = wrap_tool_with_enforcement(name, tool.fn)  # type: ignore[attr-defined]
        wrapped += 1
    logger.info("enforcement error-mapping wrapped %d tools", wrapped)
    return wrapped


__all__ = [
    "TOOL_PERMISSION_HINTS",
    "gateway_refusal_detail",
    "wrap_all_tools_with_enforcement",
    "wrap_tool_with_enforcement",
]
