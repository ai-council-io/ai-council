"""A subagent that has no knowledge-base tools is not refused for not having consulted the base.

K3CRM's `code-reviewer` is defined with `tools: Read, Bash, Glob, Grep`. The KB-first gate refused
its reads, it could not comply — it had nothing to call — and after three refusals it copied files
into a scratchpad to read them there (agent report #1, knowledge/note/31cc8992…, item 5). The rule
the client level already follows — a client with no ai-council server registered eats no refusal —
now holds one level down, for the agent.

The program's `agent_tools` (`council-hooks/src/agent_tools.rs`) answers "yes", "no" or "unknown".
Only "no" lets a call through, and "unknown" refuses exactly as before. Where the answer comes from:

* the agent's definition — `tools` / `disallowedTools` in `.claude/agents/<file>.md` (the project's,
  nearest the working directory first, then the user's), matched by its frontmatter `name`;
* else its OWN transcript, read from the fields the client writes: a knowledge-base tool it called
  or was listed (`deferred_tools_delta`, `deferred_tools_record`) is a yes; a transcript where the
  client defers tools, the agent has made a call, and none of the five is listed is a no. Measured
  2026-09-28 on this machine: every agent that had the tools listed them before its first call —
  347 of 347 subagents, 256 of 256 main sessions.

A tool NAME inside text — the gate's own refusal quotes five of them — is not a listing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_hooks.gate_stand import GateStand, read_of, refused
from tests.unit.test_hooks.program_place import place

AGENT = "a1b2c3d4e5f6a7b8c"
KB = "list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question"
COUNCIL = [f"mcp__ai-council__{t}" for t in KB.split("|")] + ["mcp__ai-council__search_code"]


def _delta(*added: str, removed: tuple[str, ...] = (), pending: tuple[str, ...] = ()) -> dict:
    return {"type": "attachment", "attachment": {
        "type": "deferred_tools_delta", "addedNames": list(added), "addedLines": [],
        "removedNames": list(removed), "readdedNames": [], "wireHiddenNames": [],
        "pendingMcpServers": list(pending), "failedMcpServers": [], "needsAuthMcpServers": [],
    }}


def _call(name: str, call_id: str = "toolu_1", **tool_input: str) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": call_id, "name": name, "input": tool_input}]}}


def _refusal_quoting_the_tools() -> dict:
    """What the agent's transcript holds after a refusal: the gate's text, naming the tools."""
    return {"type": "user", "message": {"role": "user", "content": [{
        "type": "tool_result", "tool_use_id": "toolu_1", "is_error": True,
        "content": "PreToolUse:Read hook error: BLOCKED ... ToolSearch(\"select:"
                   + ",".join(COUNCIL[:5]) + "\")"}]}}


def _define(directory: Path, file: str, *frontmatter: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / file
    path.write_text("---\n" + "\n".join(frontmatter) + "\n---\nYou review code.\n", encoding="utf-8")
    return path


@pytest.fixture
def stand(tmp_path: Path) -> GateStand:
    return GateStand(tmp_path)


def _read(stand: GateStand, agent_type: str = "general-purpose", **env: str) -> dict:
    return stand.run("Read", read_of(stand.proj / "services/api/x.py"),
                     agent_id=AGENT, agent_type=agent_type, **env)


# ---------------------------------------------------------------------------
# Controls: a subagent that has the tools, or about which nothing is known, is refused as before
# ---------------------------------------------------------------------------


def test_control_a_subagent_listing_the_tools_is_refused(stand: GateStand) -> None:
    stand.write(stand.subagent_transcript(AGENT), _delta("Read", *COUNCIL), _call("Read"))
    assert refused(_read(stand))


def test_control_a_subagent_nothing_is_known_about_is_refused(stand: GateStand) -> None:
    """No definition, and a transcript with no listing at all (deferral off): unknown, refused."""
    stand.write(stand.subagent_transcript(AGENT), _call("Read"))
    assert refused(_read(stand))


def test_the_main_agent_is_not_asked(stand: GateStand) -> None:
    """Its tools are the client's; the registration probe answers for them."""
    stand.write(stand.parent, _delta("Read", "WebFetch"), _call("Read"))
    assert refused(stand.run("Read", read_of(stand.proj / "services/api/x.py")))


# ---------------------------------------------------------------------------
# From the definition
# ---------------------------------------------------------------------------


def test_a_definition_granting_no_knowledge_tool_lets_it_through_and_says_why_once(stand: GateStand) -> None:
    definition = _define(stand.proj / ".claude" / "agents", "code-reviewer.md",
                         "name: code-reviewer", "description: Reviews code", "tools: Read, Bash, Glob, Grep")
    first = _read(stand, "code-reviewer")
    assert not refused(first), first
    note = first.get("additionalContext", "")
    assert "has no knowledge-base tools" in note and str(definition) in note, note
    assert "did not consult the knowledge base" in note, "the note does not ask the agent to say so"
    second = _read(stand, "code-reviewer")
    assert second == {}, "the note is repeated on every call"


