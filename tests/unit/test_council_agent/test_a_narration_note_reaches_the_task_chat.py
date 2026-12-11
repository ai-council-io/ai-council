"""A worker's note between tool calls reaches the task chat when the API returns it as narration.

The ``narration`` event is not written by hand: it is what the real ``parse_stream_line`` makes of the
narration frame in a stream recorded from claude 2.1.323
(``tests/unit/test_claude_bridge/fixtures/claude_2_1_323_message_answered_as_narration.jsonl``).
The workspace has no separate place for such notes, so it must get the text exactly as it did while
the CLI sent it as ``text`` — and never the ``unknown_event_type`` warning an unhandled variant becomes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from betterproto import which_one_of
from claude_bridge.claude_code_runner import parse_stream_line
from council_agent.handlers.run_prompt import run_prompt
from council_agent.turn.context import RunnerRegistry

from tests.unit.test_council_agent.test_run_prompt import (
    _build_runner_factory,
    _FakeRunner,
    _make_request,
    _Sender,
    _settings_factory,
)

_FIXTURE = (
    Path(__file__).parents[1] / "test_claude_bridge" / "fixtures"
    / "claude_2_1_323_message_answered_as_narration.jsonl"
)


def _parsed_narration() -> list[dict[str, Any]]:
    """What the real parser emits for the recording's narration frames."""
    out: list[dict[str, Any]] = []
    for line in _FIXTURE.read_text().splitlines():
        if json.loads(line).get("narration_block_indexes"):
            out.extend(dict(m) for m in parse_stream_line(line) or [] if m["type"] == "narration")
    return out


@pytest.fixture
def task_dir(tmp_path: Path) -> Path:
    (tmp_path / "task-task-123").mkdir()
    return tmp_path


@pytest.mark.asyncio
async def test_a_narration_note_streams_as_the_text_it_used_to_be(task_dir: Path) -> None:
    notes = _parsed_narration()
    assert len(notes) == 1, "positive control: the recording holds one narration block"
    runner = _FakeRunner(events=notes)
    sender = _Sender()
    registry: RunnerRegistry = {}
    outcome = await run_prompt(
        _make_request(), work_dir=task_dir, send=sender, request_id="r1",
        runner_registry=registry, settings_factory=_settings_factory,
        runner_builder=_build_runner_factory(runner),
    )
    assert outcome.error == ""
    events = [e.prompt_event for e in sender.sent if e.prompt_event is not None]
    kinds = [which_one_of(e, "payload")[0] for e in events]
    assert kinds == ["text_delta", "turn_complete"], "a note, not an unknown_event_type warning"
    text = events[0].text_delta
    assert text is not None
    assert text.text == notes[0]["text"]
