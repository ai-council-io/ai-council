"""The Stop checkpoint splits so the operator sees a checkpoint, not a rulebook.

`decision: block` + `reason` is the one hook channel that reaches BOTH the model and the
person's terminal, and the checkpoint uses it. So everything in `reason` is on the operator's
screen, and the checkpoint's bulk is convention BODIES — measured at 201 690 characters on this
project. That is the agent's working material and nobody else's.

The split point is a `<!--AGENT-ONLY-->` marker in the template: `completion-check.sh` puts the
head into `reason` and queues the tail for delivery on the agent's next tool call. Measured
2026-08-25 with the marker one section too low: head 201 690 chars, tail 3 749 — the rule bodies
were on the screen and the documentation reminders were the part hidden.

These checks read the RENDERED text and look for the body of a convention, rather than asserting
where the marker sits in the file. A marker can be moved with the sections around it; what must
stay true is that no rule body reaches the head.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

MARKER = "<!--AGENT-ONLY-->"
BODY = "THE-BODY-OF-A-RULE-THAT-MUST-NOT-REACH-THE-OPERATOR " * 40


def _render(**context: Any) -> str:  # noqa: ANN401
    from mcp_server.reflection_core import render_completion_check

    base: dict[str, Any] = {
        "conventions": [], "must_conventions": [], "smells": [],
        "knowledge_entries": [], "smells_in_area": [],
    }
    base.update(context)
    client = MagicMock()
    client.get_reflection_context = AsyncMock(return_value=base)
    with patch("mcp_server.reflection_core.get_client", return_value=client):
        return asyncio.run(render_completion_check("proj-123", edited_files=["a.py"]))


def _split(text: str) -> tuple[str, str]:
    assert MARKER in text, "the template lost its split marker — the whole checkpoint goes on screen"
    head, _, tail = text.partition(MARKER)
    return head, tail


@pytest.mark.parametrize("delivered", [False, True])
def test_a_rule_body_never_reaches_the_head(*, delivered: bool) -> None:
    """Both branches. The template suppresses project-scope rules when the rulebook already
    went out, so the fat branch is the one where it did NOT — and that is exactly the branch a
    fresh session takes before its first tool call."""
    text = _render(
        must_conventions=[
            {"name": "a-project-rule", "description": BODY, "scope": "project"},
            {"name": "an-entity-rule", "description": BODY, "scope": "entity"},
        ],
        rules_already_delivered=delivered,
    )
    head, tail = _split(text)

    assert BODY not in head, "a convention body is on the operator's screen"
    assert BODY in tail, "the body was dropped instead of being handed to the agent"


def test_the_head_stays_a_checkpoint_not_a_document() -> None:
    """A size floor under the intent. 60 rules of a few KB each is the ordinary state of this
    project, and any head that grows with the rulebook has the split in the wrong place."""
    text = _render(
        must_conventions=[
            {"name": f"rule-{i}", "description": BODY, "scope": "project"} for i in range(60)
        ],
        rules_already_delivered=False,
    )
    head, _ = _split(text)

    assert len(head) < 2000, f"the operator's screen carries {len(head)} characters"


def test_the_head_still_says_what_the_task_is() -> None:
    """It must stay a checkpoint, not a stub: the person watching should be able to tell what
    fired and what it is checking, without the bodies."""
    head, _ = _split(_render(must_conventions=[], rules_already_delivered=True))

    assert "Completion Check" in head
    assert "tests pass" in head, "the head lost the items an operator can actually read"
