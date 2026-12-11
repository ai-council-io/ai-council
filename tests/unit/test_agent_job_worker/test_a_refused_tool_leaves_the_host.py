"""A tool the agent reached for and did not get must not stay on the host.

Closing the tool surface stops an unattended agent improvising on the operator's
disk. It does not stop it NEEDING something — and the two states it can end in are
hard to tell apart from outside:

    surface open, need unmet    it improvises: files in unrelated repositories,
                                hand-built calls with its own bearer token
    surface closed, need unmet  it improvises with nothing and returns a thinner
                                answer that looks exactly like a good one

The second is the quieter failure, and the point of this signal is that it stops
being quiet. A name in `refused_tools` is a REQUEST — sometimes the answer is to
grant that tool in the job's own allowlist, sometimes to fix the prompt — but
neither answer is possible while the fact lives only in a transcript on a host.

## The fixtures are recorded, not invented

Both lines below are copied verbatim from `claude` 2.1.266 stream-json captured on
2026-09-09 by the probe that settled the permission-mode question. That matters
here more than usual: a hand-written fixture is written by the same author as the
parser, so it agrees with the parser's belief about a payload rather than testing
it. Two shapes, and they do not resemble each other:

    denied by the permission mode   a `system` event with a `tool_name` field
    removed by --disallowedTools    an is_error tool_result whose `content` is a
                                    plain STRING, and NO system event at all

A detector reading only the structured event would be blind to exactly the tools
this service denies on purpose — the ones an unattended agent reaches for hardest.
"""

from __future__ import annotations

import json

from agent_job_worker.agent_runner import refused_tools

#: Verbatim from the probe's `--permission-mode default` cell.
_DENIED_BY_MODE = (
    '{"type":"system","subtype":"permission_denied",'
    '"tool_name":"mcp__probe__forbidden_ping",'
    '"tool_use_id":"toolu_01RAbfXMenXL9ScJTa8qg6BN",'
    '"message":"Claude requested permissions to use mcp__probe__forbidden_ping, '
    'but you haven\'t granted it yet.","uuid":"a5649ed2-e0d8-4152-b677-001cedf35f05",'
    '"session_id":"3641c79d-5872-4949-83ca-f22ae58ffa56"}'
)

#: Verbatim from the probe's `--disallowedTools` cell. Note `content` is a STRING.
_REMOVED_BY_DENY_LIST = json.dumps({
    "type": "user",
    "message": {"content": [{
        "type": "tool_result",
        "content": (
            "<tool_use_error>Error: No such tool available: Write. Write is "
            "disabled for this session, in subagents as well as here."
            "</tool_use_error>"
        ),
        "is_error": True,
        "tool_use_id": "toolu_018jh2WMcVPcTxSnACVwvLnb",
    }]},
})

#: An ordinary successful call, so "found nothing" can be told from "read nothing".
_A_NORMAL_TOOL_RESULT = json.dumps({
    "type": "user",
    "message": {"content": [{
        "type": "tool_result",
        "content": [{"type": "text", "text": "MARKER_ALLOWED_OK"}],
        "tool_use_id": "toolu_ok",
    }]},
})


#: A SUCCESSFUL Read of a file that quotes the removal sentence — this very module's
#: source. The keys and the excerpt are copied from the live reviewer's transcript of
#: 2026-09-23 (a code review of `agent_runner.py`), where the detector named the
#: garbage "tool" `"\n341\t\n342\t\n343\tdef refused_tools(stdout: str) -> tuple[str,`.
#: Its `content` is a STRING, exactly like the removal's — so the shape of `content`
#: cannot tell them apart. `is_error` can: absent here, `true` on the removal.
_A_READ_OF_A_FILE_QUOTING_THE_SENTENCE = json.dumps({
    "type": "user",
    "message": {"content": [{
        "content": (
            '339\t#: "<Tool> is disabled for this session, in subagents as well as here."\n'
            '340\t_REMOVED_TOOL_PREFIX = "No such tool available: "\n341\t\n342\t\n'
            "343\tdef refused_tools(stdout: str) -> tuple[str, ...]:\n"
        ),
        "tool_use_id": "toolu_read_of_runner",
        "type": "tool_result",
    }]},
})


