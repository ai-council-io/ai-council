"""An anchor becomes a reason a reader recognises, or it declines to be one.

This function has exactly one job and one failure mode. The job: turn the regex a linker
matched on into the name a person would have used. The failure mode: print something that
looks like a reason, costs the reader the line, and says nothing — which is worse than
silence, because silence is free.

Its budget is one glance. The line it lands on is an entry's title, in a hook's output,
between a file the reader just opened and the work they were doing.
"""
from __future__ import annotations

import pytest
from ai_council_shared.pattern_matching import (
    MAX_READABLE_ANCHOR,
    normalize_pattern_for_match,
    readable_anchor,
)


@pytest.mark.parametrize(("pattern", "expected"), [
    # The shapes authors actually write, and the shape normalisation leaves behind.
    (r".*knowledge\.py.*", "knowledge.py"),
    (r".*graph_service\.domain\.knowledge.*", "graph_service.domain.knowledge"),
    ("payments_audit", "payments_audit"),
    (r"northwind-dwh/airflow/airflow_dags/stage/x\.py", "northwind-dwh/airflow/airflow_dags/stage/x.py"),
    # An interior wildcard is the one piece of regex read at a glance, and dropping this
    # class would take the address away from every rule bound by a path shape.
    (r".*ui/src/.*Page\.tsx.*", "ui/src/…Page.tsx"),
])
def test_an_anchor_that_names_something_survives(pattern: str, expected: str) -> None:
    assert readable_anchor(pattern) == expected


@pytest.mark.parametrize("pattern", [
    ".*",                 # everything
    r".*\..*",            # every path with a dot — reduces to a lone dot
    "",
    "   ",
    ".*(a|b).*",          # alternation: parse, don't recognise
    r".*[Tt]est.*",       # character class, same
    ".*x{2,3}.*",         # repetition count
    r".*\d+.*",           # a class by another name
])
def test_an_anchor_that_names_nothing_declines(pattern: str) -> None:
    """Empty is a real answer. The caller renders a reason only when there is one."""
    assert readable_anchor(pattern) == ""


def test_a_long_anchor_declines_rather_than_wrapping() -> None:
    """It shares a line with a title, and a reason that pushes the title off is not one."""
    assert readable_anchor(".*" + "a" * (MAX_READABLE_ANCHOR + 1) + ".*") == ""
    assert readable_anchor(".*" + "a" * MAX_READABLE_ANCHOR + ".*") == "a" * MAX_READABLE_ANCHOR


def test_a_long_path_is_shortened_rather_than_dropped() -> None:
    """The one case where declining costs more than it saves.

    A path anchor names the reader's own file — the strongest address there is — and on the
    first live run it was the ONLY entry of ten to arrive without one, refused at 55
    characters while weaker anchors like ``runner.py`` were shown. The recognition lives in
    the tail, so the tail is what survives.
    """
    assert readable_anchor(
        r".*tests/unit/test_claude_bridge/test_claude_code_runner\.py.*",
    ) == "…/test_claude_bridge/test_claude_code_runner.py"


def test_a_long_anchor_with_no_path_still_declines() -> None:
    """Shortening is a property of paths, not a general licence to truncate.

    A cut identifier is not a shorter name for the same thing — it is a different string
    that happens to share a prefix, and a reader who recognises it recognises wrongly.
    """
    assert readable_anchor(".*" + "a" * 60 + ".*") == ""
    assert readable_anchor(".*a/" + "b" * 60 + ".*") == "", (
        "a tail that is itself too long is not an address either"
    )


def test_it_undoes_what_this_module_itself_splices_on() -> None:
    """The pair is asserted together, because that is the only thing keeping them in step.

    ``normalize_pattern_for_match`` confines an fqn anchor to the body with a
    ``.*<sep>`` prefix. That prefix is this module's own scaffolding, invisible to the
    author, and a reason that shows it hands the reader an implementation detail where a
    name should be.
    """
    written = "state_service.servicer"
    matched = normalize_pattern_for_match(written, target="fqn")

    assert matched is not None, "a plain identifier must normalise to something"
    assert matched != written, "the premise of this test is that normalisation adds something"
    assert readable_anchor(matched) == written


def test_it_never_raises_on_whatever_is_on_the_edge() -> None:
    """Edges hold four months of anchors written by people, agents and two migrations.

    This runs inside delivery. An anchor that makes it throw takes the reader's whole
    context with it, to say nothing about why an entry arrived.
    """
    for junk in ["\\", "(", "[", "{", ".*\\", "\x00", "…", "..*..*.."]:
        assert isinstance(readable_anchor(junk), str)
