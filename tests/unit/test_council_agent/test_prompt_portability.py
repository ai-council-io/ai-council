"""Prompts that ship to customers must not carry THIS repository's specifics.

The mentor, the worker framing and the AI Chat framing are product text: they are
read by an agent working on a CUSTOMER's codebase. They may name AI Council's own
surfaces — the ``mcp__ai-council__*`` tools, ``workspace-env``, the
``not_bound_here`` block — because those exist wherever the product runs. They
must not name our incident dates, our file names, our lint rules, our directory
layout: a customer's mentor reading "the 2026-07-27 Fast Refresh regression"
learns nothing from it and is being shown our internals.

This test exists because review does not catch it. Writing a rationale into the
prompt instead of into a comment beside it is the natural mistake — it was made
and caught inside a single session, which is exactly the profile of a defect that
needs a build gate rather than a convention (see
``correctness-must-not-depend-on-a-hand-maintained-registry``, option 2).

Where rationale belongs: a comment next to the constant. Comments stay in our
repository; prompt strings travel.
"""
from __future__ import annotations

import re

import pytest
from claude_bridge.claude_code_runner import (
    _ANALYST_ENV_RULES,
    _CHAT_ROLES_RULES,
    _COUNCIL_HOOKS_NOTICE,
    _DEV_MODE_ENV_RULES,
    _KB_FIRST_RULES,
    _OPERATOR_ENV_RULES,
    _WORKER_FRAMING,
)
from council_agent.mentor_supervisor import (
    _AUGMENT_MESSAGE,
    _FINAL_MESSAGE,
    _TRIAGE_MESSAGE,
    _WATCH_MESSAGE,
    DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT,
)

#: Every string that reaches a model running against a customer's codebase.
SHIPPED_PROMPTS: dict[str, str] = {
    "mentor system prompt": DEFAULT_MENTOR_LIVE_SYSTEM_PROMPT,
    "mentor AUGMENT": _AUGMENT_MESSAGE,
    "mentor WATCH": _WATCH_MESSAGE,
    "mentor TRIAGE": _TRIAGE_MESSAGE,
    "mentor FINAL": _FINAL_MESSAGE,
    "worker framing": _WORKER_FRAMING,
    "dev-mode env rules": _DEV_MODE_ENV_RULES,
    "analyst env rules": _ANALYST_ENV_RULES,
    "operator env rules": _OPERATOR_ENV_RULES,
    "chat roles rules": _CHAT_ROLES_RULES,
    "KB-first rules": _KB_FIRST_RULES,
    # Names AI Council's own surfaces — the hooks and the line their refusal opens with — which
    # exist wherever the product runs. It must not grow our script names or the date of the
    # conversation that bought it.
    "Council hooks notice": _COUNCIL_HOOKS_NOTICE,
}

#: An ISO date is always a reference to something that happened to US.
_DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")

#: Identifiers that only mean something inside this repository. Deliberately does
#: NOT include ``ai-council`` — the ``mcp__ai-council__*`` tool namespace is the
#: product's own and belongs in these prompts.
_OURS = (
    "Fast Refresh",
    "react-refresh",
    "NewTaskDialog",
    "pnpm lint",
    "claude-bridge",
    "council-agent",
    "graph-service",
    "state-service",
    "task-workspace",
    "ADR-0",
)


@pytest.mark.parametrize("name", sorted(SHIPPED_PROMPTS))
def test_no_incident_dates(name: str) -> None:
    """A date pins the text to our history; the reader's project has its own."""
    found = _DATE.findall(SHIPPED_PROMPTS[name])
    assert not found, (
        f"{name} carries incident date(s) {found}. Move the rationale into a "
        f"comment beside the constant — the prompt ships to customers."
    )


@pytest.mark.parametrize("name", sorted(SHIPPED_PROMPTS))
def test_no_repository_specific_identifiers(name: str) -> None:
    text = SHIPPED_PROMPTS[name]
    found = [token for token in _OURS if token in text]
    assert not found, (
        f"{name} names {found}, which exists only in this repository. State the "
        f"rule in terms of the reader's project (\"whatever lint command THIS "
        f"project defines\"), and keep our example in a comment."
    )


def test_the_product_s_own_surfaces_are_still_allowed() -> None:
    """The guard must not push the prompts into uselessness: naming the tools and
    shims the product provides everywhere is the whole point of them."""
    assert "AI Council MCP tools" in _AUGMENT_MESSAGE
    assert "check_conventions_before_editing" in _AUGMENT_MESSAGE
    assert "not_bound_here" in _AUGMENT_MESSAGE
    assert "workspace-env up" in _FINAL_MESSAGE
    assert "mcp__ai-council__store_knowledge" in _FINAL_MESSAGE


def test_the_guard_would_catch_a_relapse() -> None:
    """Proof the patterns bite — otherwise a green test proves only that it ran."""
    relapse = (
        "Verify the gate: a worker regressed a react-refresh rule on 2026-07-27 "
        "and NewTaskDialog shipped broken."
    )
    assert _DATE.findall(relapse)
    assert [t for t in _OURS if t in relapse]
