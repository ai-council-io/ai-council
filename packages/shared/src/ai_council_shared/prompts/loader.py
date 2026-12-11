"""Prompt template loader: one packaged YAML file, rendered with Jinja2.

WHAT IT DOES NOT DO, first: it reads no override file. There is no per-user and no per-project
level — the one service that renders templates (mcp-server) mounts neither an operator's home nor
a project's source, so such a level could never load there, and an operator could not edit one
anyway. Text that differs per project reaches a template as rendering CONTEXT
(`mcp_server.prompts` says what and from where), never as a file.

Each YAML key is a template name; its value is the template body, or a mapping with a
``template`` key (and an optional ``description`` for the person reading the file).
"""
from __future__ import annotations

from pathlib import Path

import jinja2
import yaml

# Sentinel for missing templates
_MISSING = object()


class PromptFactory:
    """Load one packaged YAML file of Jinja2 templates and render them by name.

    Parameters
    ----------
    defaults_path:
        Absolute path to the service's packaged templates YAML. It is REQUIRED: a file that will
        not load raises at construction, because a factory with zero templates renders every
        checkpoint as an empty string and nothing downstream would say why (AF-351).
    """

    def __init__(self, *, defaults_path: str | Path) -> None:
        self._templates: dict[str, str] = {}
        self._jinja_env = jinja2.Environment(
            undefined=jinja2.Undefined,
            keep_trailing_newline=True,
            autoescape=False,
        )
        self._load(Path(defaults_path))

    def _load(self, path: Path) -> None:
        try:
            with path.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception as exc:
            msg = f"packaged prompt templates could not be loaded from {path}"
            raise RuntimeError(msg) from exc

        if not isinstance(data, dict):
            msg = f"packaged prompt templates at {path} are not a mapping"
            raise RuntimeError(msg)

        for name, value in data.items():
            body = value.get("template", "") if isinstance(value, dict) else value
            if not isinstance(body, str) or not body:
                msg = f"prompt template '{name}' in {path} has no template text"
                raise RuntimeError(msg)
            self._templates[name] = body

    def render(self, __template_name: str, /, **context: object) -> str:
        """Render a named template with the given context variables.

        The first argument is positional-only to avoid collisions with
        template variable names like ``name``.

        Raises ``KeyError`` if the template is not found.
        """
        return self._jinja_env.from_string(self.get_raw(__template_name)).render(**context)

    def get_raw(self, name: str) -> str:
        """Return the raw Jinja2 template string without rendering.

        Raises ``KeyError`` if the template is not found.
        """
        raw = self._templates.get(name, _MISSING)
        if raw is _MISSING:
            msg = f"prompt template '{name}' not found"
            raise KeyError(msg)
        assert isinstance(raw, str)
        return raw

    def has_template(self, name: str) -> bool:
        """Check whether a template exists."""
        return name in self._templates

    def template_names(self) -> list[str]:
        """Return all available template names."""
        return sorted(self._templates)
