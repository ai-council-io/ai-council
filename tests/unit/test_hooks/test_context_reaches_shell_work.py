"""Knowledge reaches a session that works through the shell.

`kb-gate.sh` has gated Bash since it was written, and the reason sits beside its matcher:
"reading code through the shell is the obvious way around a gate on Read/Grep". The gate
understood that a file is reached by more than `Read`; the delivery beside it did not. So an
agent that reads with `cat`/`sed` and edits with `python3` was DENIED until it consulted the
knowledge base, and then handed nothing at all when it touched code.

Measured on session 0d, 14 hours of work: 650 of 947 tool calls were Bash, 5 were
Read/Write/Edit, and the knowledge channel fired 5 times — **99 % of the work outside the
channel**, with no signal that anything had been skipped. Not by anyone's choice: that
session's environment instructs it to prefer the shell.

These tests run the real hook script against real files, because the behaviour is a shell
script reading a JSON envelope and asking the filesystem, and a fake would answer whatever
this author expected.
"""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
#: The context hook as the table names it: a subcommand of the program (HK-3.2).
CONTEXT_HOOK = "council-hooks context"


# Which file a shell command is about is the context hook's, which runs on the program since HK-3.2:
# its reader is `council-hooks/src/call_file.rs`, and the cases this file used to drive through the
# script's embedded Python are `council-hooks/tests/call_file.rs` (quoting, `cd`, heredocs, a name
# that is not there, a file outside the project, an unbalanced quote, shell it cannot parse).


def _tools_for(script: str, event: str | None = None) -> set[str]:
    """Every tool the installer registers for one hook, from the table it EXECUTES.

    Not a regex over the file. ``kb-gate``'s matcher sits on a continuation line and
    ``kb-marker``'s is three concatenated literals — the first draft of this test matched
    lines and silently found neither, which is the exact blindness ``test_hook_discipline``
    was rewritten to remove (AF-11). Reusing its reader means one way of reading the table.

    ``event`` narrows it to one event: a tool served AFTER the call is not served on the round
    a refusal BEFORE the call is made on.
    """
    from tests.unit.test_hooks.test_hook_discipline import _registrations

    return {
        tool
        for reg in _registrations()
        if " ".join((reg.path.name, *reg.args)) == script and (event is None or reg.event == event)
        for tool in reg.matcher.split("|")
        if tool
    }


def test_the_matcher_registers_bash() -> None:
    """The extraction is useless unless the hook is actually invoked on Bash."""
    assert "Bash" in _tools_for(CONTEXT_HOOK), (
        "delivery still skips every session that works through the shell"
    )


def test_the_gate_and_the_delivery_now_cover_the_same_tools() -> None:
    """The defect in one sentence: two hooks, one question, different answers.

    Asserted as a relation rather than as two lists, so the next tool added to the gate is
    either added to delivery too or fails here — which is the whole shape of what went wrong.

    And on ONE event, the gate's. Compared across events, this test passed for two months while
    `Read` was refused before the call and served only after it: the first Read of a place was
    refused with nothing delivered, and the entries arrived as the answer to the agent's own
    question instead (keycloak, 2026-10-28, `knowledge/note/9ec7c3be16a14bb7a4913c3f00a9b26c`).
    The behaviour is held by `test_a_denied_read_carries_the_file_s_knowledge.py`.
    """
    gate = _tools_for("council-hooks kb-gate", "PreToolUse")
    delivery = _tools_for(CONTEXT_HOOK, "PreToolUse")

    # The gate is deliberately wider — it also covers Grep/Glob/Task/Agent, which name no
    # single file to deliver context for. What must not happen again is a tool that reaches
    # a FILE being gated and not served.
    reaches_a_file = {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"}
    assert reaches_a_file <= gate, "the gate stopped covering a tool that reaches a file"
    assert reaches_a_file - delivery <= {"NotebookEdit"}, (
        f"refused before the call but not served before it: {sorted(reaches_a_file - delivery)}"
    )
    assert not _tools_for(CONTEXT_HOOK, "PostToolUse") & reaches_a_file, (
        "served after the call as well as before it — the same file context twice per call"
    )