def test_the_definition_is_found_by_its_name_not_its_file(stand: GateStand) -> None:
    _define(stand.proj / ".claude" / "agents", "reviewer-v2.md", "name: code-reviewer", "tools: Read, Grep")
    assert not refused(_read(stand, "code-reviewer"))


@pytest.mark.parametrize("tools", [
    ["tools: Read, mcp__ai-council__list_knowledge"],
    ["tools: [Read, \"mcp__ai-council__brief_me_on\"]"],
    ["tools:", "  - Read", "  - mcp__ai-council__get_knowledge"],
    ["tools: Read, mcp__ai-council"],
    ["tools: Read, mcp__ai-council__*"],
])
def test_a_definition_granting_one_of_them_is_refused(stand: GateStand, tools: list[str]) -> None:
    _define(stand.proj / ".claude" / "agents", "reviewer.md", "name: code-reviewer", *tools)
    assert refused(_read(stand, "code-reviewer"))


def test_a_definition_granting_only_other_council_tools_lets_it_through(stand: GateStand) -> None:
    """The gate accepts five tools; an agent that can only search code cannot satisfy it."""
    _define(stand.proj / ".claude" / "agents", "r.md", "name: code-reviewer",
            "tools: Read, mcp__ai-council__search_code")
    assert not refused(_read(stand, "code-reviewer"))


@pytest.mark.parametrize("removed", ["mcp__ai-council", "mcp__*", "mcp__ai-council__*"])
def test_a_definition_removing_them_lets_it_through(stand: GateStand, removed: str) -> None:
    _define(stand.proj / ".claude" / "agents", "r.md", "name: code-reviewer", f"disallowedTools: {removed}")
    stand.write(stand.subagent_transcript(AGENT), _delta("Read", *COUNCIL), _call("Read"))
    assert not refused(_read(stand, "code-reviewer"))


def test_a_definition_without_tools_says_nothing_and_the_transcript_decides(stand: GateStand) -> None:
    _define(stand.proj / ".claude" / "agents", "r.md", "name: code-reviewer", "description: inherits")
    stand.write(stand.subagent_transcript(AGENT), _delta("Read", *COUNCIL), _call("Read"))
    assert refused(_read(stand, "code-reviewer"))


def test_the_user_s_definition_counts_and_the_project_s_wins(stand: GateStand) -> None:
    _define(stand.home / ".claude" / "agents", "r.md", "name: code-reviewer", "tools: Read, Grep")
    assert not refused(_read(stand, "code-reviewer")), "the user's definition was not read"
    _define(stand.proj / ".claude" / "agents", "r.md", "name: code-reviewer",
            "tools: Read, mcp__ai-council__list_knowledge")
    assert refused(_read(stand, "code-reviewer")), "the user's definition won over the project's"


def test_the_config_dir_moves_the_user_s_definitions(stand: GateStand, tmp_path: Path) -> None:
    config = tmp_path / "claude-config"
    _define(config / "agents", "r.md", "name: code-reviewer", "tools: Read, Grep")
    assert not refused(_read(stand, "code-reviewer", CLAUDE_CONFIG_DIR=str(config)))


# ---------------------------------------------------------------------------
# From the agent's own transcript
# ---------------------------------------------------------------------------


def test_deferred_tools_without_them_let_it_through(stand: GateStand) -> None:
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch", "mcp__other__x"), _call("Read"))
    assert not refused(_read(stand))


def test_a_quoted_tool_name_is_not_a_listing(stand: GateStand) -> None:
    """The discriminating input: a reader of raw text finds five tool names in the gate's own refusal."""
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch"), _call("Read"), _refusal_quoting_the_tools())
    assert not refused(_read(stand))


def test_a_server_that_went_away_takes_the_tools_with_it(stand: GateStand) -> None:
    stand.write(stand.subagent_transcript(AGENT), _delta("Read", *COUNCIL), _call("Read"),
                _delta(removed=tuple(COUNCIL)))
    out = _read(stand)
    assert not refused(out)
    assert "disconnected" in out.get("additionalContext", "")


def test_a_server_still_connecting_is_unknown(stand: GateStand) -> None:
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch", pending=("ai-council",)), _call("Read"))
    assert refused(_read(stand))


def test_a_transcript_with_no_call_yet_is_unknown(stand: GateStand) -> None:
    """The listing precedes the first call; before a call is on disk the transcript may lag the call."""
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch"))
    assert refused(_read(stand))


def test_a_call_of_one_of_them_is_a_yes(stand: GateStand) -> None:
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch"),
                _call("mcp__ai-council__list_knowledge", name_match="other"))
    assert refused(_read(stand))


def test_letting_it_through_spends_no_refusal(stand: GateStand) -> None:
    """The budget backstops a wedged agent; an agent let through is not wedged."""
    stand.write(stand.subagent_transcript(AGENT), _delta("WebFetch"), _call("Read"))
    for _ in range(4):
        assert not refused(_read(stand))
    budget = sorted(p.name for p in place("agent", stand.session, AGENT, env=stand.env()).iterdir())
    assert not any(name.startswith("kb-denials") for name in budget), budget
