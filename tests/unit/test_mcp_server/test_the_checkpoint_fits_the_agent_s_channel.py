"""The completion checkpoint rendered for an agent whose turn-end channel is narrow.

Codex 0.169.0 cuts a Stop hook's hold reason past 10 000 bytes, in the middle, whatever the model
(measured 2026-11-27, `knowledge/note/25772a560c844e75988872e0fd76bf60`, part 4). The whole
checkpoint of this project is ~357 KB, nearly all of it rule bodies — so a hook that asks for it
whole hands the model a rule cut in half. The hook therefore names its channel (`budget_chars`),
and the renderer answers within it: each rule whole or counted, never cut; the problems counted
when even the rules' absence does not make room.

The inputs are those where the broken version answers differently: rule bodies large enough that
the full render is far past the budget, so a renderer that ignores the budget returns them.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.scale_profile import HEADROOM, PROJECT_RULES_LARGEST

BODY = "Every rule body is delivered whole or not at all. " * 60  # ~3 000 characters
SHORT = "A short rule that fits."


def _rule(name: str, description: str, scope: str = "entity") -> dict[str, Any]:
    return {"name": name, "description": description, "scope": scope, "severity": "must"}


def _render(budget: int | None, **context: Any) -> str:  # noqa: ANN401
    from mcp_server.reflection_core import render_completion_check

    base: dict[str, Any] = {
        "conventions": [], "must_conventions": [], "smells": [], "knowledge_entries": [],
    }
    base.update(context)
    client = MagicMock()
    client.get_reflection_context = AsyncMock(return_value=base)
    with patch("mcp_server.reflection_core.get_client", return_value=client):
        return asyncio.run(render_completion_check(
            "proj-123", edited_files=["a.py"], budget_chars=budget,
        ))


def test_without_a_budget_the_checkpoint_is_rendered_as_it_was() -> None:
    rules = [_rule(f"rule-{i}", BODY) for i in range(5)]
    whole = _render(None, must_conventions=rules)
    assert whole.count(BODY) == 5
    assert "were not delivered here" not in whole


def test_a_budget_keeps_the_checkpoint_within_it_and_counts_the_rules_it_left_out() -> None:
    rules = [_rule(f"rule-{i}", BODY) for i in range(40)]
    text = _render(5_000, must_conventions=rules)

    assert len(text) <= 5_000, f"{len(text)} characters for a budget of 5 000"
    assert text.count(BODY) <= 1, "more rule bodies than the budget holds"
    shown = text.count(BODY)
    assert f"{40 - shown} more MUST rules" in text, text[-1500:]


def test_a_rule_is_whole_or_absent_and_the_stand_in_names_none() -> None:
    rules = [_rule("the-long-rule", BODY), _rule("the-short-rule", SHORT)]
    text = _render(3_000, must_conventions=rules)

    assert BODY not in text
    assert BODY[:200] not in text, "a rule body was cut instead of left out"
    assert SHORT in text, "the rule that fits was not admitted after the one that did not"
    notice = next(line for line in text.splitlines() if "were not delivered here" in line)
    assert "the-long-rule" not in notice
    assert "[MUST]" not in notice
    assert "check_conventions_before_editing" in notice


def test_rules_bound_to_the_files_come_before_project_rules() -> None:
    """Two bodies of one length, the project rule listed first: only the order decides."""
    rules = [_rule("project-wide", "P-BODY " * 200, scope="project"),
             _rule("file-bound", "F-BODY " * 200)]
    text = _render(3_800, must_conventions=rules)

    assert "F-BODY" in text
    assert "P-BODY" not in text


def test_problems_are_counted_when_the_rules_alone_do_not_make_room() -> None:
    smells = [{"type": "long_method", "severity": "high", "description": "P" * 400}
              for _ in range(15)]
    text = _render(2_500, must_conventions=[_rule("r", BODY)], smells=smells)

    assert len(text) <= 2_500, len(text)
    assert "P" * 400 not in text
    assert "15 problems stand in the edited area" in text


def test_the_checkpoint_fits_at_ten_times_the_largest_rulebook() -> None:
    count = PROJECT_RULES_LARGEST * HEADROOM
    rules = [_rule(f"rule-{i}", BODY, scope="project" if i % 2 else "entity") for i in range(count)]
    text = _render(4_950, must_conventions=rules)

    assert len(text) <= 4_950
    assert f"{count - text.count(BODY)} more MUST rules" in text


@pytest.mark.parametrize("value", ["0", "-5", "many"])
def test_the_route_refuses_a_budget_that_is_not_a_positive_number(value: str) -> None:
    from mcp_server.server import mcp
    from starlette.testclient import TestClient

    with TestClient(mcp.streamable_http_app()) as client:
        answer = client.get(
            "/mcp/hooks/completion-check",
            params={"project": "p", "budget_chars": value},
            headers={"Authorization": "Bearer x"},
        )
    assert answer.status_code == 400, answer.text
    assert "budget_chars" in answer.text
