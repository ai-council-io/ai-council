"""Neither surface may promise a person something it cannot deliver.

A tool whose contract is "you will be told later" cannot work on EITHER surface:
a workspace turn ends when the worker stops, and a chat turn is a one-shot
process torn down at end-of-turn. Nothing re-invokes either.

That was known, and the door was shut for the workspace only — three separate
times, in three separate mechanisms. The 2026-08-26/27 chat incident is the
fourth instance of the same asymmetry, and the reason this file exists is that
"add the tool to the list" would have produced a fifth.

So the gate does not check a list. It EXECUTES ``build_claude_command`` for both
surfaces and compares what they actually shut, which is the only form that can
catch a tool someone adds to one branch and forgets in the other.
"""

from __future__ import annotations

import pytest
from claude_bridge.chat_policy import ANALYST, ChatPolicy
from claude_bridge.claude_code_runner import (
    _TURN_LIFETIME_UNSAFE_TOOLS,
    TURN_ENDS_WHEN_YOU_STOP,
    build_claude_command,
)
from claude_bridge.config import BridgeSettings


def _disallowed(cmd: list[str]) -> set[str]:
    """The tool names this command actually shuts.

    Read off the BUILT command rather than the source: a grep for the constant
    passes on code that computes the list and then forgets to pass it.
    ``--disallowedTools`` takes a run of values, so collect until the next flag.
    """
    if "--disallowedTools" not in cmd:
        return set()
    out: set[str] = set()
    for token in cmd[cmd.index("--disallowedTools") + 1:]:
        if token.startswith("--"):
            break
        out.add(token)
    return out


def _chat_command() -> list[str]:
    return build_claude_command(
        settings=BridgeSettings(jwt_secret="test-secret"),  # type: ignore[call-arg]
        message="hello",
        project_path="/tmp/proj",
        session_id=None,
        mcp_config_path="",
        policy=ChatPolicy(profile=ANALYST, scratch_dir=""),
    )


def _workspace_command(*, workspace_env_hint: bool = False) -> list[str]:
    """The workspace's command.

    `workspace_env_hint` defaults FALSE on purpose: a workspace turn with no task
    container is the case whose turn-lifetime clause was missing, and a helper
    that always passed True would have hidden it.
    """
    return build_claude_command(
        settings=BridgeSettings(jwt_secret="test-secret"),  # type: ignore[call-arg]
        message="hello",
        project_path="/tmp/proj",
        session_id=None,
        mcp_config_path="",
        dev_mode=True,
        workspace_env_hint=workspace_env_hint,
    )


@pytest.mark.parametrize("tool", _TURN_LIFETIME_UNSAFE_TOOLS)
def test_the_chat_shuts_every_turn_lifetime_tool(tool: str) -> None:
    """THE regression bar for the 2026-08-27 incident.

    Before the fix the chat branch emitted no ``--disallowedTools`` at all, so
    every one of these was live on the surface least able to survive them.
    """
    assert tool in _disallowed(_chat_command())


@pytest.mark.parametrize("tool", _TURN_LIFETIME_UNSAFE_TOOLS)
def test_the_workspace_shuts_every_turn_lifetime_tool(tool: str) -> None:
    assert tool in _disallowed(_workspace_command())


def test_the_two_surfaces_do_not_diverge_on_this_class() -> None:
    """The parity assertion — the point of the whole file.

    A tool added to the shared constant reaches both branches, and a tool shut
    on one surface only fails HERE rather than in production a month later on
    whichever surface was forgotten.
    """
    unsafe = set(_TURN_LIFETIME_UNSAFE_TOOLS)
    chat_shuts = _disallowed(_chat_command()) & unsafe
    workspace_shuts = _disallowed(_workspace_command()) & unsafe

    assert chat_shuts == workspace_shuts, (
        "the surfaces disagree about which turn-lifetime tools are shut; "
        f"chat={sorted(chat_shuts)} workspace={sorted(workspace_shuts)}. "
        "This asymmetry is the defect class, not a detail — see the module "
        "docstring."
    )
    assert chat_shuts == unsafe


