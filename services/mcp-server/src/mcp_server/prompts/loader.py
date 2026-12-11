"""Prompt template loader for mcp-server (thin wrapper around shared).

Delegates to :class:`ai_council_shared.prompts.PromptFactory` with the SHARED reflection
template file — the one copy (ADR-049, AF-351), in the package every service already depends on.
"""
from __future__ import annotations

from ai_council_shared._resources import resource_path
from ai_council_shared.prompts import PromptFactory

_DEFAULTS_PATH = resource_path("reflection_prompt_defaults.yml")

# Module-level singleton: the templates are the same for every project and session, so one
# factory per process holds nothing a session could change.
_factory: PromptFactory | None = None


def get_prompt_factory() -> PromptFactory:
    """Get or create the singleton PromptFactory for reflection prompts."""
    global _factory  # noqa: PLW0603
    if _factory is None:
        _factory = PromptFactory(defaults_path=_DEFAULTS_PATH)
    return _factory
