"""Read the model names the host's Claude CLI is configured with.

An ACTIVITY on the host worker because the file lives on the host and nowhere else:
the stack's containers have no ``~/.claude`` and no reason to be given one. The
worker reads it as DATA (``ai_council_shared.host_claude``) — the ``env`` block
only, never hooks or permissions — and returns the model names it finds.

**What it does not do.** It returns the names the operator wrote in that file, not
the gateway's catalogue; an id the gateway serves but the file never mentions is
invisible here. It validates nothing against the endpoint. The response carries the
FILE PATH, never a value from its ``env`` block: the gateway credential must not
travel into a workflow's history.
"""

from __future__ import annotations

from ai_council_shared.host_claude import read_host_claude_settings
from ai_council_shared.workflows.claude_models import ClaudeModelOption, ClaudeModels
from temporalio import activity

from agent_job_worker.registry import register_host_activity


@register_host_activity
@activity.defn(name="read_claude_models")
async def read_claude_models() -> ClaudeModels:
    """The models named in the host's ``settings.json``, or why none could be read.

    A missing file is an ordinary answer: the CLI runs without it, so the list is
    empty and there is no reason to report. A malformed one carries its cause.
    """
    settings = read_host_claude_settings()
    return ClaudeModels(
        models=[ClaudeModelOption(id=model, label=model) for model in settings.models],
        source=str(settings.path),
        reason=settings.problem,
    )
