"""Parsers for project configuration files (package.json, pyproject.toml, etc.)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def read_json(path: Path) -> dict[str, Any]:
    """Read and parse a JSON file, returning empty dict on failure."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.debug("Failed to parse %s: %s", path, exc)
        return {}


def read_toml(path: Path) -> dict[str, Any]:
    """Read and parse a TOML file, returning empty dict on failure."""
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ModuleNotFoundError:
            logger.debug("No TOML parser available for %s", path)
            return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        logger.debug("Failed to parse %s: %s", path, exc)
        return {}


def read_yaml(path: Path) -> dict[str, Any]:
    """Read and parse a YAML file, returning empty dict on failure."""
    try:
        import yaml
    except ModuleNotFoundError:
        logger.debug("PyYAML not available for %s", path)
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (yaml.YAMLError, OSError) as exc:
        logger.debug("Failed to parse %s: %s", path, exc)
        return {}


def resolve_json_path(data: dict[str, Any], path: str) -> object:
    """Resolve a dot-separated path in a nested dict.

    >>> resolve_json_path({"a": {"b": "v"}}, "a.b")
    'v'
    """
    current: Any = data
    for key in path.split("."):
        if isinstance(current, dict):
            current = current.get(key)
        else:
            return None
    return current


def parse_requirements_txt(path: Path) -> dict[str, str]:
    """Parse requirements.txt into {package_name: version_spec} mapping.

    Handles lines like:
        django>=4.0,<5.0
        flask==2.3.0
        sqlalchemy
        -r other.txt  (skipped)
        # comment (skipped)
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    deps: dict[str, str] = {}
    for line in text.splitlines():
        result = _parse_requirement_line(line)
        if result is not None:
            deps[result[0]] = result[1]
    return deps


def _parse_requirement_line(raw_line: str) -> tuple[str, str] | None:
    """Parse a single requirements.txt line into (name, version) or None."""
    line = raw_line.strip()
    if not line or line.startswith(("#", "-", ".")):
        return None
    # Remove extras: package[extra1,extra2]>=1.0
    line = re.sub(r"\[.*?\]", "", line)
    # Remove environment markers: ; python_version >= "3.8"
    line = line.split(";")[0].strip()
    match = re.match(r"^([a-zA-Z0-9_.-]+)\s*(.*)", line)
    if match:
        name = match.group(1).lower().replace("-", "_")
        version = match.group(2).strip()
        return (name, version)
    return None


def parse_gemfile(path: Path) -> dict[str, str]:
    """Parse Gemfile for gem declarations.

    Handles lines like:
        gem 'rails', '~> 7.0'
        gem "pg"
    """
    deps: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return deps

    for line in text.splitlines():
        line = line.strip()
        match = re.match(r"""gem\s+['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?""", line)
        if match:
            name = match.group(1).lower()
            version = match.group(2) or ""
            deps[name] = version

    return deps
