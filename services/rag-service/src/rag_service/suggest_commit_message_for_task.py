"""Council-side glue for the «Generate Message» click (T8.2.b.3.b).

Combines the three rag-service helpers built in isolation:

  * `dispatch_get_diff_via_workspace` (T-WD-011) — fetches the
    working-tree diff via ``task-workspace-service.GetTaskDiff`` so
    repeat clicks ride the Redis cache instead of round-tripping the
    agent.  Replaced direct ``dispatch_get_diff`` (T8.2.b.3.a) — the
    legacy helper still exists for callers that want unmediated
    agent-gateway dispatch (no current consumers).
  * `assemble_commit_message_prompt` (T8.2.b.1) — fetches the project
    `commit-message-format` convention from graph-service (with
    fallback) and builds the one-shot prompt around the diff.
  * `dispatch_suggest_commit_message` (T8.2.b.2) — ships the prompt
    to the agent's runner and returns the LLM-produced commit-message
    text.

The glue itself owns no domain logic. Its only contract is:

  1. **Orchestration order** — diff first; prompt second (depends on
     diff); LLM dispatch third (depends on prompt). Each await is
     sequential, which also enforces fail-fast: a missing diff or an
     unreachable agent-gateway never costs an LLM round-trip.
  2. **Exception propagation** — each helper's exception type is
     **passed through unchanged** so the api-gateway endpoint
     (T8.2.b.4) can map distinct categories to distinct HTTP statuses:
     `GetDiffDispatchError` → 502/503, `ValueError` from the empty-diff
     builder → 400, `CommitMessageDispatchError` → 502/503.

All three callables are injectable for testing. Production defaults
are the actual module-level functions, imported at module load time.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from rag_service.commit_prompt_assembler import assemble_commit_message_prompt
from rag_service.dispatch_commit_message import dispatch_suggest_commit_message
from rag_service.dispatch_get_diff_via_workspace import (
    dispatch_get_diff_via_workspace,
)

# Each callable's signature is its public contract — we accept **kwargs
# in the type aliases here so the glue can route arguments by name
# without coupling to every parameter the helper might add later.
_AsyncStrCallable = Callable[..., Awaitable[str]]


async def suggest_commit_message_for_task(
    *,
    vm_id: str,
    task_id: str,
    project_id: str,
    provider: str,
    model: str,
    caller_user_id: str = "",
    include_untracked: bool = True,
    paths: tuple[str, ...] | list[str] | None = None,
    get_diff: _AsyncStrCallable | None = None,
    assemble_prompt: _AsyncStrCallable | None = None,
    dispatch: _AsyncStrCallable | None = None,
) -> str:
    """Run the «Generate Message» orchestration end-to-end.

    Args:
        vm_id: Target VM (matches the agent's JWT vm_id claim).
        task_id: Task whose stand directory the agent should diff.
        project_id: AI Council project id (the task's parent project).
            Used by the assembler to fetch the right convention text.
        provider: Vendor backend selector — "claude-code" / "codex" /
            "gemini". Threaded into the dispatcher.
        model: Model id within the provider (e.g. "sonnet"). Empty
            string means «use runner default».
        caller_user_id: Authenticated user id, forwarded to the
            assembler so per-user draft conventions filter correctly.
        include_untracked: Whether the diff should include untracked
            files as synthetic `new file` blocks. Default True for the
            workspace-task model — AI runners create new files.
        get_diff / assemble_prompt / dispatch: Test injection points.
            Default to the real module-level functions.

    Returns:
        The LLM-produced commit-message text (whitespace stripped, any
        wrapping triple-backtick fence already removed by the runner-
        core extractor — see `claude_bridge.commit_message`).

    Raises:
        GetDiffDispatchError: agent-side or transport failure on the
            diff fetch — orchestrator should map to 502/503.
        ValueError: working tree was clean, so the assembler refuses
            to build a prompt for an empty diff — map to 400 «no
            changes to commit».
        CommitMessageDispatchError: agent-side or transport failure on
            the LLM dispatch — orchestrator should map to 502/503.
    """
    _get_diff = get_diff or dispatch_get_diff_via_workspace
    _assemble = assemble_prompt or assemble_commit_message_prompt
    _dispatch = dispatch or dispatch_suggest_commit_message

    # SuggestCommitMessage drafts a message for the upcoming
    # ``git commit`` — the diff must reflect the operator's per-file
    # selection from the UI, not the broader working tree.  The UI
    # tracks staging client-side and forwards its selection via
    # ``paths``; the agent runs ``git diff [HEAD] -- <paths>`` (no
    # ``--cached`` because nothing is yet ``git add``-ed — staging
    # happens atomically at COMMIT time).  Empty ``paths`` = legacy
    # "everything in working tree" semantics for backward compat.
    diff = await _get_diff(
        vm_id=vm_id,
        task_id=task_id,
        include_untracked=include_untracked,
        paths=tuple(paths or ()),
    )
    prompt = await _assemble(
        project_id=project_id,
        diff=diff,
        caller_user_id=caller_user_id,
    )
    return await _dispatch(
        vm_id=vm_id,
        task_id=task_id,
        prompt=prompt,
        provider=provider,
        model=model,
    )
