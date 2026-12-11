from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Literal
from urllib.parse import quote

import httpx
from ai_council_shared.convention_state import is_operator_deleted

from mcp_server.gateway_defects import DefectsMixin
from mcp_server.gateway_review import ReviewMixin
from mcp_server.incoming import incoming_authorization
from mcp_server.outgoing import stamp_outgoing
from mcp_server.project_checks import recorded_checks
from mcp_server.writer_line import NO_LINE, ReaderLine, WriterLine

logger = logging.getLogger(__name__)

DEFAULT_GATEWAY_URL = "http://api-gateway:8000"
DEFAULT_TIMEOUT = 60.0

# One automatic retry only for transport-level failures where the request
# never reached the server (httpx.ConnectError). ReadTimeout is NOT retried
# because the request may have been received and partially processed —
# auto-retrying could double-create knowledge entries / conventions.
_TRANSIENT_CONNECT_ERRORS: tuple[type[BaseException], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
)
_CONNECT_RETRY_DELAY_SECONDS = 1.0


class _AuthenticatedClientBase:
    """Base async HTTP client that forwards the CALLER's credential.

    The MCP server does not hold a token of its own. Each tool call carries the
    caller's ``Authorization`` header (their ``aic_`` key or ``vm_agent`` JWT,
    sent by Claude Code via ``.mcp.json``); :meth:`_request` forwards it verbatim
    to api-gateway so every request is attributed to the real user/agent and the
    gateway's RBAC scopes it per user/company. There is no shared server token.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_GATEWAY_URL,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_raw_client(self) -> httpx.AsyncClient:
        """Get or create the underlying HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
            )
        return self._client

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,  # noqa: ANN401  — opaque httpx-client kwargs passthrough
    ) -> httpx.Response:
        """Make an authenticated HTTP request.

        Retries once on ``httpx.ConnectError`` / ``ConnectTimeout`` — the
        request never reached the server in those cases, so retrying is
        safe even for POST/PUT/DELETE. Other transport errors and
        timeouts surface to the caller with a clear ``RuntimeError`` so
        the LLM can show the user a precise reason instead of an opaque
        httpx exception or hanging silently.
        """
        client = await self._get_raw_client()

        headers: dict[str, str] = kwargs.pop("headers", None) or {}
        # Forward the caller's credential verbatim (``aic_`` key or ``vm_agent``
        # JWT). No incoming header → the caller is unauthenticated; fail with a
        # clear, actionable message instead of a silent server-token fallback or
        # an opaque downstream 401.
        if "Authorization" not in headers:
            auth = incoming_authorization()
            if not auth:
                raise RuntimeError(
                    "AI Council token missing: the MCP request carried no "
                    "Authorization header. Dev: create a key under Profile → API "
                    "Keys and set AI_COUNCIL_API_TOKEN in ~/.claude/settings.json. "
                    "VM: re-run the council-agent install to refresh the agent token.",
                )
            headers["Authorization"] = auth

        stamp_outgoing(headers)

        try:
            return await client.request(method, path, headers=headers, **kwargs)
        except _TRANSIENT_CONNECT_ERRORS as exc:
            logger.warning(
                "Gateway connect failed for %s %s — retrying once: %s",
                method, path, exc,
            )
            await asyncio.sleep(_CONNECT_RETRY_DELAY_SECONDS)
            try:
                return await client.request(method, path, headers=headers, **kwargs)
            except _TRANSIENT_CONNECT_ERRORS as exc2:
                raise RuntimeError(
                    f"AI Council gateway unreachable ({method} {path}): {exc2}. "
                    "The write was NOT applied. Please retry the MCP tool call "
                    "or check that api-gateway is running.",
                ) from exc2
            except (httpx.ReadTimeout, httpx.WriteTimeout) as exc3:
                raise RuntimeError(
                    f"AI Council gateway timed out after retry ({method} {path}): {exc3}. "
                    "The write may or may not have been applied. "
                    "Verify with list_knowledge / list_conventions before retrying.",
                ) from exc3
        except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
            raise RuntimeError(
                f"AI Council gateway timed out ({method} {path}): {exc}. "
                "The write may or may not have been applied. "
                "Verify with list_knowledge / list_conventions before retrying.",
            ) from exc

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None


