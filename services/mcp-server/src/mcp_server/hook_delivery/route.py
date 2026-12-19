"""The HTTP side of the hook channels: what `POST /mcp/hooks/project-rules`,
`POST /mcp/hooks/file-context`, `GET /mcp/hooks/project` (HK-1.2) and `POST /mcp/hooks/completion-check`
answer.

Kept out of `server.py` so the routes can be driven without importing every tool module, and so
their refusals have one place: a hook tells a stale project (404 — it drops its project cache) from
a dead key (401/403 — a token notice) from an outage (anything else — the UNAVAILABLE banner) by the
status alone, so each refusal keeps the status of whoever refused.

Both routes read the person's context-delivery limits with the hook's own token before they ask the
gateway for anything else (`person_limits.py`), and answer what the hook needs to know about them
beside the render. A read of the limits that fails is "no limits" (logged), never a refusal: the
render does not depend on it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from mcp_server.client import get_client, resolve_project
from mcp_server.hook_delivery import completion_check, file_context, project_lookup, project_rules
from mcp_server.hook_delivery.person_limits import DeliveryLimits, LimitsCache, ReaderAccount, account_from_wire
from mcp_server.incoming import override_authorization

logger = logging.getLogger(__name__)

_Parsed = TypeVar("_Parsed")

#: The largest body a hook route reads. A window grows with the session: the file route's carries
#: every entry its reader was shown and every rule it holds — at ten times the largest measured
#: reader (`tests/scale_profile.py::SHOWN_TO_ONE_READER`, `BIG_CRM.entity_rules`) about 1.4 MB.
#: The ui nginx lets 8 MB through to here (`ui/nginx-server-common.conf`, `/mcp/hooks/`).
MAX_BODY_BYTES = 4 * 1024 * 1024

#: The person's limits, read once a minute per credential (`person_limits.LimitsCache`).
PERSON_LIMITS = LimitsCache()


class _RefusedError(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


async def answer_project_rules(request: Request) -> Response:
    """Report the prompt's project to the gateway and render the rules its channel can carry."""
    try:
        auth, body = await _hook_body(request)
        project, rules_request = _parsed(project_rules.request_from_wire, body)
        account = _account(body)
        with override_authorization(auth):
            limited = project_rules.under_limits(rules_request, await _person_limits(auth, account), account.spent)
            conventions: object = None
            if limited.needs_rules or rules_request.session_id:
                query = {"session_id": rules_request.session_id} if rules_request.session_id else {}
                if not limited.needs_rules:
                    query["include_rules"] = "false"
                _, conventions = await _from_gateway(
                    "project rules", project, lambda pid: get_client().project_scope_conventions(pid, query),
                )
    except _RefusedError as refused:
        return PlainTextResponse(refused.text, status_code=refused.status)
    return JSONResponse(limited.answer(conventions))


async def answer_file_context(request: Request) -> Response:
    """Render what the hook delivers about one file: the gateway's `context-for-path`, asked with
    the hook's own query string as written and the person's redelivery window, for the channel and
    reader the hook's body names. A session that has spent its total is not asked about at all."""
    hook_query = list(request.query_params.multi_items())
    session_id = dict(hook_query).get("session_id", "")
    try:
        auth, body = await _hook_body(request)
        project, file_request = _parsed(file_context.request_from_wire, body)
        account = _account(body)
        with override_authorization(auth):
            limited = file_context.under_limits(file_request, await _person_limits(auth, account), account.spent)
            if limited.facts.session_spent:
                return JSONResponse(limited.answer({}, file_context.ReportAddress(session_id, project_id=project)))
            query = limited.context_query(hook_query)
            project_id, ctx = await _from_gateway(
                "file context", project, lambda pid: get_client().context_for_path(pid, query),
            )
    except _RefusedError as refused:
        return PlainTextResponse(refused.text, status_code=refused.status)
    if not isinstance(ctx, dict):
        logger.warning("file-context: the gateway's answer for project %s is not an object", project)
        return PlainTextResponse("file context unavailable: the gateway's answer is not a context", status_code=503)
    return JSONResponse(limited.answer(ctx, file_context.ReportAddress(session_id=session_id, project_id=project_id)))