def test_the_constant_is_not_empty() -> None:
    """A floor, because every assertion above is vacuous over an empty set.

    Emptying the constant would turn the parity check green while shutting
    nothing — the shape this repository calls a gate that is green by
    coincidence.
    """
    assert len(_TURN_LIFETIME_UNSAFE_TOOLS) >= 2


def test_the_chat_still_pre_approves_its_inspection_tools() -> None:
    """Shutting the class must not disturb what the chat is FOR.

    A deny-list emitted in the wrong place could swallow the allow-list that
    follows it; this asserts the two coexist.
    """
    cmd = _chat_command()

    assert "--allowedTools" in cmd
    allow_at = cmd.index("--allowedTools")
    assert "mcp__ai-council__*" in cmd[allow_at + 1: allow_at + 4]


def _system_prompt(cmd: list[str]) -> str:
    """The prompt the command actually carries, read off the built command."""
    if "--append-system-prompt" not in cmd:
        return ""
    return cmd[cmd.index("--append-system-prompt") + 1]


class TestBothSurfacesSayTheTurnEndsWhenYouStop:
    """The SECOND axis of the same asymmetry — and the reason it is a gate.

    A peer put the objection that produced this class, and it was right where my
    own reasoning was not. I had declined to guard this axis on the grounds that
    a rule delivered as text is a weak control over the model — which is true,
    measured, and answers a different question:

        what a parity gate would prove   the two branches do not diverge SILENTLY
        what I measured instead          delivered text changes model behaviour

    The first is drift detection and the gate is strong at it; the second is
    persuasion and the gate never claimed it. The four hardenings diverged in the
    first place because no registry of "what one surface has and the other lacks"
    exists — so the sentinel is exactly the missing registry, whatever the text
    does to the model.

    What the gate must NOT require is the two prompts being EQUAL. The workspace
    paragraph is welded to `workspace-env up`, a shim that exists only inside a
    task container; demanding the chat carry it would be a false requirement that
    the next author would rightly delete. So the shared thing is the CLAUSE, and
    each surface keeps its own surrounding words.
    """

    def test_the_chat_says_it(self) -> None:
        """THE regression bar. Before this, the chat's only statement of the fact
        was the Stop hook's refusal — which fires when the model has ALREADY
        decided to stop, i.e. after the decision it exists to inform."""
        assert TURN_ENDS_WHEN_YOU_STOP in _system_prompt(_chat_command())

    def test_the_workspace_says_it(self) -> None:
        assert TURN_ENDS_WHEN_YOU_STOP in _system_prompt(_workspace_command())

    def test_neither_surface_may_drop_it_alone(self) -> None:
        """The sentinel itself: presence on both, compared, so removing it from
        one branch fails HERE rather than in production on whichever surface
        nobody was looking at."""
        chat = TURN_ENDS_WHEN_YOU_STOP in _system_prompt(_chat_command())
        workspace = TURN_ENDS_WHEN_YOU_STOP in _system_prompt(_workspace_command())

        assert chat == workspace, (
            "one surface states the turn-lifetime fact and the other does not; "
            f"chat={chat} workspace={workspace}. That asymmetry is the defect "
            "class — see the module docstring."
        )
        assert chat

    def test_the_clause_is_not_empty(self) -> None:
        """A floor, because `"" in anything` is True and would make all of the
        above vacuously green while stating nothing."""
        assert len(TURN_ENDS_WHEN_YOU_STOP.strip()) > 40

    def test_the_workspace_keeps_its_own_surrounding_text(self) -> None:
        """The gate guards the shared clause and must not flatten the surfaces
        into one prompt: `workspace-env` has no meaning in the chat, and a gate
        that demanded it would be the false requirement this class avoids."""
        workspace = _system_prompt(_workspace_command(workspace_env_hint=True))
        chat = _system_prompt(_chat_command())

        assert "workspace-env" in workspace
        assert "workspace-env" not in chat