class _ProjectsMixin:
    """Project and analysis API endpoints."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def whoami(self) -> dict[str, Any]:
        """Resolve the caller's identity from the gateway (auth source of truth).

        Returns ``{user_id, user_email, company_id, jwt_type}`` derived from the
        forwarded credential. Used by telemetry to attribute events per-user
        (works for both ``aic_`` keys and ``vm_agent`` JWTs).
        """
        response = await self._request("GET", "/api/v1/auth/whoami")
        response.raise_for_status()
        return response.json()

    async def create_project(
        self,
        name: str,
        repository_url: str,
        language: str,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create a project via the API Gateway."""
        response = await self._request(
            "POST",
            "/api/v1/projects",
            json={
                "name": name,
                "repository_url": repository_url,
                "language": language,
                "description": description,
            },
        )
        response.raise_for_status()
        return response.json()

    async def get_project(self, project_id: str) -> dict[str, Any]:
        """Get a project by ID."""
        response = await self._request("GET", f"/api/v1/projects/{project_id}")
        response.raise_for_status()
        return response.json()

    async def list_projects(self, *, all_companies: bool = False) -> dict[str, Any]:
        """List projects visible to the caller.

        ``all_companies`` asks the gateway for everything the caller can reach:
        every tenant for a platform admin, every company they are a member of
        for anyone else. Both the ``list_projects`` tool and identifier
        resolution (name → id) set it, and they must keep setting the SAME
        thing — a listing narrower than the resolver makes a resolvable project
        look nonexistent.
        """
        params = {"all_companies": "true"} if all_companies else None
        response = await self._request("GET", "/api/v1/projects", params=params)
        response.raise_for_status()
        return response.json()

    async def start_analysis(
        self,
        project_id: str,
        layers: list[str] | None = None,
    ) -> dict[str, Any]:
        """Start project analysis."""
        response = await self._request(
            "POST",
            "/api/v1/analysis",
            json={
                "project_id": project_id,
                "layers": layers,
            },
        )
        response.raise_for_status()
        return response.json()

    async def get_progress(self, job_id: str) -> dict[str, Any]:
        """Get analysis progress."""
        response = await self._request("GET", f"/api/v1/analysis/{job_id}")
        response.raise_for_status()
        return response.json()

    async def export_project_knowledge(
        self, project_id: str,
    ) -> dict[str, Any]:
        """Download a project's canonical-JSON knowledge bundle (T12.1).

        Returns a dict with:
          * ``bundle_text`` — the JSON bundle as UTF-8 text (str), as
            returned by the gateway.  The MCP tool surfaces it directly
            to the caller, who saves/parses as they need.
          * ``convention_count`` / ``knowledge_entry_count`` — echoed
            from the response headers so the MCP tool can show a
            sanity-check summary without re-parsing the bundle.
          * ``withheld`` — what the export policy left out, per reason,
            verbatim from the header (``"none"`` when it discarded
            nothing).  Carried because a bundle is not a complete copy
            of the project: a portable export omits deleted entries and
            knowledge that lives only on unlanded branch work, and a
            summary reporting only what it kept invites reading the file
            as the whole project.
          * ``filename`` — server-suggested attachment name.
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/export-knowledge",
        )
        response.raise_for_status()
        # The bundle is bytes on the wire; decode once for the MCP
        # tool's text-oriented contract.  The format is UTF-8 by
        # spec (knowledge/note/b1f9404e39d64bfab20365ec3b29e08a §2).
        bundle_text = response.content.decode("utf-8")
        filename = ""
        cd = response.headers.get("content-disposition", "")
        if 'filename="' in cd:
            filename = cd.split('filename="', 1)[1].rstrip('"')
        return {
            "bundle_text": bundle_text,
            "byte_size": len(response.content),
            "convention_count": int(
                response.headers.get("x-ai-council-convention-count", "0"),
            ),
            "knowledge_entry_count": int(
                response.headers.get("x-ai-council-knowledge-count", "0"),
            ),
            # "none" when nothing was withheld; "unknown" only when the header is
            # absent entirely, which means an older gateway — a third state the
            # tool must not silently render as "nothing".
            "withheld": response.headers.get(
                "x-ai-council-withheld", "unknown",
            ),
            "filename": filename,
        }

    async def import_project_knowledge(
        self, project_id: str, bundle_bytes: bytes,
    ) -> dict[str, Any]:
        """START importing a canonical-JSON bundle into the project, and get back its run (ADR-215).

        The answer is NOT here: what comes back is ``{run_id, state, kind, phase, entries_done,
        entries_total, result, copy, failure_reason}`` with ``state`` ``RUNNING`` — a new run, or
        the one already importing the same bundle into this project. `get_knowledge_import_run`
        collects the rest. Body is the bundle bytes verbatim; a bundle that does not parse is
        refused here with 400 and the parser's reason code (UnsupportedFormatVersion,
        ExportedCountMismatch, DuplicateFqn, ...), before any run exists.
        """
        response = await self._request(
            "POST",
            f"/api/v1/projects/{project_id}/import-knowledge",
            content=bundle_bytes,
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        return response.json()

    async def get_knowledge_import_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        """Read a dispatched import back: how far it has got, and what it did once it is done.

        A map lookup in rag-service, so repeating it IS the mechanism. ``UNKNOWN`` is not "it never
        started": rag-service restarted, or the run finished over an hour ago — sending the same
        bundle again re-imports, and entries already written come back unchanged.
        """
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/knowledge-import-runs/{run_id}",
        )
        response.raise_for_status()
        return response.json()


class _GraphMixin:
    """Graph, entity context, and usage API endpoints."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def get_project_stats(self, project_id: str) -> dict[str, Any]:
        """Get project statistics (node/edge counts by type)."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/stats"
        )
        response.raise_for_status()
        return response.json()

    async def get_project_graph(
        self,
        project_id: str,
        *,
        level: str = "module",
        depth: int = 2,
        start_fqn: str | None = None,
        include_tests: bool = False,
    ) -> dict[str, Any]:
        """Get dependency graph at a specified granularity level."""
        params: dict[str, str] = {"level": level, "depth": str(depth)}
        if start_fqn:
            params["start_fqn"] = start_fqn
        if include_tests:
            params["include_tests"] = "true"
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/graph", params=params
        )
        response.raise_for_status()
        return response.json()

    async def get_entity_context(
        self, project_id: str, fqn: str, snippet_lines: int = 30,
    ) -> dict[str, Any]:
        """Get full context for a code entity by FQN."""
        encoded_fqn = quote(fqn, safe="/:")
        # Always send the cap: omitting it silently switched to the
        # gateway default (50), diverging from this signature's 30 (M8).
        params: dict[str, str] = {"snippet_lines": str(snippet_lines)}
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/entity-context/{encoded_fqn}",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_architecture_as_of(
        self,
        project_id: str,
        *,
        at: str = "",
        compare_to: str = "",
        kinds: str = "",
        branch: str = "",
        repo_id: str = "",
        task_id: str = "",
    ) -> dict[str, Any]:
        """The versioned architecture at a moment, and optionally the diff to another."""
        params = {
            key: value
            for key, value in {
                "at": at, "compare_to": compare_to, "kinds": kinds,
                "branch": branch, "repo_id": repo_id, "task_id": task_id,
            }.items()
            if value
        }
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/architecture/as-of", params=params,
        )
        response.raise_for_status()
        return response.json()

    async def find_usages(
        self, project_id: str, fqn: str, *, limit: int = 50,
    ) -> dict[str, Any]:
        """Find all usages of a code entity."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/usages/{encoded_fqn}",
            params={"limit": str(limit)},
        )
        response.raise_for_status()
        return response.json()

    async def find_path(
        self,
        project_id: str,
        from_fqn: str,
        to_fqn: str,
        *,
        max_depth: int = 8,
        rels: str | None = None,
    ) -> dict[str, Any]:
        """Find the shortest relationship path between two entities."""
        params: dict[str, str] = {
            "from": from_fqn, "to": to_fqn, "max_depth": str(max_depth),
        }
        if rels:
            params["rels"] = rels
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/path", params=params,
        )
        response.raise_for_status()
        return response.json()


