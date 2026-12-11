"""Gemini CLI ``settings.json`` generator (T7.4.e, ADR-026 §5).

Per ADR-026 §5, MCP servers reach Gemini through ``~/.gemini/settings.json``
(no CLI flag, like Codex's TOML). This module is the analog of
:mod:`claude_bridge.codex_config` for Gemini: a pure builder emitting
the settings dict + an I/O wrapper writing the file.

Design choices:

- **Two typed inputs** for the discriminated MCP block:
  :class:`GeminiMcpServerStdio` (carries ``command``/``args``/``env``/``cwd``)
  and :class:`GeminiMcpServerHttp` (carries ``url``/``headers``). Per
  gemini-cli docs the precedence is ``httpUrl > url > command``; we use
  ``httpUrl`` for HTTP servers to make the wire shape unambiguous.
- **Underscore-in-name validation**. gemini-cli's policy engine splits
  server aliases on the first underscore after the ``mcp_`` prefix,
  causing security policies to fail silently when names contain
  underscores. We reject loudly at config-generation time.
- **Optional fields elided when unset** — keep the JSON terse.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# MCP server specs — typed inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GeminiMcpServerStdio:
    """A stdio-transport MCP server registration for Gemini."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] | None = None
    cwd: str | None = None
    timeout_ms: int | None = None


@dataclass(frozen=True)
class GeminiMcpServerHttp:
    """An HTTP-transport MCP server registration for Gemini.

    Uses the ``httpUrl`` JSON field (precedence: httpUrl > url > command
    per gemini-cli docs).
    """

    name: str
    url: str
    headers: dict[str, str] | None = None
    timeout_ms: int | None = None


GeminiMcpServerSpec = GeminiMcpServerStdio | GeminiMcpServerHttp


def _validate_server_name(name: str) -> None:
    if "_" in name:
        # gemini-cli docs: server aliases with underscores break the
        # policy engine's parsing (split on first `_` after `mcp_`
        # prefix). Reject loudly.
        msg = (
            f"MCP server name {name!r} contains an underscore; "
            "gemini-cli's policy engine parses underscores specially "
            "and security policies fail silently. Use hyphens "
            "instead (e.g. 'ai-council' not 'ai_council')."
        )
        raise ValueError(msg)


# ---------------------------------------------------------------------------
# Pure builder
# ---------------------------------------------------------------------------


def build_gemini_settings_json(
    *,
    model: str,
    mcp_servers: list[GeminiMcpServerSpec],
) -> dict[str, Any]:
    """Return a JSON-serialisable settings dict for Gemini CLI.

    Args:
        model: Default model identifier (e.g. ``gemini-2.5-pro``).
        mcp_servers: MCP server registrations; names must be unique
            and underscore-free.

    Returns:
        Dict suitable for ``json.dumps`` or further composition.

    Raises:
        ValueError: empty ``model``; duplicate server names; underscore
            in server name; empty ``url``/``command`` in a spec.
    """
    if not model:
        msg = "model must be non-empty"
        raise ValueError(msg)

    seen: set[str] = set()
    servers: dict[str, dict[str, Any]] = {}
    for spec in mcp_servers:
        if spec.name in seen:
            msg = f"duplicate mcp_servers name: {spec.name!r}"
            raise ValueError(msg)
        seen.add(spec.name)
        _validate_server_name(spec.name)

        if isinstance(spec, GeminiMcpServerStdio):
            if not spec.command:
                msg = (
                    f"stdio MCP server {spec.name!r}: command must be "
                    "non-empty"
                )
                raise ValueError(msg)
            entry: dict[str, Any] = {
                "command": spec.command,
                "args": list(spec.args),
            }
            if spec.env:
                entry["env"] = dict(spec.env)
            if spec.cwd:
                entry["cwd"] = spec.cwd
            if spec.timeout_ms is not None:
                entry["timeout"] = spec.timeout_ms
            servers[spec.name] = entry
        else:
            # GeminiMcpServerHttp
            if not spec.url:
                msg = (
                    f"http MCP server {spec.name!r}: url must be non-empty"
                )
                raise ValueError(msg)
            entry = {"httpUrl": spec.url}
            if spec.headers:
                entry["headers"] = dict(spec.headers)
            if spec.timeout_ms is not None:
                entry["timeout"] = spec.timeout_ms
            servers[spec.name] = entry

    return {
        "model": model,
        "mcpServers": servers,
    }


# ---------------------------------------------------------------------------
# IO wrapper
# ---------------------------------------------------------------------------


def write_gemini_settings_file(
    *,
    config_dir: Path,
    model: str,
    mcp_servers: list[GeminiMcpServerSpec],
) -> Path:
    """Write the generated settings into ``<config_dir>/settings.json``.

    Creates ``config_dir`` (and any missing parents) when absent.
    Overwrites existing file without complaint.

    Args:
        config_dir: Where Gemini will look for its config. Per-VM:
            ``Path.home() / ".gemini"``. Per-task: a task-local dir
            with ``GEMINI_HOME`` (or analogous) env override on the
            subprocess if Gemini supports it; until then per-VM is the
            only deployment shape.
        model, mcp_servers: See :func:`build_gemini_settings_json`.

    Returns:
        Absolute path to the written ``settings.json``.
    """
    data = build_gemini_settings_json(model=model, mcp_servers=mcp_servers)
    config_dir.mkdir(parents=True, exist_ok=True)
    target = config_dir / "settings.json"
    target.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target.resolve()


__all__ = [
    "GeminiMcpServerHttp",
    "GeminiMcpServerSpec",
    "GeminiMcpServerStdio",
    "build_gemini_settings_json",
    "write_gemini_settings_file",
]
