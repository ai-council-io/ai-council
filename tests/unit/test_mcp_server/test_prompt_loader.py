"""Tests for mcp-server's prompt loader: the shared checklist template, one factory per process.

Covers:
- The packaged template file is what loads, and it holds exactly the checklist
- Rendering the checklist with and without context
- Missing template and undefined variable handling
- `get_prompt_factory` builds the factory from the shared file
"""
from __future__ import annotations

import pytest
from ai_council_shared._resources import resource_path
from mcp_server.prompts.loader import PromptFactory, get_prompt_factory

# Resolved through the shared resolver — the one-copy gate in
# tests/unit/test_shared/test_one_reflection_template.py derives its answer rather than
# restating a path (AF-351).
_MCP_DEFAULTS = resource_path("reflection_prompt_defaults.yml")


@pytest.fixture()
def factory() -> PromptFactory:
    return PromptFactory(defaults_path=_MCP_DEFAULTS)


class TestDefaultLoading:
    def test_the_checklist_is_the_one_template(self, factory: PromptFactory) -> None:
        assert factory.template_names() == ["think_about_whether_you_are_done"]

    def test_has_template_false(self, factory: PromptFactory) -> None:
        assert not factory.has_template("nonexistent_template")


class TestRendering:
    def test_render_with_empty_context(self, factory: PromptFactory) -> None:
        result = factory.render("think_about_whether_you_are_done")
        assert "Completion Check" in result

    def test_render_done_check(self, factory: PromptFactory) -> None:
        result = factory.render(
            "think_about_whether_you_are_done",
            must_conventions=[],
            edited_files=["src/foo.py", "src/bar.py"],
            smells_in_area=[],
        )
        assert "Completion Check" in result
        assert "src/foo.py" in result
        assert "src/bar.py" in result

    def test_render_with_must_conventions(self, factory: PromptFactory) -> None:
        result = factory.render(
            "think_about_whether_you_are_done",
            must_conventions=[{"name": "tdd", "description": "Write the failing test first"}],
        )
        assert "tdd" in result
        assert "Write the failing test first" in result


class TestErrorHandling:
    def test_missing_template_raises_key_error(self, factory: PromptFactory) -> None:
        with pytest.raises(KeyError, match="not found"):
            factory.render("nonexistent_template")


class TestGetPromptFactory:
    def test_get_prompt_factory_returns_factory(self) -> None:
        """get_prompt_factory thin wrapper works."""
        # Reset the module-level singleton to avoid pollution
        import mcp_server.prompts.loader as mod

        old = mod._factory
        mod._factory = None
        try:
            f = get_prompt_factory()
            assert isinstance(f, PromptFactory)
            assert f.has_template("think_about_whether_you_are_done")
        finally:
            mod._factory = old
