"""Codex CLI ``config.toml`` generator (T7.3.e, ADR-026 §5).

Per ADR-026 §5, MCP servers reach Codex through ``~/.codex/config.toml``
(no CLI flag, unlike Claude's ``--mcp-config``). This module is the
analog of :mod:`claude_bridge.task_settings` for Codex: a pure builder
emitting TOML text + an I/O wrapper writing the file.

Design choices:

- **One set of TOML pieces.** The strings, keys and table headers come from
  :mod:`claude_bridge.codex_toml`. Round-trip tests via stdlib :mod:`tomllib`
  pin the contract.
- **Custom provider name "custom_local".** Codex reserves built-in
  provider IDs (``openai``, ``ollama``, ``lmstudio``) and refuses to let
  us override their config blocks. To redirect to a custom OpenAI-
  compatible endpoint (ollama, vLLM, LM Studio in custom mode) we
  declare a fresh provider named ``custom_local`` and point ``model_provider``
  at it. ``wire_api`` is fixed to ``"responses"`` per Codex spec —
  Chat Completions wire format is not currently a supported alternative.
- **MCP wire is stdio or HTTP, never both.** Codex's
  ``[mcp_servers.<id>]`` block is a discriminated union: stdio servers
  carry ``command``/``args``/``env``; HTTP servers carry ``url``. We
  expose two dataclasses (:class:`CodexMcpServerStdio`,
  :class:`CodexMcpServerHttp`) and let the caller pick — never mix
  fields in one block.

Hand-off: the council-agent at task-spawn time (T4.3 / future T7.3.e
consumer) calls :func:`write_codex_config_file` with a ``config_dir``
of ``Path.home() / ".codex"`` (per-VM) or a task-local directory if
``CODEX_HOME`` env override is supplied to the subprocess.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from claude_bridge.codex_toml import basic_string, header, key, string_array

# ---------------------------------------------------------------------------
# MCP server specs — typed inputs to the builder
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CodexMcpServerStdio:
    """A stdio-transport MCP server registration.

    Maps to a TOML block::

        [mcp_servers.<name>]
        command = "..."
        args = [...]

        [mcp_servers.<name>.env]
        KEY = "value"
    """

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] | None = None


@dataclass(frozen=True)
class CodexMcpServerHttp:
    """An HTTP-transport MCP server registration.

    Maps to a TOML block::

        [mcp_servers.<name>]
        url = "..."
    """

    name: str
    url: str


CodexMcpServerSpec = CodexMcpServerStdio | CodexMcpServerHttp


# ---------------------------------------------------------------------------
# Pure builder
# ---------------------------------------------------------------------------


def build_codex_config_toml(
    *,
    model: str,
    mcp_servers: list[CodexMcpServerSpec],
    base_url: str | None = None,
    env_key: str = "OPENAI_API_KEY",
) -> str:
    """Return a complete ``config.toml`` text for Codex.

    Args:
        model: Model identifier (``gpt-5``, ``llama-3``, ...). Required
            non-empty.
        mcp_servers: Each MCP server registration; names must be unique.
        base_url: When set, redirect Codex to this OpenAI-compatible
            endpoint via a ``custom_local`` provider override
            (ollama / vLLM / LM Studio / etc). When ``None`` (default),
            Codex uses the built-in ``openai`` provider — read
            ``OPENAI_API_KEY`` from env, hit ``api.openai.com``.
        env_key: Environment variable Codex reads for the API key when
            ``base_url`` is set. Defaults to ``OPENAI_API_KEY`` (most
            OpenAI-compat endpoints accept this header). Required
            non-empty when ``base_url`` is set.

    Returns:
        Multi-line TOML text, terminating with ``\\n``. Suitable for
        :meth:`pathlib.Path.write_text`.

    Raises:
        ValueError: ``model`` empty; ``base_url`` is the empty string;
            ``env_key`` empty when ``base_url`` is set; duplicate
            ``mcp_servers`` names.
    """
    if not model:
        msg = "model must be non-empty"
        raise ValueError(msg)
    if base_url is not None:
        if not base_url:
            msg = "base_url must be non-empty when supplied"
            raise ValueError(msg)
        if not env_key:
            msg = "env_key must be non-empty when base_url is set"
            raise ValueError(msg)

    seen: set[str] = set()
    for spec in mcp_servers:
        if spec.name in seen:
            msg = f"duplicate mcp_servers name: {spec.name!r}"
            raise ValueError(msg)
        seen.add(spec.name)

    lines: list[str] = []

    # Top-level scalar keys.
    lines.append(f"model = {basic_string(model)}")
    if base_url is not None:
        lines.append('model_provider = "custom_local"')
    else:
        lines.append('model_provider = "openai"')

    # Custom provider override (only when base_url given).
    if base_url is not None:
        lines.append("")
        lines.append("[model_providers.custom_local]")
        lines.append('name = "Custom OpenAI-compatible endpoint"')
        lines.append(f"base_url = {basic_string(base_url)}")
        lines.append('wire_api = "responses"')
        lines.append(f"env_key = {basic_string(env_key)}")

    # MCP server registrations.
    for spec in mcp_servers:
        lines.append("")
        lines.append(header(("mcp_servers", spec.name)))
        if isinstance(spec, CodexMcpServerStdio):
            lines.append(f"command = {basic_string(spec.command)}")
            lines.append(f"args = {string_array(spec.args)}")
            # Env table goes in its OWN [...] section so we don't have
            # to inline-table it. Order: command/args first, env after.
            if spec.env:
                lines.append("")
                lines.append(header(("mcp_servers", spec.name, "env")))
                # Sort env keys for deterministic byte output —
                # diff-friendly, matches T7.2.c convention.
                for k in sorted(spec.env.keys()):
                    lines.append(f"{key(k)} = {basic_string(spec.env[k])}")
        else:
            # CodexMcpServerHttp
            lines.append(f"url = {basic_string(spec.url)}")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# IO wrapper
# ---------------------------------------------------------------------------


def write_codex_config_file(
    *,
    config_dir: Path,
    model: str,
    mcp_servers: list[CodexMcpServerSpec],
    base_url: str | None = None,
    env_key: str = "OPENAI_API_KEY",
) -> Path:
    """Write the generated TOML into ``<config_dir>/config.toml``.

    Creates ``config_dir`` (and any missing parents) when absent.
    Overwrites an existing file without complaint — re-running setup
    is a normal flow.

    Args:
        config_dir: Where Codex will look for its config. Per-VM:
            ``Path.home() / ".codex"``. Per-task (with ``CODEX_HOME``
            override on the subprocess env): the task's `.codex/`.
        model, mcp_servers, base_url, env_key: See
            :func:`build_codex_config_toml`.

    Returns:
        Absolute path to the written ``config.toml``.
    """
    text = build_codex_config_toml(
        model=model,
        mcp_servers=mcp_servers,
        base_url=base_url,
        env_key=env_key,
    )
    config_dir.mkdir(parents=True, exist_ok=True)
    target = config_dir / "config.toml"
    target.write_text(text, encoding="utf-8")
    return target.resolve()


# Re-export the union alias for callers that want a single import.
__all__ = [
    "CodexMcpServerHttp",
    "CodexMcpServerSpec",
    "CodexMcpServerStdio",
    "build_codex_config_toml",
    "write_codex_config_file",
]