class _QualityMixin:
    """Quality and architecture API endpoints."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def get_requirement_coverage(self, project_id: str) -> dict[str, Any]:
        """Which requirements no test covers, and where the tracing breaks (KC-2.13)."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/requirements/coverage"
        )
        response.raise_for_status()
        return response.json()

    async def get_quality_scores(self, project_id: str) -> dict[str, Any]:
        """Get ISO 25010 quality scores."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/quality-scores"
        )
        response.raise_for_status()
        return response.json()

    async def get_smells(self, project_id: str) -> dict[str, Any]:
        """Get architectural and code smells."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/smells"
        )
        response.raise_for_status()
        return response.json()

    async def get_problem_kinds(
        self, project_id: str, *, branch: str = "", repo: str = "",
    ) -> dict[str, Any]:
        """Unified problem kinds (native + external sources, source-first ADR-040)."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/problem-kinds",
            params={"branch": branch, "repo": repo},
        )
        response.raise_for_status()
        return response.json()

    async def get_problems_by_kind(
        self, project_id: str, kind: str, *, branch: str = "", repo: str = "",
        page: tuple[int, int] = (0, 0),
    ) -> dict[str, Any]:
        """One page of the problems of one kind, unified shape; ``page`` is ``(offset, limit)``.

        A limit of 0 takes graph-service's default page. The answer names the kind's ``total`` and
        the offset and limit the server actually read.
        """
        offset, limit = page
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/problems-by-kind",
            params={"kind": kind, "branch": branch, "repo": repo, "offset": offset, "limit": limit},
        )
        response.raise_for_status()
        return response.json()

    async def get_riskiest_problems(
        self, project_id: str, limit: int = 15, *, branch: str = "", repo: str = "",
    ) -> dict[str, Any]:
        """Problems ranked by refactor-danger (severity x blast-radius), unified."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/riskiest-problems",
            params={"limit": limit, "branch": branch, "repo": repo},
        )
        response.raise_for_status()
        return response.json()

    async def get_architecture(self, project_id: str) -> dict[str, Any]:
        """Get architecture layers, violations, and detected patterns."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/architecture"
        )
        response.raise_for_status()
        return response.json()

    async def get_conventions(self, project_id: str) -> dict[str, Any]:
        """The project's rulebook as an agent may see it: every rule but one an operator deleted.

        What it does not cover: a reader that asks the route through `_request` itself gets the
        operator's view and has to narrow it on its own — the reflection context does, through
        `_rules_context`.

        The route is the operator's listing, and it keeps a deleted rule on purpose: the
        Conventions page shows it in a bin a person restores it from. No MCP surface is that page.
        A deleted rule printed to an agent reads as a rule that still exists — measured
        2026-10-23, `create_convention` listed four rules deleted a minute earlier among the
        existing ones, so the author could only conclude the delete had failed — and restoring one
        is a person's decision, which no tool offers. The envelope's totals already leave deleted
        rules out (`ConventionListResponse`), so only the list is narrowed.
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/conventions"
        )
        response.raise_for_status()
        payload = response.json()
        payload["conventions"] = _without_operator_deleted(payload.get("conventions") or [])
        return payload

    async def create_convention(
        self, project_id: str, data: dict[str, Any],
    ) -> dict[str, Any]:
        """Create a convention."""
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/conventions", json=data,
        )
        response.raise_for_status()
        return response.json()

    async def update_convention(
        self, project_id: str, convention_fqn: str, data: dict[str, Any],
    ) -> dict[str, Any]:
        """Partially update a convention; ``data`` carries ``expected_content_hash`` (ADR-148)."""
        encoded = quote(convention_fqn, safe="/:")
        response = await self._request(
            "PUT", f"/api/v1/projects/{project_id}/conventions/{encoded}", json=data,
        )
        response.raise_for_status()
        return response.json()

    async def delete_convention(
        self, project_id: str, convention_fqn: str,
    ) -> dict[str, Any]:
        """Delete a convention."""
        encoded = quote(convention_fqn, safe="/:")
        response = await self._request(
            "DELETE", f"/api/v1/projects/{project_id}/conventions/{encoded}",
        )
        response.raise_for_status()
        return response.json()

    async def rebind_conventions(self, project_id: str) -> dict[str, Any]:
        """Re-evaluate all convention bindings."""
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/conventions/rebind",
        )
        response.raise_for_status()
        return response.json()

    async def get_knowledge(
        self, project_id: str, fqn: str, *, line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Get a single knowledge entry with full content.

        ``line`` is where the reader stands: it decides which line's review position and label come
        with the entry (KC-2.8), never which entry is read.
        """
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}",
            params=line.params() or None,
        )
        response.raise_for_status()
        return response.json()

    async def explain_option(
        self, project_id: str, option: str,
    ) -> dict[str, Any]:
        """Why an option was chosen or rejected (AM-9.3)."""
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/decision-options/{quote(option, safe='')}",
        )
        response.raise_for_status()
        return response.json()

    async def get_task_note(self, task_id: str) -> dict[str, Any]:
        """The task's working note and its age (AM-12.1)."""
        response = await self._request("GET", f"/api/v1/tasks/{task_id}/note")
        response.raise_for_status()
        return response.json()

    async def set_task_note(self, task_id: str, note: str) -> dict[str, Any]:
        """Replace the task's working note (AM-12.1)."""
        response = await self._request(
            "PUT", f"/api/v1/tasks/{task_id}/note", json={"note": note},
        )
        response.raise_for_status()
        return response.json()

    async def list_branches(self, project_id: str) -> dict[str, Any]:
        """Branches the graph knows about, with their repository ids.

        Used to turn a branch NAME — the only thing a caller can reasonably
        supply — into the ``(repo_id, branch)`` pairs an anchor needs. A name
        alone is not an identity: two repositories of one project routinely both
        call it ``main`` (ADR-046).
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/branches",
        )
        response.raise_for_status()
        return response.json()

    async def get_session_branch(
        self, project_id: str, *, session_id: str = "", tree: str = "",
    ) -> dict[str, Any]:
        """What this session's WORKING TREE last reported as its branch (AF-345).

        The context hook (`council-hooks context`) runs `git rev-parse --abbrev-ref HEAD` in the tree on
        every Write/Edit and sends the answer to the gateway, which remembers it per
        session. This reads it back, so a knowledge write can be anchored by
        measurement rather than by the model recalling which branch it is on — a
        recollection that fails silently and, because an edit never moves a branch
        anchor, stays wrong until somebody notices and moves the entry (ADR-116).

        `{"branch": ""}` means nobody measured: no observation, an expired one, or a
        gateway that could not answer. All three are the same fact to a caller and
        none of them may be turned into a default.

        ``tree`` is the working tree the client was started in (`X-AI-Council-Tree`). The gateway
        asks it after the session and before the project, so a session that has not reported a
        branch yet is answered by its own tree rather than by every tree of the project.
        """
        params = {"session_id": session_id}
        if tree:
            params["tree"] = tree
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/session-branch",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_session_projects(
        self, *, session_id: str = "", tree: str = "",
    ) -> dict[str, Any]:
        """The projects this caller's session — else its working tree — reported through the hooks.

        ``{"projects": [ids], "source": "session" | "tree" | ""}``; read by `resolve_project` when a
        tool is called without a project.
        """
        params = {}
        if session_id:
            params["session_id"] = session_id
        if tree:
            params["tree"] = tree
        response = await self._request("GET", "/api/v1/session-projects", params=params)
        response.raise_for_status()
        return response.json()

    async def create_knowledge(self, project_id: str, data: dict[str, Any], *, line: WriterLine) -> dict[str, Any]:
        """Create an entry — or, with ``upsert_by_title``, rewrite the one so titled — from ``line`` (BR-1.1)."""
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/knowledge", json=data, params=line.params(),
        )
        response.raise_for_status()
        return response.json()

    async def update_knowledge(
        self, project_id: str, fqn: str, data: dict[str, Any], *, line: WriterLine,
    ) -> dict[str, Any]:
        """Update an existing knowledge entry, from the writer's measured ``line`` (BR-1.1)."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "PUT", f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}", json=data, params=line.params(),
        )
        response.raise_for_status()
        return response.json()

    async def delete_knowledge(
        self, project_id: str, fqn: str, superseded_by: str = "", *, line: WriterLine,
    ) -> dict[str, Any]:
        """Soft-delete a knowledge entry, optionally naming what replaces it, from ``line`` (BR-1.1)."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "DELETE", f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}",
            params={**line.params(), **({"superseded_by": superseded_by} if superseded_by else {})},
        )
        response.raise_for_status()
        return response.json()

    async def supersede_knowledge(
        self, project_id: str, fqn: str, superseded_by_fqn: str, reason: str, *, line: WriterLine,
    ) -> dict[str, Any]:
        """Declare that ``fqn`` has been replaced by ``superseded_by_fqn``, from ``line`` (BR-1.1)."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "POST",
            f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}/supersede",
            json={"superseded_by_fqn": superseded_by_fqn, "reason": reason}, params=line.params(),
        )
        response.raise_for_status()
        return response.json()

    async def move_knowledge(
        self, project_id: str, fqn: str, anchors: list[dict[str, str]], chosen_line: str = "",
    ) -> dict[str, Any]:
        """Move an entry onto ``anchors`` measured from the caller's tree (ADR-116), or a held entry's chosen line."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}/move",
            json={"anchors": anchors, "chosen_line": chosen_line},
        )
        response.raise_for_status()
        return response.json()

    async def restore_knowledge(self, project_id: str, fqn: str, *, line: WriterLine) -> dict[str, Any]:
        """Restore a soft-deleted knowledge entry, from the writer's ``line`` (BR-1.1)."""
        encoded_fqn = quote(fqn, safe="/:")
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/knowledge/{encoded_fqn}/restore", params=line.params(),
        )
        response.raise_for_status()
        return response.json()

    async def list_knowledge(
        self, project_id: str, entry_type: str | None = None,
        *,
        include_deleted: bool = False,
        name_match: str = "",
        tags: list[str] | None = None,
        tags_all: list[str] | None = None,
        since: str = "",
        limit: int = 0,
        offset: int = 0,
        line: ReaderLine = NO_LINE,
        include_drafts: bool = False,
        exclude_ticket_history: bool = False,
        line_unmeasured: bool = False,
    ) -> dict[str, Any]:
        """List knowledge entries with optional filters and pagination.

        ``line`` is where the reader stands — branch, repository, stand and base, sent as the query a
        read takes (`ReaderLine.params`); the default says nothing, which reads the base layer.

        ``include_drafts`` widens the listing onto the provisional layer (AM-6.1). It is the
        only read that may: knowledge DELIVERY keeps the guard unconditionally, because an
        unreviewed machine proposal reaching an agent as trusted context is the failure that
        layer exists to prevent. ``exclude_ticket_history`` leaves out what a ticket's
        distillation wrote, and the answer counts it in ``ticket_history_hidden`` (CD-1).
        ``line_unmeasured``: only entries whose writer's branch was not measured, held ones among them (HK-D25).
        """
        params: dict[str, str] = line.params()
        if entry_type:
            params["type"] = entry_type
        if include_deleted:
            params["include_deleted"] = "true"
        if name_match:
            params["name_match"] = name_match
        if tags:
            params["tags"] = ",".join(tags)
        if tags_all:
            params["tags_all"] = ",".join(tags_all)
        if since:
            params["since"] = since
        if limit > 0:
            params["limit"] = str(limit)
        if offset > 0:
            params["offset"] = str(offset)
        if include_drafts:
            params["include_drafts"] = "true"
        if exclude_ticket_history:
            params["exclude_ticket_history"] = "true"
        params.update(dict.fromkeys(("include_held", "only_line_unmeasured"), "true") if line_unmeasured else {})
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/knowledge",
            params=params or None,
        )
        response.raise_for_status()
        return response.json()

    async def merge_knowledge(self, project_id: str, data: dict[str, Any], *, line: WriterLine) -> dict[str, Any]:
        """Merge multiple knowledge entries into one, from the writer's ``line`` (BR-1.1)."""
        response = await self._request(
            "POST", f"/api/v1/projects/{project_id}/knowledge/merge",
            json=data, params=line.params(),
        )
        response.raise_for_status()
        return response.json()

    async def find_similar_knowledge(
        self, project_id: str, query: str,
        *, limit: int = 5, bar: Literal["duplicate", "relevance"] = "duplicate", line: ReaderLine,
    ) -> dict[str, Any]:
        """Find knowledge entries semantically similar to query text, as the reader's ``line`` sees them (BR-4.5b).

        ``bar`` names what "similar" means; the gateway reads it on the scale of the model that
        answered and returns that ``model`` beside the scores (ADR-199). A cosine is never sent:
        the caller cannot know which model will answer.
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/knowledge-similar",
            params={"q": query, "limit": str(limit), "bar": bar, **line.params()},
        )
        response.raise_for_status()
        return response.json()


class _SearchMixin:
    """Search and query API endpoints."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def code_search(
        self,
        project_id: str,
        query: str,
        *,
        glob: str = "*.py",
        limit: int = 50,
        context_lines: int = 0,
        regex: bool = False,
        case: str = "smart",
        max_matches_per_file: int = 10,
    ) -> dict[str, Any]:
        """Search for text in project source files."""
        params: dict[str, str] = {
            "q": query,
            "glob": glob,
            "limit": str(limit),
            "context_lines": str(context_lines),
            "regex": "true" if regex else "false",
            "case": case,
            "max_matches_per_file": str(max_matches_per_file),
        }
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/code-search",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def search_entities(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 30,
        label: str = "",
        filters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Search entities by name/FQN text matching, optionally filtered."""
        params: dict[str, str] = {"q": query, "limit": str(limit)}
        if label:
            params["label"] = label
        if filters:
            params.update(filters)
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/search",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def semantic_search(
        self,
        project_id: str,
        query: str,
        *,
        collection: str = "all",
        limit: int = 10,
        label: str = "",
        line: ReaderLine,
    ) -> dict[str, Any]:
        """Search entities via vector/semantic search (Qdrant); knowledge as the reader's ``line`` sees it (BR-4.5b).

        `label` filters on the node label stored in the vector payload. Omitted when empty
        rather than sent as `""`: the payload is matched on equality, so an empty value
        would match nothing and every unfiltered search would come back empty.
        """
        params: dict[str, str] = {"q": query, "limit": str(limit), **line.params()}
        if collection != "all":
            params["collection"] = collection
        if label:
            params["label"] = label
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/semantic-search",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def token_search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 30,
        collection: str = "all",
        line: ReaderLine,
    ) -> dict[str, Any]:
        """Whole-token search over identifier tokens (AM-13.2); knowledge as the reader's ``line`` sees it.

        The path between literal `grep_code` and semantic search: the query is split into words
        the way the writer split identifiers, so `find_by_user_id` reaches `findByUserId` —
        measured 0.000 lexically against 1.000 here on the corpus written for it.

        Every word must match, which is why this is a BACKOFF rather than a peer: on prose it
        finds nothing, and on the identifier case the lexical path finds nothing.

        ``collection`` narrows it to one store. Needed because the graph's entity search can
        answer for CODE and can never answer for knowledge — knowledge entries carry a title,
        not a name, and are not in the entity index at all. A caller who has already had a code
        answer still has no knowledge answer, and asking for both again would re-rank the code
        rows it already has.
        """
        params = {"q": query, "limit": str(limit), **line.params()}
        if collection != "all":
            params["collection"] = collection
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/token-search",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def query(
        self,
        project_id: str,
        question: str,
        *,
        line: ReaderLine,
    ) -> dict[str, Any]:
        """Send an architectural question; its knowledge rows are what the asker's ``line`` sees (BR-4.5b)."""
        response = await self._request(
            "POST",
            "/api/v1/query",
            json={"project_id": project_id, "question": question, **_line_body(line)},
        )
        response.raise_for_status()
        return response.json()


