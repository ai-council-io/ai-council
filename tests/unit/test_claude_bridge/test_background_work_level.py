"""The CLI's background-task frames are recognised, and forward nothing.

While sub-agents worked, the chat showed the person NOTHING: these frames were
classified as "pure noise", so a turn doing heavy fan-out and a turn that had
died looked identical on screen. That is fixed — but NOT from here.

Two measurements decided where it got fixed (2026-08-27, claude 2.1.247):

* the LEVEL frame `background_tasks` never arrives on the chat's stdout — zero
  occurrences across two turns that each launched sub-agents, while the Stop
  hook's payload carried the same field populated. The registry exists; this
  stream is simply not told;
* it is not needed anyway. A sub-agent's `tool_result` is its ANSWER, arriving
  on COMPLETION (17.4 s, 16.3 s and 62.2 s on one measured turn), so the chat
  reads what is running off the tool lifecycle it already tracks — the same
  status its tool row renders as a spinner.

A first pass got the second point backwards and concluded no live count was
possible, because the tool_result "arrives at launch, gap=1". That gap was
measured in TRANSCRIPT LINES and read as duration; adjacent lines mean only that
nothing else was logged between them. The user saw the truth first, by looking
at the product: two sub-agents ticked and a third still spinning.

So every subtype below is handled for ONE reason — to stay KNOWN rather than be
logged as "Unparsed stdout" if the CLI ever starts sending it — and none of them
forwards a message, because no reader consumes one. A frame emitted to nobody is
the shape that rots.
"""

from __future__ import annotations

import json
from typing import Any

from claude_bridge.claude_code_runner import parse_stream_line


def _system(subtype: str, **fields: object) -> str:
    return json.dumps({"type": "system", "subtype": subtype, **fields})


class TestTheBackgroundFramesAreKnownAndSilent:
    def test_the_level_frame_is_recognised_and_forwards_nothing(self) -> None:
        out = parse_stream_line(_system(
            "background_tasks",
            tasks=[{"id": "a"}, {"id": "b"}, {"id": "c"}],
        ))

        assert out == []

    def test_an_empty_level_is_equally_silent(self) -> None:
        assert parse_stream_line(_system("background_tasks", tasks=[])) == []

    def test_a_shape_we_do_not_recognise_is_still_not_an_error(self) -> None:
        """`[]` means KNOWN; `None` would flood the log. Neither invents data."""
        assert parse_stream_line(_system("background_tasks")) == []
        assert parse_stream_line(_system("background_tasks", tasks="three")) == []

    def test_the_edge_bookends_behave_identically(self) -> None:
        """The same decision. The CLI documents them as unordered, so pairing
        them was never on the table even when the level looked useful."""
        for subtype in ("task_started", "task_progress", "task_notification"):
            assert parse_stream_line(_system(subtype, id="t1")) == [], subtype


class TestTheRecogniseVsSkipSplitStillDiscriminates:
    def test_an_unknown_system_subtype_is_still_loud(self) -> None:
        """The control, and the reason the assertions above are worth anything.

        `None` is what makes the runner log "Unparsed stdout" — the signal that
        the CLI's format moved. If this returned `[]` the whole split would be
        inert and every test in this file would pass over a dead mechanism.
        """
        assert parse_stream_line(_system("something_new_from_the_cli")) is None


class TestWhatTheChatReadsInstead:
    def test_a_sub_agent_tool_result_is_an_ordinary_tool_result(self) -> None:
        """Which is exactly what makes the live count possible.

        The arrival of THIS frame is what ends a sub-agent's "running" state on
        screen, and nothing else claims to. `runningSubAgents` in the UI counts
        the calls that have not reached it yet.
        """
        agent_answer = json.dumps({
            "type": "user",
            "message": {"content": [{
                "type": "tool_result",
                "tool_use_id": "toolu_agent_1",
                "content": "docs contains 58 markdown files.",
            }]},
        })

        out = parse_stream_line(agent_answer)

        assert out is not None
        assert any(m.get("type") == "tool_result" for m in out)

    def test_a_sub_agent_launch_carries_the_brief_the_row_renders(self) -> None:
        """The description the UI shows is the CLI's own, not one we compose.

        Pinned here because the UI reads it off `input.description`, and a
        version that read a top-level `description` type-checked cleanly against
        `ToolCallInfo` while rendering nothing, forever.
        """
        launch = json.dumps({
            "type": "assistant",
            "message": {"content": [{
                "type": "tool_use",
                "id": "toolu_agent_1",
                "name": "Agent",
                "input": {
                    "description": "Summarise what parser-service does",
                    "prompt": "...",
                },
            }]},
        })

        out = parse_stream_line(launch)

        assert out is not None
        starts = [m for m in out if m.get("type") == "tool_start"]
        assert starts, "a sub-agent launch must reach the UI as a tool_start"
        # `tool_start` carries the tool's own arguments under "input"; the frame is typed as
        # the union of every message shape, so the key is read through a plain mapping view
        # rather than off the TypedDict, which does not declare it.
        launched: dict[str, Any] = dict(starts[0])
        assert launched["input"]["description"] == "Summarise what parser-service does"
