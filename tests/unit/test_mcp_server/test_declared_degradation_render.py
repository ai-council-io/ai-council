"""The degradation has to reach the agent's eyes, not just the wire (AM-1.6.b-1).

A field the formatter drops is the same defect one layer up: the answer arrives
looking complete. These tests pin the rendering, and pin it FIRST in the output —
an agent that has already read "no conventions apply" has made its decision by
the time a footnote arrives.
"""

from __future__ import annotations

from mcp_server.tools import enforcement, task_workspace


def test_brief_declares_an_unreadable_section_before_the_content() -> None:
    out = enforcement._fmt_brief({  # noqa: SLF001
        "target_fqn": "file/repo/x.py",
        "target_type": "Module",
        "conventions": [],
        "degraded": [
            {"kind": "conventions", "target": "file/repo/x.py", "detail": "connection refused"},
        ],
    })

    assert "<degraded" in out, "the briefing rendered as if it were complete"
    assert "conventions" in out
    assert "connection refused" in out

    # Position matters: it must precede the sections it undermines.
    assert out.index("<degraded") < out.index("</brief>")
    body_start = out.index("\n") + 1
    assert out.index("<degraded") <= body_start + 200, (
        "the warning is buried below the content the agent will act on first"
    )


def test_check_declares_an_unreadable_rulebook() -> None:
    out = enforcement._fmt_check({  # noqa: SLF001
        "results": [{"path": "a.py", "resolved_fqn": "", "conventions": []}],
        "project_conventions": [],
        "warnings": [],
        "degraded": [
            {"kind": "project_conventions", "target": "", "detail": "deadline exceeded"},
        ],
    })

    assert "<degraded" in out
    assert "project_conventions" in out
    assert "deadline exceeded" in out


def test_a_clean_answer_carries_no_banner() -> None:
    """It has to stay rare, or it becomes furniture and stops being read."""
    brief = enforcement._fmt_brief({  # noqa: SLF001
        "target_fqn": "x", "target_type": "Module", "conventions": [], "degraded": [],
    })
    check = enforcement._fmt_check({  # noqa: SLF001
        "results": [], "project_conventions": [], "warnings": [], "degraded": [],
    })

    assert "<degraded" not in brief
    assert "<degraded" not in check


def test_the_chained_brief_keeps_the_banner() -> None:
    """`brief_me_on_diff` chains `brief_me_on`, so it inherits its incompleteness.

    A chaining tool that drops the banner is worse than a single one that does: it turns
    N partial answers into one answer that looks whole.
    """
    out = task_workspace._fmt_brief_me_on_diff(  # noqa: SLF001
        task_id="t", head_sha="h", working_tree_hash="w",
        fqn_briefs=[
            ("file/repo/a.py", {
                "target_type": "Module", "conventions": [],
                "degraded": [
                    {"kind": "knowledge", "target": "file/repo/a.py", "detail": "refused"},
                ],
            }),
            ("file/repo/b.py", {
                "target_type": "Module", "conventions": [],
                "degraded": [
                    {"kind": "knowledge", "target": "file/repo/a.py", "detail": "refused"},
                ],
            }),
        ],
    )

    assert "<degraded" in out, "the chained brief rendered as if every part were complete"
    assert out.count("<unread") == 1, (
        "one outage repeated per FQN should be declared once, not N times"
    )
    assert out.index("<degraded") < out.index("<fqn ")


def test_an_fqn_whose_brief_never_arrived_is_declared() -> None:
    """A dropped link in the chain used to vanish from the envelope entirely."""
    out = task_workspace._fmt_brief_me_on_diff(  # noqa: SLF001
        task_id="t", head_sha="h", working_tree_hash="w",
        fqn_briefs=[],
        unreachable=[{"kind": "brief", "target": "file/repo/a.py", "detail": "502"}],
    )

    assert "<degraded" in out
    assert "file/repo/a.py" in out, (
        "the FQN was silently missing, which reads as 'this file has nothing attached'"
    )


def test_a_clean_chained_brief_carries_no_banner() -> None:
    out = task_workspace._fmt_brief_me_on_diff(  # noqa: SLF001
        task_id="t", head_sha="h", working_tree_hash="w",
        fqn_briefs=[("file/repo/a.py", {"target_type": "Module", "degraded": []})],
    )

    assert "<degraded" not in out


def test_the_wording_says_this_is_not_an_empty_result() -> None:
    """The whole point: the agent must not read the gap as a fact.

    The project ships a default convention telling agents an empty result is a
    fact never to be filled in from memory. That rule only holds if the system
    marks the cases where an empty section is NOT a fact — so the banner has to
    say so in words, not just name a kind.
    """
    out = enforcement._fmt_brief({  # noqa: SLF001
        "target_fqn": "x", "target_type": "Module", "conventions": [],
        "degraded": [{"kind": "conventions", "target": "x", "detail": "refused"}],
    })

    lowered = out.lower()
    assert "incomplete" in lowered
    assert "not" in lowered
