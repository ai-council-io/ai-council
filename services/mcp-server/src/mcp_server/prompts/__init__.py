"""Jinja2-based prompt template for the completion checklist.

WHAT IT DOES NOT DO, first: nothing here reads a per-project or per-user override file, and no
screen edits the text. One file renders —
``ai_council_shared/resources/reflection_prompt_defaults.yml`` — and changing it for the whole
installation is a code change. The mcp-server container mounts no project source and no operator
home, so an override file would be unreachable where the template renders.

**Per-project text arrives as DATA instead.** The template takes what Council holds for that
project and renders it: ``check_commands`` (the checks somebody recorded, via
``record_check_commands`` or the project's Deployment settings page) and ``conventions`` (its own
rules). That is what makes a project-specific checklist possible without a file nobody can read.
"""
from __future__ import annotations

from ai_council_shared.prompts import PromptFactory

from mcp_server.prompts.loader import get_prompt_factory

__all__ = ["PromptFactory", "get_prompt_factory"]
