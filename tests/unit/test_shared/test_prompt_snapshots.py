"""Regression snapshot tests for the completion checklist template.

Verifies that the real shared template file renders correctly with a deterministic test context.

Tests are **content-quality** assertions (key phrases, structural invariants), NOT exact
character-by-character comparisons, so they survive minor wording tweaks while catching
accidental breakage, template deletions, or variable regressions.
"""
from __future__ import annotations

import pytest
from ai_council_shared._resources import resource_path
from ai_council_shared.prompts import PromptFactory

# Resolved through the shared resolver rather than by walking the tree, so this file cannot
# name a copy that stopped being the one anybody renders (AF-351).
REFLECTION_DEFAULTS = resource_path("reflection_prompt_defaults.yml")

EXPECTED_REFLECTION_TEMPLATES = ["think_about_whether_you_are_done"]

CHECKLIST_CONTEXT = {
    "must_conventions": [
        {
            "name": "database-per-service",
            "description": "Each service owns its DB",
        },
    ],
    "edited_files": ["src/service.py", "src/handler.py"],
    "smells_in_area": [
        {
            "type": "feature_envy",
            "severity": "medium",
            "description": "Method accesses another class more than its own",
        },
    ],
}


@pytest.fixture()
def reflection_factory() -> PromptFactory:
    """PromptFactory backed by the real shared template file."""
    return PromptFactory(defaults_path=REFLECTION_DEFAULTS)


class TestCompletionChecklistSnapshot:
    def test_think_about_whether_you_are_done_snapshot(
        self, reflection_factory: PromptFactory,
    ) -> None:
        result = reflection_factory.render(
            "think_about_whether_you_are_done", **CHECKLIST_CONTEXT,
        )
        # Section headers
        assert "## Completion Check" in result
        assert "### Code Quality" in result
        assert "### Final Steps" in result

        # Code quality checklist items. This context records no check commands, so the items ask
        # for the project's own checks without naming one: the three `uv run …` lines that used to
        # stand here are AI Council's commands and reached every project's screen. Which commands
        # may appear is held by
        # tests/unit/test_mcp_server/test_the_checklist_names_no_command_the_project_did_not_record.py.
        assert "tests pass" in result.lower()
        assert "linter and type checker" in result.lower()
        assert "uv run" not in result

        # Must conventions block rendered
        assert "### Must-Conventions Compliance" in result
        assert "database-per-service" in result
        assert "Each service owns its DB" in result

        # Documentation checklist items
        assert "### Documentation & Knowledge" in result
        assert "store_knowledge" in result

        # The tree-state block. NOT "files you edited": the hook feeds it
        # `git diff --name-only HEAD`, which is the whole working tree on a machine
        # running several sessions, so the heading may not claim authorship.
        assert "### Uncommitted in the working tree — 2 most recently modified" in result
        assert "src/service.py" in result
        assert "src/handler.py" in result

        # Smells in area block rendered
        assert "### Problems in Edited Area (pre-existing)" in result
        assert "feature_envy" in result
        assert "accesses another class" in result

    def test_think_about_whether_you_are_done_empty_optionals(
        self, reflection_factory: PromptFactory,
    ) -> None:
        result = reflection_factory.render("think_about_whether_you_are_done")
        assert "## Completion Check" in result
        assert "### Must-Conventions Compliance" not in result
        # Both headings are quoted from the template, not from memory of it, so the absence
        # assertions can fail: each names a string the template does emit when given the data.
        assert "### Uncommitted in the working tree" not in result
        assert "### Problems in Edited Area" not in result


class TestTemplateInventory:
    """The template is the contract with its two callers: the tool and the Stop hook's route."""

    def test_reflection_template_names(self, reflection_factory: PromptFactory) -> None:
        assert reflection_factory.template_names() == EXPECTED_REFLECTION_TEMPLATES

    def test_the_template_renders_to_real_text(self, reflection_factory: PromptFactory) -> None:
        for name in reflection_factory.template_names():
            result = reflection_factory.render(name, **CHECKLIST_CONTEXT)
            assert result.strip(), f"Reflection template '{name}' rendered to blank"
            assert len(result) > 100, (
                f"Reflection template '{name}' suspiciously short: {len(result)} chars"
            )
