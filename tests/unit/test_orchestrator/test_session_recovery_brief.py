"""The brief an agent gets when its vendor session is gone (ADR-084).

These drive the pure composition directly. The point of every assertion here
is one of two things the 2026-08-21 incident showed:

* a restarted turn that keeps the task's STATEMENT can re-orient; one that
  keeps only the tail cannot, because "продолжи" says nothing on its own;
* a brief that quietly drops history is worse than one that admits it, since
  an agent reading a complete-looking summary has no reason to ask.
"""
from __future__ import annotations

from ai_council_proto.ai_council.state.v1 import ChatMessage
from orchestrator_service.activities.session_recovery_brief import (
    MAX_BRIEF_CHARS,
    _compose,
    _render,
)


def _row(kind: str, content: str = "", payload_json: str = "") -> ChatMessage:
    return ChatMessage(kind=kind, content=content, payload_json=payload_json)


class TestRender:
    def test_human_words_survive_verbatim(self) -> None:
        """What a person wrote is the one thing that cannot be re-derived.

        The repository is still on disk; the reasoning can be redone. The ask
        exists nowhere else.
        """
        lines = _render([
            _row("user_message", "Study the client subscription mechanism"),
        ])
        assert lines == [
            "You were asked: Study the client subscription mechanism",
        ]

    def test_tool_traffic_collapses_to_a_count(self) -> None:
        """A transcript is mostly machinery. Replaying it would spend the whole
        budget on what the agent re-derives by looking at the repo, and bury
        the sentences that matter."""
        lines = _render([
            _row("user_message", "do the thing"),
            _row("tool_start"),
            _row("tool_result"),
            _row("tool_start"),
            _row("assistant_text", "done"),
        ])
        assert lines == [
            "You were asked: do the thing",
            "  … 3 tool call(s)",
            "You replied: done",
        ]

    def test_a_failed_turn_says_why(self) -> None:
        lines = _render([
            _row("error", payload_json='{"code": "dispatch_lost"}'),
        ])
        assert lines == ["— turn ended: error (dispatch_lost)"]

    def test_a_malformed_payload_does_not_break_the_brief(self) -> None:
        """A brief that raises is a turn that runs with no context at all."""
        lines = _render([_row("error", payload_json="{not json")])
        assert lines == ["— turn ended: error"]

    def test_long_text_is_shortened_not_dropped(self) -> None:
        lines = _render([_row("user_message", "x" * 5000)])
        assert lines[0].endswith("…")
        assert len(lines[0]) < 1000


class TestCompose:
    def test_carries_the_statement_and_the_tail(self) -> None:
        text = _compose(
            [_row("user_message", "build the subscribers widget")],
            [_row("user_message", "continue")],
            skipped=0,
        )
        assert "build the subscribers widget" in text
        assert "continue" in text

    def test_says_when_the_middle_was_skipped(self) -> None:
        """Never present a partial history as a whole one.

        An agent that knows history is missing can ask. One that thinks it has
        everything will confidently do the wrong thing — which is the exact
        failure mode being fixed.
        """
        text = _compose(
            [_row("user_message", "the ask")],
            [_row("user_message", "continue")],
            skipped=424,
        )
        assert "424 rows of history omitted" in text

    def test_tells_the_agent_not_to_forage_on_disk(self) -> None:
        """The instruction that names the actual failure.

        The agent did not misbehave in the abstract: it looked for context,
        found a file, and used it. Told plainly that files outside its tree are
        not its own, it has a reason not to.
        """
        text = _compose([_row("user_message", "x")], [], skipped=0)
        assert "working tree" in text
        assert "elsewhere on the filesystem" in text

    def test_announces_that_the_session_was_lost(self) -> None:
        text = _compose([_row("user_message", "x")], [], skipped=0)
        assert "[SESSION RECOVERY]" in text
        assert "could not be resumed" in text

    def test_nothing_to_say_stays_empty(self) -> None:
        assert _compose([], [], skipped=0).count("##") == 0

    def test_oversized_brief_keeps_both_ends(self) -> None:
        """Trim the MIDDLE, never an end.

        The head holds the ask and the tail holds the state of play; the
        machinery between them is what a summary is allowed to lose.
        """
        head = [_row("user_message", "THE-ORIGINAL-ASK")]
        tail = [
            _row("assistant_text", "filler " * 200) for _ in range(200)
        ] + [_row("user_message", "THE-LATEST-WORD")]
        text = _compose(head, tail, skipped=0)
        assert len(text) <= MAX_BRIEF_CHARS + 200
        assert "THE-ORIGINAL-ASK" in text
        assert "THE-LATEST-WORD" in text
        assert "truncated in the middle" in text
