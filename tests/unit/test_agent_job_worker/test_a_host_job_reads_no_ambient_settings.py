"""A host job's behaviour comes from its argv, never from the host's own config.

`claude` loads a settings hierarchy unless told otherwise: the user's
`~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR`), `settings.local.json`, and
the project-level `.claude/settings.local.json` sitting in its CWD. Those files
carry `hooks` — arbitrary shell commands — and `permissions.allow`, which
claude-bridge measured as pre-approving a tool BEFORE its own gate runs.

Two facts about this worker, both measured on the tree rather than assumed:

    every existing job's CWD    tempfile.mkdtemp() or the staging dir
                                -> no analysed repository's settings reach one TODAY
    --setting-sources           absent from build_agent_argv
                                -> the HOST OPERATOR's settings do reach every job

Review is the job that breaks the first line: its CWD must be a clone of the
repository under review, which puts that repository's own `.claude` files into
the hierarchy. Closing the ambient sources before that job exists is the point —
afterwards it is a change made under pressure, on a path that already runs.

The jobs need nothing from those files: MCP comes from `--mcp-config`, the model
from `--model`, the tool surface from `--allowedTools`. So unlike the chat, which
re-injects hooks through a controlled `--settings`, this runner simply stops
reading them.
"""

from __future__ import annotations

import pytest
from agent_job_worker.agent_runner import build_agent_argv

_TOOLS = "Read,mcp__ai-council__store_knowledge"


def _argv(**overrides: str) -> list[str]:
    kwargs: dict[str, str] = {
        "claude_binary": "claude", "model": "claude-sonnet-5",
        "mcp_config_path": "", "allowed_tools": "",
    }
    kwargs.update(overrides)
    return build_agent_argv(**kwargs)  # type: ignore[arg-type]


def _flag_value(argv: list[str], flag: str) -> str | None:
    """The value following `flag`, or None when the flag is absent.

    Reads the PAIR rather than asking whether the string appears: a flag whose
    value drifted away from it is the failure this is written against, and
    `"--setting-sources" in argv` cannot see that.
    """
    if flag not in argv:
        return None
    index = argv.index(flag)
    return argv[index + 1] if index + 1 < len(argv) else None


@pytest.mark.parametrize(
    ("posture", "overrides"),
    [
        ("one-shot text, no tools", {}),
        ("job with tools", {"allowed_tools": _TOOLS}),
        ("job with tools and MCP", {"allowed_tools": _TOOLS, "mcp_config_path": "/tmp/m.json"}),
    ],
)
def test_every_posture_loads_no_ambient_settings(
    posture: str, overrides: dict[str, str],
) -> None:
    """Both postures, because a leak closed on one of two is not closed.

    The value must be present and EMPTY. An absent flag reads the hierarchy; a
    flag with no value would consume the next argument as its own.
    """
    assert _flag_value(_argv(**overrides), "--setting-sources") == "", posture


def test_the_existing_pins_survive() -> None:
    """The positive control.

    Every assertion above passes on an argv builder that returned only
    `["claude", "-p", "--setting-sources", ""]`. This is the row that notices.
    """
    argv = _argv(allowed_tools=_TOOLS, mcp_config_path="/tmp/m.json")
    assert "--strict-mcp-config" in argv
    assert _flag_value(argv, "--allowedTools") == _TOOLS
    assert _flag_value(argv, "--mcp-config") == "/tmp/m.json"


def test_the_no_tools_posture_still_grants_no_tools() -> None:
    """`--allowedTools` absent means the CLI's no-tools surface. Adding the
    isolation flag must not accidentally introduce one."""
    argv = _argv()
    assert "--allowedTools" not in argv
    assert "--mcp-config" not in argv
    assert "--permission-mode" not in argv


def test_what_this_isolation_does_not_claim() -> None:
    """Stated as a test so the limit travels with the code, not with a report.

    `--setting-sources ""` stops the CLI loading the settings FILES. The runner still
    reads that file's `env` block ITSELF (`ai_council_shared.host_claude`) and hands it
    to the child, because the gateway and the model live there and a job must run the
    model the operator's CLI runs. What the flag keeps out is the executable half —
    hooks and `permissions.allow` — and the reader never touches it. The child's
    environment is therefore built, not inherited whole; Council's own keys from the
    file are dropped (`test_the_host_jobs_use_the_clis_model_and_gateway.py`).

    The open question this docstring used to carry — whether an ambient
    `permissions.allow` could widen `--allowedTools` under `bypassPermissions` —
    was ANSWERED on 2026-09-09, and worse than guessed: under that mode the
    allowlist constrains nothing at all, ambient settings or not. The bypass is
    gone; `test_the_tool_surface_is_closed` in
    `test_the_allowlist_only_binds_under_a_checking_permission_mode.py` is what
    holds the replacement.
    """
    argv = _argv(allowed_tools=_TOOLS)
    assert not any(a.startswith("--env") for a in argv)