class _StackMixin:
    """Technology stack API endpoints."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def get_technologies(self, project_id: str) -> dict[str, Any]:
        """Get detected technology stack for a project."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/technologies"
        )
        response.raise_for_status()
        return response.json()

    async def get_stack_guidance(
        self,
        project_id: str,
        focus: str | None = None,
    ) -> dict[str, Any]:
        """Get expert guidance for the project's technology stack."""
        params: dict[str, str] = {}
        if focus:
            params["focus"] = focus
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/technologies/guide",
            params=params or None,
        )
        response.raise_for_status()
        return response.json()


class _ReflectionMixin:
    """Reflection tool context-fetching endpoints (Stage 2).

    Reuses existing API endpoints to gather live context for
    Jinja2 prompt rendering. Each method returns a dict ready
    for template variable injection.
    """

    _request: Any  # provided by _AuthenticatedClientBase

    async def get_reflection_context(
        self,
        project_id: str,
        *,
        include_conventions: bool = True,
        include_smells: bool = True,
        edited_files: Sequence[str] = (),
        smells_limit: int = 0,
    ) -> dict[str, Any]:
        """Batch-fetch live context for reflection prompt rendering.

        Makes parallel requests to existing endpoints and merges the
        results into a single context dict for Jinja2 templates.

        The cap is the RENDERER's (`reflection_core.MAX_SMELLS`), passed in rather than decided
        here: this method is the transport, and a budget it invented would be a second answer to a
        question the template already answers. `0` means "no cap", which is what a caller that
        renders everything asks for.

        Asking for the page the renderer keeps is not a nicety. Measured 2026-10-16 on keycloak:
        the unbounded problem listing is 4.3 MB and 7.3 s for 7 125 rows, of which the checkpoint
        renders 15. The Stop hook waits 8 s for the lot. Knowledge entries are not fetched at all:
        the checklist renders none.
        """
        import asyncio  # noqa: PLC0415

        context: dict[str, Any] = {}
        tasks: dict[str, Any] = {}

        if include_conventions:
            tasks["conventions"] = self._request(
                "GET", f"/api/v1/projects/{project_id}/conventions"
            )
        if include_smells:
            smell_params: dict[str, str] = {}
            if smells_limit:
                smell_params["limit"] = str(smells_limit)
            # The files the caller edited, so the problems of every OTHER file never cross the
            # wire. The gateway resolves them to the spellings the project stores; sending them
            # is not the same as filtering here, which is why the answer says whether it did
            # (`filtered_to_paths`) instead of leaving the reader to assume it.
            paths = [path for path in dict.fromkeys(edited_files) if path]
            if paths:
                smell_params["paths"] = ",".join(paths)
            tasks["smells"] = self._request(
                "GET", f"/api/v1/projects/{project_id}/smells",
                params=smell_params or None,
            )
        # The project row, for the checks somebody recorded for THIS project. It rides with the
        # other two rather than in a call of its own: the renderer pays the slowest of the
        # parallel set, and this one is a single state-service row. A template may name a command
        # only from here — see `mcp_server.project_checks`.
        tasks["project"] = self._request("GET", f"/api/v1/projects/{project_id}")

        if not tasks:
            return context

        results = await asyncio.gather(
            *tasks.values(), return_exceptions=True,
        )

        for key, result in zip(tasks.keys(), results, strict=True):
            # ``asyncio.gather(..., return_exceptions=True)`` may yield
            # BaseException (CancelledError pre-3.13, KeyboardInterrupt);
            # broaden the guard so pyright narrows correctly.
            if isinstance(result, BaseException):
                logger.warning("reflection context fetch '%s' failed: %s", key, result)
                context[key] = []
                continue
            try:
                result.raise_for_status()
                data = result.json()
            except Exception:
                logger.warning("reflection context parse '%s' failed", key, exc_info=True)
                context[key] = []
                continue

            # Normalize shapes for template consumption
            if key == "conventions":
                context.update(_rules_context(data))
            elif key == "smells":
                context["smells"] = data.get("smells", data if isinstance(data, list) else [])
                context["smells_in_area"] = context["smells"]
                # The envelope's own counts, carried through because the rows are now a PAGE:
                # counted by its length, a page of 15 reports "15 of 15" for a project with
                # 7 125 problems. Absent (an older gateway mid-restart) stays absent, and
                # `compact_context` counts what arrived rather than printing a zero.
                if isinstance(data, dict):
                    for key_from_envelope in ("total", "by_severity", "filtered_to_paths"):
                        if key_from_envelope in data:
                            context[f"smells_envelope_{key_from_envelope}"] = data[key_from_envelope]
            elif key == "project":
                project = data if isinstance(data, dict) else {}
                commands, evidence = recorded_checks(project.get("settings"))
                # Absent stays absent. An empty list would still be falsy in the template, but
                # the key's absence is what says "nobody recorded any" to anything that reads
                # the context itself, and a failed fetch above lands here as `[]` too.
                if commands:
                    context["check_commands"] = commands
                if evidence:
                    context["check_commands_evidence"] = evidence

        return context



