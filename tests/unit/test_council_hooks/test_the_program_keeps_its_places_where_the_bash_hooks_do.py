"""The hook program keeps its state where the bash hooks kept it (HK invariant 4, ADR-123) — all
but its log, which lies in the hooks root (owner's decision HK-D17).

Machines that ran the bash hooks hold their state and their MCP session markers in those places, and
the program reads them there. The log was one file in the machine's shared `/tmp`, where the first
user's file kept every other user's lines out; it now lies in each person's own hooks root.
The bash hooks are gone, so their places are known answers
here — this machine's uid and a stand-in HOME, so a default that follows HOME is told from one that
does not — and a place the program adds is named here when it is added.

What it does not see: Windows, where no bash hooks ever kept state the program must find — its
places there are `%TEMP%` and `%USERPROFILE%\\.claude\\hooks` (`council-hooks/src/places.rs`).
"""
from __future__ import annotations

import os

import pytest

from tests.council_hooks_program import places
from tests.hook_invocation_gate import HOME_MARK


def _defaults(home: str) -> dict[str, str]:
    """The program's defaults with no place overridden — the shared ones, on purpose."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("AI_COUNCIL_")}
    env["HOME"] = home
    return {name: os.path.normpath(value) for name, value in places(env)["defaults"].items()}


@pytest.mark.hook_reads_a_shared_default
def test_every_place_of_the_program_is_where_the_bash_hooks_kept_it() -> None:
    uid = os.getuid()
    kept = {
        "AI_COUNCIL_STATE_ROOT": f"/tmp/.ai-council-state-{uid}",
        "AI_COUNCIL_SESSION_MARKER_DIR": f"/tmp/.ai-council-mcp-sessions-{uid}",
        "AI_COUNCIL_HOOK_LOG_FILE": f"{HOME_MARK}/.claude/hooks/ai-council-hooks.log",
        "AI_COUNCIL_HOOKS_ROOT": f"{HOME_MARK}/.claude/hooks",
    }
    assert _defaults(HOME_MARK) == kept
    assert _defaults("/elsewhere")["AI_COUNCIL_HOOKS_ROOT"] == "/elsewhere/.claude/hooks", "the hooks root follows HOME"


@pytest.mark.hook_reads_a_shared_default
def test_the_log_follows_a_hooks_root_moved_by_its_variable(tmp_path: os.PathLike[str]) -> None:
    env = {"PATH": os.environ["PATH"], "HOME": HOME_MARK, "AI_COUNCIL_HOOKS_ROOT": os.fspath(tmp_path)}
    assert places(env)["resolved"]["AI_COUNCIL_HOOK_LOG_FILE"] == os.path.join(tmp_path, "ai-council-hooks.log")


@pytest.mark.hook_reads_a_shared_default
def test_a_place_set_in_the_environment_is_where_the_program_resolves_it(tmp_path: os.PathLike[str]) -> None:
    env = {"PATH": os.environ["PATH"], "AI_COUNCIL_STATE_ROOT": os.fspath(tmp_path)}
    assert places(env)["resolved"]["AI_COUNCIL_STATE_ROOT"] == os.fspath(tmp_path)
