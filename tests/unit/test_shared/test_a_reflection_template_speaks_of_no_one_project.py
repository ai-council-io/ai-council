"""The reflection templates ship to EVERY project, so they may only say what holds for every one.

## The criterion, and where it comes from

This project already paid for the rule once, in the neighbouring file: a convention naming this
repository's services and ADRs was put into `default_conventions.yml`, which is seeded into every
project of every user, and the owner caught it. The criterion written down then
(`knowledge/decision/9b4e827d8c5145d5b450d5891075d004`) is:

    A text shipped to every project may only hold what is true regardless of what code the
    project contains — how an agent works with AI COUNCIL ITSELF is universal; a rule about
    THIS repository's services is not.

`reflection_prompt_defaults.yml` is exactly such a text, and the same criterion applies to it.
What stays legitimate is Council's own surface: `store_knowledge`, `list_knowledge`,
`brief_me_on` are the product's tools, which every project's agent has. What is forbidden is a
claim about the project being worked on — its toolchain, its commands, its infrastructure — since
the template cannot know those and the project's own data can.

## Why this gate exists

Measured 2026-10-16 on keycloak (Java, Maven):

- `think_about_whether_you_are_done` told the agent — and the PERSON, because this part reaches
  the terminal — to run `uv run pytest`, `uv run ruff check .` and `uv run pyright`;
- `think_about_architectural_impact` handed it five "Core Architectural Rules" of Council's own,
  among them "Database per service" and "business logic in services, not in NATS/gRPC infra".

`knowledge/note/0367f9b88ccd436d95cc7400e2766253`.

## What this gate does NOT cover

It reads the template's literal text. A command or rule that reaches the page through the
rendering CONTEXT is the project's own data and is held elsewhere
(`tests/unit/test_mcp_server/test_the_checklist_names_no_command_the_project_did_not_record.py`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from ai_council_shared._resources import resource_path

from tests.shipped_text import stack_tokens_in


def _templates() -> dict[str, str]:
    """Every shipped reflection template, body and description, by name."""
    data: dict[str, Any] = yaml.safe_load(
        Path(resource_path("reflection_prompt_defaults.yml")).read_text(encoding="utf-8"),
    )
    return {
        name: f"{value.get('description', '')}\n{value.get('template', '')}"
        if isinstance(value, dict) else str(value)
        for name, value in data.items()
    }


@pytest.mark.parametrize("name", sorted(_templates()))
def test_a_shipped_template_names_no_project_s_toolchain_or_stack(name: str) -> None:
    hits = stack_tokens_in(_templates()[name])

    assert hits == [], (
        f"`{name}` ships to every project and names {hits} — a claim about ONE project's stack. "
        f"Project-specific text belongs in the project's own data, not in the packaged template."
    )

