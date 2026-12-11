"""Shared Jinja2 prompt template loader — one packaged YAML file per factory.

Provides :class:`PromptFactory`. Used by *mcp-server* for the completion checklist; the module
docstring of :mod:`ai_council_shared.prompts.loader` says what it does not do.
"""
from __future__ import annotations

from ai_council_shared.prompts.loader import PromptFactory

__all__ = ["PromptFactory"]
