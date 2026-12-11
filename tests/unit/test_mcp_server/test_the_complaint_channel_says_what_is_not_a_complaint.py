"""`report_impediment` says what an impediment is, where every agent reads it: its description.

WHAT THIS DOES NOT DO: it pins sentences, not a behaviour. What holds the behaviour is the
refusal in the tool itself (`test_a_report_saying_nothing_was_missing_is_not_recorded.py`);
these sentences only tell an agent what the channel is for, and that the refusal exists.

## Why the description gives no instruction for a run that nothing stopped

ADR-182 added one: "Do not call it to say that nothing went wrong". On the local stand, in the
ten hours after the prompt carrying the same instruction went live, 15 of 21 reports were calls
made to say exactly that — "N/A — placeholder, not calling". The instruction named the case and
the model answered it. So the description now defines the wall positively, names what is not
one, and states as a fact about the tool that a report saying nothing was missing is not
recorded — a behaviour to know, not an instruction to obey.
"""

from __future__ import annotations

import inspect

from mcp_server.tools.impediments import report_impediment


def _description() -> str:
    """The published description, with the docstring's line wrapping undone."""
    doc = inspect.getdoc(report_impediment) or ""
    return " ".join(doc.split("Args:", 1)[0].split())


def test_it_says_what_a_wall_is() -> None:
    assert "a wall outside you" in _description()


def test_it_says_what_is_not_a_wall() -> None:
    description = _description()
    assert "A mistake of your own that you corrected" in description
    assert "are not walls" in description


def test_it_says_that_such_a_report_is_not_recorded() -> None:
    """A mechanism names its behaviour where it is read."""
    assert "is not recorded" in _description()


def test_it_gives_no_instruction_for_the_case_nothing_stopped() -> None:
    """The instruction this replaced was answered by the very calls it forbade."""
    assert "Do not call it" not in _description()


def test_the_case_worth_reporting_is_still_asked_for() -> None:
    """The control: narrowing the channel must not talk agents out of the report it exists for."""
    assert "even when your workaround then worked" in _description()