def _line_body(line: ReaderLine) -> dict[str, str]:
    """The body fields a vector question states its asker's line in — the gateway's `AskerLine` names."""
    return {"branch": line.branch, "repo": line.repo_id, "base": line.base, "task_id": line.task_id}


def _without_operator_deleted(conventions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The listing an agent may be shown: what an operator deleted is not there at all.

    Judged by the one shared predicate (`ai_council_shared.convention_state`) the listing's own
    counts and the Conventions page use, so the rules an agent sees and the rules the page counts
    as the book cannot drift apart. A rule switched off or retired by policy stays: it is still in
    the book, and the tool that prints it says which (`conventions_tool._standing`).
    """
    return [c for c in conventions if not is_operator_deleted(c)]


def _rules_context(data: object) -> dict[str, list[dict[str, Any]]]:
    """The reflection context's two rule lists, both of rules in force (`_in_force`).

    Every template renders them as THE project's rules, so neither may hold one that is not.
    """
    rules = (data.get("conventions") or []) if isinstance(data, dict) else []
    in_force = [c for c in rules if _in_force(c)]
    return {
        "conventions": in_force,
        "must_conventions": [c for c in in_force if c.get("severity") == "must"],
    }


def _in_force(convention: dict[str, Any]) -> bool:
    """Whether this rule may be presented to an agent as one of the project's rules.

    Every reflection template renders what this keeps as the project's rules — "Applicable
    Conventions", "Rules This Project Has Recorded", the checkpoint's `[MUST]` list. The gap
    shipped twice. The checkpoint listed a rule its owner had soft-deleted on 2026-08-21 under
    `[MUST]` in every session for four days (AF-352, found by set difference: one session held
    the 67 names it delivered, another a live count of 66 `enabled AND must`). That fix narrowed
    the `[MUST]` list alone, so the other templates went on delivering deleted, retired and
    switched-off rules whole until 2026-10-23.

    `enabled` is the whole test, because every way out of force flips it: a delete, a policy
    retirement, a switch. `deleted_at` is deliberately NOT read: a restore keeps it as history,
    so a rule carrying it may be live — the AF-352 predicate read it and dropped every restored
    MUST rule from the checkpoint.

    This predicate exists only because a DELIVERY reads an OPERATOR listing. The listing is right
    to carry rules out of force — `LIST_CONVENTIONS_CYPHER` says so at its projection, so an
    operator can find and restore what they removed — and every purpose-built delivery query in
    graph-service already filters `enabled: 'true'`, which is why the hook's
    `conventions/project-scope` was never affected. The narrowing therefore belongs at this
    consumer, and it must NOT be pushed down into the listing: that would fix the checklist by
    breaking the screen a person uses to repair it.
    """
    # `enabled` is a BOOL at this hop and a string in Neo4j; the gateway schema converts.
    # Absent is treated as enabled, matching `ConventionResponse`'s own default — an older
    # payload that predates the field must not have every rule silently dropped.
    return convention.get("enabled") is not False

class _EnforcementMixin:
    """Enforcement tool API endpoints (Stage 1)."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def context_delivery_limits(self) -> dict[str, Any]:
        """The caller's own Context delivery limits (ADR-149): what their hooks may add unasked."""
        response = await self._request("GET", "/api/v1/profile/context-delivery")
        response.raise_for_status()
        return response.json()

    async def brief_me_on(
        self,
        project_id: str,
        target: str,
        *,
        scope: str = "edit",
        entity_conventions_only: bool = False,
        line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Get comprehensive context before working with a target, read from the caller's ``line``."""
        response = await self._request(
            "POST",
            "/api/v1/brief-me-on",
            json={
                "project_id": project_id,
                "target": target,
                "scope": scope,
                "entity_conventions_only": entity_conventions_only,
                "branch": line.branch, "repo": line.repo_id, "base": line.base,
            },
        )
        response.raise_for_status()
        return response.json()

    async def check_conventions_before_editing(
        self,
        project_id: str,
        paths: list[str],
        *,
        intent: str = "",
        line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Check applicable conventions before editing files, read from the caller's ``line``."""
        response = await self._request(
            "POST",
            "/api/v1/check-conventions",
            json={
                "project_id": project_id,
                "paths": paths,
                "intent": intent,
                "branch": line.branch, "repo": line.repo_id, "base": line.base,
            },
        )
        response.raise_for_status()
        return response.json()

    async def find_similar_implementations(
        self,
        project_id: str,
        description: str,
        *,
        entity_type: str = "",
        limit: int = 10,
        line: ReaderLine,
    ) -> dict[str, Any]:
        """Find similar implementations via semantic search; knowledge as the asker's ``line`` sees it (BR-4.5b)."""
        body: dict[str, Any] = {
            "project_id": project_id,
            "description": description,
            "limit": limit,
            **_line_body(line),
        }
        if entity_type:
            body["entity_type"] = entity_type
        response = await self._request(
            "POST",
            "/api/v1/find-similar",
            json=body,
        )
        response.raise_for_status()
        return response.json()


class _TaskWorkspaceMixin:
    """Task workspace diff + enrichment endpoints (T-WD-007/009, ADR-034).

    Both methods support ``If-None-Match`` so a tool that polls in a
    short window (e.g. brief_me_on_diff fetching enrichment alongside
    get_task_diff) gets a 304-equivalent response without re-shipping
    the body.  The gateway answers with ``not_modified=true`` and a
    stripped body — callers handle that explicitly.
    """

    _request: Any  # provided by _AuthenticatedClientBase

    async def get_task_diff(
        self,
        task_id: str,
        *,
        include_untracked: bool = True,
        base_commit: str = "",
        if_none_match: str = "",
    ) -> dict[str, Any]:
        """Fetch the working-tree diff for a workspace task."""
        params = {
            "include_untracked": "true" if include_untracked else "false",
        }
        if base_commit:
            params["base_commit"] = base_commit
        headers = {}
        if if_none_match:
            headers["If-None-Match"] = if_none_match
        response = await self._request(
            "GET",
            f"/api/v1/tasks/{quote(task_id, safe='')}/diff",
            params=params,
            headers=headers,
        )
        response.raise_for_status()
        return response.json()

    async def get_task_diff_enrichment(
        self,
        task_id: str,
        *,
        if_none_match: str = "",
    ) -> dict[str, Any]:
        """Fetch the per-file FQN bindings + applicable conventions."""
        headers = {}
        if if_none_match:
            headers["If-None-Match"] = if_none_match
        response = await self._request(
            "GET",
            f"/api/v1/tasks/{quote(task_id, safe='')}/diff/enrichment",
            headers=headers,
        )
        response.raise_for_status()
        return response.json()

    async def run_task_analysis(self, task_id: str) -> dict[str, Any]:
        """Trigger a task-local L1-L10 pre-merge analysis (T11.5.c.3.c).

        Fire-and-forget — the gateway returns ``202`` with the
        deterministic ``workflow_id``; the report lands asynchronously
        and is read back via :meth:`get_task_analysis_report`.
        """
        response = await self._request(
            "POST",
            f"/api/v1/tasks/{quote(task_id, safe='')}/analysis",
        )
        response.raise_for_status()
        return response.json()

    async def get_task_analysis_report(self, task_id: str) -> dict[str, Any]:
        """Read the latest cached task-local analysis report (T11.5.c.3.c).

        Returns ``{"status": "not_found"}`` when no analysis has run for
        the task yet (the gateway answers ``404``) — a normal, expected
        state the caller surfaces as "run analysis first", NOT an error.
        Any other non-2xx still raises.
        """
        response = await self._request(
            "GET",
            f"/api/v1/tasks/{quote(task_id, safe='')}/analysis",
        )
        if response.status_code == 404:  # noqa: PLR2004 — no report yet
            return {"status": "not_found"}
        response.raise_for_status()
        return response.json()


class _TicketMixin:
    """Ticket projection read endpoints (ADR-056, phase 3-MCP).

    Read-only proxies onto the api-gateway ticket projection routes under
    ``/projects/{project_id}/tickets``. ticketing-service writes the
    ``:Ticket`` graph nodes (as analysis-worker writes ``:Finding``); these
    methods just read the projection back for the ticket MCP tools. Sync
    state (watermark/cursor) lives in Postgres and is NOT exposed here — the
    graph projection is denormalized read data only.
    """

    _request: Any  # provided by _AuthenticatedClientBase

    async def list_tickets(
        self,
        project_id: str,
        *,
        source_id: str = "",
        limit: int = 200,
    ) -> dict[str, Any]:
        """List ``:Ticket`` nodes for a project (newest first).

        The projection carries ``subject`` but not ``description`` (that is
        detail-only); callers that need full bodies fetch :meth:`get_ticket`.
        """
        params: dict[str, str] = {"limit": str(limit)}
        if source_id:
            params["source_id"] = source_id
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/tickets", params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_ticket(
        self, project_id: str, external_id: str,
    ) -> dict[str, Any]:
        """Fetch one ``:Ticket`` node in full (``description`` included).

        Returns ``{"status": "not_found"}`` when the gateway answers ``404``
        (no such ticket in the projection yet) — a normal, expected state the
        caller surfaces as "ticket not found", NOT an error. Any other non-2xx
        still raises.
        """
        encoded = quote(external_id, safe="")
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/tickets/{encoded}",
        )
        if response.status_code == 404:  # noqa: PLR2004 — projection has no such ticket
            return {"status": "not_found"}
        response.raise_for_status()
        return response.json()

    async def get_ticket_links(
        self,
        project_id: str,
        *,
        entity_fqns: list[str] | None = None,
        external_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """`(Ticket)-[:MENTIONS]->(code)` in either direction (AF-69).

        Returns ``{"code": [...], "tickets": [...]}``. Asking about nothing returns two
        empty lists rather than the project, so a caller that resolved no entities does
        not accidentally ask for everything.
        """
        params: list[tuple[str, str]] = [
            *(("fqn", value) for value in (entity_fqns or [])),
            *(("external_id", value) for value in (external_ids or [])),
        ]
        if not params:
            return {"code": [], "tickets": []}
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/ticket-links", params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_ticket_advice(
        self, project_id: str, external_id: str, *, plan: str = "",
    ) -> dict[str, Any]:
        """Advice for one ticket, computed by rag-service from the graph (AF-70).

        Same ``not_found`` contract as :meth:`get_ticket`. The payload is the report
        rag-service produced, unreshaped: this method and the ticket screen render the
        same sections, and a projection here would be one more place to drop one.
        """
        encoded = quote(external_id, safe="")
        params = {"plan": plan} if plan else None
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/tickets/{encoded}/advice",
            params=params,
        )
        if response.status_code == 404:  # noqa: PLR2004 — projection has no such ticket
            return {"status": "not_found"}
        response.raise_for_status()
        return response.json()