async def answer_completion_check(request: Request) -> Response:
    """The end-of-turn checklist for the files and the window the hook's body names
    (`completion_check.request_from_wire`)."""
    from mcp_server.reflection_core import render_completion_check  # noqa: PLC0415 — the template factory loads on use

    try:
        auth, body = await _hook_body(request)
        project, asked = _parsed(completion_check.request_from_wire, body)
    except _RefusedError as refused:
        return PlainTextResponse(refused.text, status_code=refused.status)
    try:
        with override_authorization(auth):
            project_id = await resolve_project(project)
            text = await render_completion_check(
                project_id, asked.edited_files or None, budget_chars=asked.budget_chars,
                window=asked.window, rules_already_delivered=asked.rulebook_in_window,
            )
    except Exception:
        logger.exception("completion-check render failed for project %s", project)
        return PlainTextResponse("completion-check unavailable", status_code=503)
    return PlainTextResponse(text)


async def answer_project_lookup(request: Request) -> Response:
    """The project the hook's directory belongs to, among those its caller can see: the query names
    the directory (``name``) and the digest of its checkout's ``origin`` (``remote``, may be empty)."""
    auth = request.headers.get("authorization")
    if not auth:
        return PlainTextResponse("missing Authorization header", status_code=401)
    # Not stripped: a directory's name is matched as the machine spelled it, spaces included.
    name = request.query_params.get("name") or ""
    if not name:
        return PlainTextResponse("missing required query param: name", status_code=400)
    try:
        with override_authorization(auth):
            listing = await get_client().list_projects(all_companies=True)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        logger.warning("project lookup: the gateway refused the listing with HTTP %s", code)
        return PlainTextResponse(f"the gateway refused the project listing: HTTP {code}", status_code=code)
    except Exception:
        logger.exception("project lookup: reading the project listing from the gateway failed")
        return PlainTextResponse("project lookup unavailable", status_code=503)
    projects = listing.get("projects") if isinstance(listing, dict) else None
    if not isinstance(projects, list):
        logger.warning("project lookup: the gateway's listing carries no list of projects")
        return PlainTextResponse("project lookup unavailable: the listing is not one", status_code=503)
    found = project_lookup.lookup(projects, name, (request.query_params.get("remote") or "").strip())
    return _project_lookup_response(found, name)


def _project_lookup_response(found: project_lookup.Found | None, name: str) -> JSONResponse:
    if found is None:
        return JSONResponse(
            {
                "code": "no_visible_project_match",
                "detail": f"no project visible to this caller matches the directory {name!r}",
            },
            status_code=404,
        )
    return JSONResponse(
        {"project_id": found.project_id, "repository": found.repository, "matched_by": found.matched_by},
    )


async def _hook_body(request: Request) -> tuple[str, object]:
    """The caller's credential and its decoded body, or the refusal that stops the route first."""
    auth = request.headers.get("authorization")
    if not auth:
        raise _RefusedError(401, "missing Authorization header")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise _RefusedError(413, f"the request body is {len(raw)} bytes; this route reads at most {MAX_BODY_BYTES}")
    try:
        return auth, json.loads(raw)
    except ValueError as exc:
        raise _RefusedError(400, f"bad request: {exc}") from exc


def _account(body: object) -> ReaderAccount:
    """The session's account a body carries (a body that is not an object was refused before this)."""
    try:
        return account_from_wire(body if isinstance(body, dict) else {})
    except ValueError as exc:
        raise _RefusedError(400, f"bad request: {exc}") from exc


async def _person_limits(auth: str, account: ReaderAccount) -> DeliveryLimits:
    """The caller's limits, as fresh as the hook asked; read with the credential now in effect."""
    return await PERSON_LIMITS.read(auth, get_client().context_delivery_limits, max_age_s=account.max_age_s)


def _parsed(parse: Callable[[object], tuple[str, _Parsed]], body: object) -> tuple[str, _Parsed]:
    try:
        return parse(body)
    except (ValueError, TypeError) as exc:
        raise _RefusedError(400, f"bad request: {exc}") from exc


async def _from_gateway(
    what: str, project: str, ask: Callable[[str], Awaitable[object]],
) -> tuple[str, object]:
    """The project's id and what the gateway serves about it to the caller whose token is in effect."""
    try:
        project_id = await resolve_project(project)
        return project_id, await ask(project_id)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        logger.warning("%s: the gateway refused project %s with HTTP %s", what, project, code)
        raise _RefusedError(code, f"the gateway refused the {what}: HTTP {code}") from exc
    except json.JSONDecodeError as exc:
        logger.exception("%s: the gateway's answer for project %s is not JSON", what, project)
        raise _RefusedError(503, f"{what} unavailable: the gateway's answer is not JSON") from exc
    except ValueError as exc:
        # resolve_project's own refusal: no project of that name is visible to this caller.
        raise _RefusedError(404, str(exc)) from exc
    except Exception as exc:
        logger.exception("%s: reading project %s from the gateway failed", what, project)
        raise _RefusedError(503, f"{what} unavailable") from exc
