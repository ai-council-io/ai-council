"""The task's working note (AM-12.1.a).

Acceptance for the block: an agent writes and re-reads it WITHOUT calling `store_knowledge`, and
it does not reach the knowledge base.

The second half of that is not tested by asserting an absence — it holds because the note lives
in the task's PostgreSQL row and the knowledge base is Neo4j, so there is no path between them.
What IS tested here is the pure part: the cap, and what happens at it.
"""

from __future__ import annotations

import pytest
from ai_council_shared.task_note import (
    MAX_NOTE_CHARS,
    NoteTooLargeError,
    prepare_note,
)


class TestWritingANote:
    def test_a_note_is_stored_as_the_agent_wrote_it(self) -> None:
        """A working note is the agent's own format; reformatting it would be this function
        deciding what the agent meant."""
        body = "## Done\n- wired the RPC\n\n## Next\n- the MCP tool"
        assert prepare_note(body).content == body

    def test_trailing_whitespace_is_stripped_so_a_resend_is_not_a_change(self) -> None:
        assert prepare_note("  state  \n\n").content == "state"

    def test_the_size_is_reported(self) -> None:
        assert prepare_note("abc").size == 3

    def test_an_empty_note_is_allowed(self) -> None:
        """Clearing the note is a legitimate edit — the task moved on."""
        assert prepare_note("").content == ""


class TestOverflowRefusesRatherThanTruncates:
    """Silent truncation loses the agent's work at the moment it is writing it down, and the
    loss is invisible: the note still reads plausibly."""

    def test_a_note_above_the_cap_is_refused(self) -> None:
        with pytest.raises(NoteTooLargeError):
            prepare_note("x" * (MAX_NOTE_CHARS + 1))

    def test_the_refusal_carries_both_numbers_so_the_agent_can_trim_knowingly(self) -> None:
        with pytest.raises(NoteTooLargeError) as caught:
            prepare_note("x" * (MAX_NOTE_CHARS + 250))
        assert caught.value.size == MAX_NOTE_CHARS + 250
        assert caught.value.cap == MAX_NOTE_CHARS
        assert str(MAX_NOTE_CHARS) in str(caught.value)

    def test_exactly_at_the_cap_is_accepted(self) -> None:
        """An off-by-one here would refuse a note the agent trimmed to fit exactly."""
        assert prepare_note("x" * MAX_NOTE_CHARS).size == MAX_NOTE_CHARS

    def test_nothing_is_silently_shortened(self) -> None:
        body = "y" * (MAX_NOTE_CHARS - 1)
        assert prepare_note(body).content == body

    def test_the_cap_is_overridable_for_a_caller_with_its_own_bound(self) -> None:
        with pytest.raises(NoteTooLargeError):
            prepare_note("xxxx", cap=3)


class TestAReplaceReportsWhatItReplaced:
    """"Freely editable" means full replace, which makes an accidental wipe possible."""

    def test_overwriting_a_note_reports_the_previous_size(self) -> None:
        result = prepare_note("new", previous="the old note, much longer")
        assert result.previous_size == 25
        assert result.replaced_content is True

    def test_a_first_write_reports_nothing_replaced(self) -> None:
        assert prepare_note("first").replaced_content is False

    def test_clearing_a_note_still_reports_what_was_lost(self) -> None:
        """The most damaging accident: an empty write over real content.

        It must not look identical to a first write, or the agent cannot tell it happened.
        """
        result = prepare_note("", previous="a page of orientation")
        assert result.content == ""
        assert result.replaced_content is True
        assert result.previous_size > 0


class TestItIsNotKnowledge:
    def test_the_module_has_no_path_to_the_knowledge_base(self) -> None:
        """The invariant is structural, and this pins it against a future import.

        The note lives in the task's PostgreSQL row; knowledge lives in Neo4j. A module that
        started importing a knowledge writer would be the first step towards a working note
        leaking into verified truth.
        """
        import inspect

        from ai_council_shared import task_note

        source = inspect.getsource(task_note)
        for forbidden in ("store_knowledge", "KnowledgeEntry", "graph_service", "neo4j"):
            assert forbidden not in source, (
                f"{forbidden!r} appeared in the task-note module — the working note must not "
                "be able to reach the knowledge base"
            )