def test_a_file_that_quotes_the_sentence_is_not_a_refusal() -> None:
    """Measured live: a reviewer READ the runner's source and the detector reported a
    refused tool whose name was three line numbers and a signature. Reading a file is
    not reaching for a tool, whatever the file says."""
    assert refused_tools(_A_READ_OF_A_FILE_QUOTING_THE_SENTENCE) == ()


def test_a_tool_denied_by_the_permission_mode_is_named() -> None:
    assert refused_tools(_DENIED_BY_MODE) == ("mcp__probe__forbidden_ping",)


def test_a_tool_removed_by_the_deny_list_is_named() -> None:
    """The half a structured-event reader would miss.

    This cell emits no `system` event whatsoever — measured: its only system
    subtype was `init`. If this test is ever deleted as redundant, the detector
    goes blind to every tool `DENIED_TOOLS` removes.
    """
    assert refused_tools(_REMOVED_BY_DENY_LIST) == ("Write",)


def test_the_name_stops_at_the_sentence() -> None:
    """`Write`, not `Write. Write is disabled for this session…`.

    The sentence continues past the tool name, so a reader taking the rest of the
    line would put a paragraph where a tool name belongs — and it would look fine
    in a log and wrong in anything that groups by name.
    """
    (name,) = refused_tools(_REMOVED_BY_DENY_LIST)
    assert " " not in name


#: Verbatim from a ticket-distill transcript of 2026-09-28 23:50Z. The agent called a tool it
#: named `mcp__ai-council` itself — a malformed name — and the removal ends at the closing tag,
#: with no "." to stop at. Five rows on the panel then named the tool
#: `mcp__ai-council</tool_use_error>`.
_REMOVED_WITH_NO_SENTENCE_AFTER_THE_NAME = json.dumps({
    "type": "user",
    "message": {"content": [{
        "type": "tool_result",
        "content": (
            "<tool_use_error>Error: No such tool available: mcp__ai-council</tool_use_error>"
        ),
        "is_error": True,
        "tool_use_id": "toolu_malformed_name",
    }]},
})


def test_the_name_stops_at_the_closing_tag_too() -> None:
    """A tool name is letters, digits, `_` and `-`; whatever follows it is not the name."""
    assert refused_tools(_REMOVED_WITH_NO_SENTENCE_AFTER_THE_NAME) == ("mcp__ai-council",)


def test_an_ordinary_run_names_nothing() -> None:
    """The negative control.

    Every assertion above passes on a detector that returns a hard-coded pair of
    names. This is the row that notices — and it runs on a real successful
    tool_result, whose `content` is a LIST, so it also proves the two payload
    shapes are not being confused.
    """
    assert refused_tools(_A_NORMAL_TOOL_RESULT) == ()


def test_both_shapes_in_one_run_are_reported_once_each_in_order() -> None:
    """A batch hits both roads, and the reader must not collapse or duplicate them.

    Order is first-seen and stability matters: this value ends up in a journal a
    person compares between runs, and a set would reorder itself for free.
    """
    stdout = "\n".join([
        _DENIED_BY_MODE, _A_NORMAL_TOOL_RESULT,
        _REMOVED_BY_DENY_LIST, _DENIED_BY_MODE,
    ])
    assert refused_tools(stdout) == ("mcp__probe__forbidden_ping", "Write")


def test_a_garbled_line_does_not_stop_the_read() -> None:
    """stream-json is line-delimited and this runner already tolerates junk lines.

    A detector that raised here would turn a signal about a degraded run into a
    crashed one — the opposite of what it is for.
    """
    stdout = "\n".join(["not json at all", "", _REMOVED_BY_DENY_LIST])
    assert refused_tools(stdout) == ("Write",)
