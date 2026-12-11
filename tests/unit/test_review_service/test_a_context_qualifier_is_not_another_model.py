"""A context-window qualifier is not another model answering.

Claude Code's model name may carry a trailing ``[...]`` qualifier (``deepseek-flash[1m]``)
that asks the CLI for a larger context window. The endpoint does not know that suffix: it
answers with the base id, ``deepseek-flash``. ADR-166's merge check compares the model the
project CHOSE with the models the endpoint said answered, and a literal comparison would
fail every review under a qualifier-bearing model — "Answered by deepseek-flash, not
deepseek-flash[1m]" — while the same model answered.

So the recorded name is the chosen id when the base ids agree. Any other name is kept
verbatim: a DIFFERENT model answering is exactly what the check exists to catch.
"""

from __future__ import annotations

import pytest
from ai_council_shared.model_ids import model_without_context_qualifier
from review_service.domain.run import answered_as_recorded


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("deepseek-flash[1m]", "deepseek-flash"),
        ("deepseek-flash", "deepseek-flash"),
        ("claude-sonnet-5", "claude-sonnet-5"),
        ("a[b]c", "a[b]c"),
        ("[1m]", "[1m]"),
        ("  qwen3-max  ", "qwen3-max"),
    ],
)
def test_the_qualifier_is_stripped_and_nothing_else_is(model: str, expected: str) -> None:
    assert model_without_context_qualifier(model) == expected


def test_the_answer_is_recorded_as_the_chosen_id() -> None:
    assert answered_as_recorded(("deepseek-flash",), "deepseek-flash[1m]") == "deepseek-flash[1m]"


def test_the_answer_already_naming_the_chosen_id_is_unchanged() -> None:
    assert answered_as_recorded(("deepseek-flash[1m]",), "deepseek-flash[1m]") == "deepseek-flash[1m]"


def test_a_different_model_is_still_named_verbatim() -> None:
    """The check exists for this case; normalisation must not hide it."""
    assert answered_as_recorded(("qwen3-max",), "deepseek-flash[1m]") == "qwen3-max"


def test_a_mixed_answer_maps_only_the_matching_name() -> None:
    assert answered_as_recorded(
        ("deepseek-flash", "qwen3-max"), "deepseek-flash[1m]",
    ) == "deepseek-flash[1m], qwen3-max"


def test_nobody_naming_an_answer_stays_empty() -> None:
    assert answered_as_recorded((), "deepseek-flash[1m]") == ""
    assert answered_as_recorded(("",), "deepseek-flash[1m]") == ""