class _HookDeliveryMixin:
    """What the hook routes read (`mcp_server.hook_delivery`)."""

    _request: Any  # provided by _AuthenticatedClientBase

    async def project_scope_conventions(self, project_id: str) -> object:
        """The project's rules in force, as the hooks deliver them (`conventions/project-scope`).

        Returned as decoded; the renderer judges whether it is a rulebook at all.
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/conventions/project-scope"
        )
        response.raise_for_status()
        return response.json()

    async def context_for_path(self, project_id: str, query: list[tuple[str, str]]) -> object:
        """What the gateway knows about one file (`context-for-path`), asked with the hook's own query.

        ``{}`` when it answers with no body — a file it knows nothing about. Otherwise returned as
        decoded; the route judges whether it is a context at all.
        """
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/context-for-path", params=query,
        )
        response.raise_for_status()
        return response.json() if response.content else {}


class AsyncHTTPClient(
    _AuthenticatedClientBase,
    _ProjectsMixin,
    _GraphMixin,
    _QualityMixin,
    _SearchMixin,
    _StackMixin,
    _EnforcementMixin,
    _ReflectionMixin,
    _TaskWorkspaceMixin,
    _TicketMixin,
    ReviewMixin,
    DefectsMixin,
    _HookDeliveryMixin,
):
    """Async HTTP client for communicating with the API Gateway.

    Combines authenticated transport with domain-specific API groups:
    - Projects & analysis (_ProjectsMixin)
    - Graph, entities & usages (_GraphMixin)
    - Quality, architecture & dependencies (_QualityMixin)
    - Search & query (_SearchMixin)
    - Technology stack (_StackMixin)
    - Enforcement tools (_EnforcementMixin)
    - Reflection context (_ReflectionMixin)
    - Task workspace diff/analysis (_TaskWorkspaceMixin)
    - Ticket projection reads (_TicketMixin, ADR-056)
    """

    # --- Project deployment section (manifest + secret metadata) ---

    async def update_project_settings(
        self, project_id: str, settings: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge a patch into the project's settings (top-level key merge)."""
        response = await self._request(
            "PATCH", f"/api/v1/projects/{project_id}/settings",
            json={"settings": settings},
        )
        response.raise_for_status()
        return response.json()

    async def list_deployment_secrets(self, project_id: str) -> dict[str, Any]:
        """Metadata for the project's deployment secrets — never their values."""
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/deployment/secrets",
        )
        response.raise_for_status()
        return response.json()

    async def upsert_deployment_secret(
        self,
        project_id: str,
        *,
        kind: str,
        name: str,
        target_path: str = "",
        description: str = "",
        value: str = "",
        value_unchanged: bool = False,
    ) -> dict[str, Any]:
        """Create or edit one deployment secret.

        Agents only ever call this with ``value_unchanged=True`` — recording a
        path a run has proved. Supplying a value is a human action performed in
        the settings screen.
        """
        response = await self._request(
            "PUT", f"/api/v1/projects/{project_id}/deployment/secrets",
            json={
                "kind": kind,
                "name": name,
                "target_path": target_path,
                "description": description,
                "value": value,
                "value_unchanged": value_unchanged,
            },
        )
        response.raise_for_status()
        return response.json()

    async def report_agent_impediment(
        self,
        *,
        reported_by: str,
        project_id: str,
        subject: str,
        could_not: str,
        worked_around: str,
        would_unblock: str,
    ) -> dict[str, Any]:
        """Record what an agent says it could not do (ADR-055).

        Deliberately tolerant of empty fields all the way down: the report
        worth the most is from an agent too stuck to describe its situation
        well, and a validation error here would drop exactly that one.
        """
        response = await self._request(
            "POST", "/api/v1/agent-impediments/reports",
            json={
                "reported_by": reported_by,
                "project_id": project_id,
                "subject": subject,
                "could_not": could_not,
                "worked_around": worked_around,
                "would_unblock": would_unblock,
            },
        )
        response.raise_for_status()
        return response.json()
