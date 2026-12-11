"""What the caller's own session has been working in, read back from the branch memo.

One route, and it answers only about the caller: every key of the memo carries the account, so
there is nothing here a caller could ask about somebody else.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from api_gateway import branch_memo

router = APIRouter(prefix="/api/v1", tags=["session-memo"])


@router.get("/session-projects")
async def get_session_projects(
    request: Request,
    session_id: str = "",
    tree: str = "",
) -> dict[str, object]:
    """The projects this caller's session (else its working tree) reported readings for.

    Read by mcp-server when a tool is called without `project`: one project answers the call, and
    the tool says it derived it; several are named back and refused; none leaves the old answer,
    the list of projects the caller can see. `source` names the key that answered — `session`,
    `tree`, or "" for nothing.

    What it does not do: check that the caller may still read those projects. A reading was written
    under the caller's own token by a route that required it, at most twelve hours ago; whatever the
    tool then asks of the project goes through that project's own permission check again.
    """
    user_id = str(getattr(request.state, "user_id", "") or "")
    projects, source = await branch_memo.recall_session_projects(session_id, tree, user_id=user_id)
    return {"projects": projects, "source": source}
