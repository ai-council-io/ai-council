"""What a client needs to call a tool travels in the part of the definition it delivers whole.

## What this does not do

* **It does not shorten a description.** One that is still longer than the client delivers after
  its `Args:` block has moved out stays long, and the gate
  (`tests/unit/test_mcp_server/test_every_tool_contract_reaches_the_client.py`) turns red so that
  a person rewrites the docstring. Cutting text here would be the client's truncation, one hop
  earlier and with the same loss.
* **It does not check that the documentation is TRUE** — only that every parameter has some and
  that no entry names a parameter the tool does not have (logged here, failed by the gate).
* **It does not reach a schema a client cached before a deploy.** That copy dies with the client's
  session, never with a commit.

## What was wrong, measured 2026-09-23

Claude Code delivers at most 2048 characters of an MCP tool's description — a JavaScript string
length, the tail replaced with `… [truncated]` — and the input schema whole, property
descriptions included. Measured by acting as this server's own client over `tools/list`: three
tools cut at exactly 2048, and `brief_me_on`, at 1788, arrived whole (the control).

Every tool here documents its parameters in a Google-style `Args:` block at the END of its
docstring, and FastMCP publishes the docstring as the description and a schema whose properties
carry a title and nothing else. So on the six tools past the cap the part cut off was precisely
the parameter documentation: `create_convention` (5125 characters, `Args:` at 2073) lost the whole
`binding_conditions` format, and a customer's agent assembled it from three consecutive refusals.

## What this does

Each `Args:` entry becomes the `description` of the property it documents; the description keeps
everything else, `inspect.cleandoc`-ed. The published schema is then kept inside the JSON Schema
subset every client accepts: local `$ref`s are inlined, `discriminator` (an OpenAPI keyword) is
dropped, `oneOf` becomes `anyOf` and `const` a one-value `enum`. The server published none of
those until typed arguments arrived, and a client that rejects one keyword rejects the whole tool
set with it.

A tool marked `ReadOnly` (and not `Write`) in `mcp_tool_profiles.yml` also says so to the client:
`readOnlyHint: true` in its annotations. Codex 0.169.0 runs such a tool without asking the person
and asks — or, under `approval_policy = "never"`, refuses — for any other (measured 2026-12-01,
HK-7.24; gate `test_a_tool_that_only_reads_says_so_to_the_client.py`). The hint therefore means
"a client may run this without asking", and a tool marked `ModelRun` does not carry it even when it
writes nothing: it starts a model run the project pays for on material the caller sends
(`review_supplied_diff`, HK-7.28). The markers are the claim; nothing here checks that a tool really
writes nothing or reaches no model.

It runs LAST in `server.main`, after `strict_arguments` — which regenerates `Tool.parameters` from
the argument model and would otherwise drop all of the above — and it seals `add_tool`, so a tool
registered later is published the same way. The gate pins that order.
"""

from __future__ import annotations

import inspect
import logging
import re
import textwrap
from typing import TYPE_CHECKING, Any

from ai_council_shared.tools.profiles import ToolMarker
from mcp.types import ToolAnnotations

from mcp_server.extension import marker_registry

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

#: How much of a tool's description Claude Code delivers, in JavaScript string length.
CLIENT_DESCRIPTION_CAP = 2048

_PUBLISHED_FLAG = "_ai_council_contract_published"
_SEAL_FLAG = "_ai_council_contract_sealed"
#: Entries a docstring documents under a name the tool does not have. Kept on the tool so the gate
#: can fail on them: such an entry's text would otherwise be dropped with nothing saying so.
STRAY_ATTR = "_ai_council_contract_stray"

_ARGS_HEADER = re.compile(r"Args:\s*")
_ENTRY = re.compile(
    r"(?P<indent>[ \t]+)(?P<name>[A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:(?:[ \t]+(?P<rest>.*))?\s*",
)

#: Keys whose value is a map from NAMES to schemas — the names are data, never keywords.
_SCHEMA_MAPS = frozenset({"properties", "patternProperties"})
#: Keys whose value is data, never a schema.
_DATA_KEYS = frozenset({"default", "examples", "enum"})


def client_length(text: str) -> int:
    """Length as the client measures it: UTF-16 code units, the length of a JavaScript string."""
    return len(text.encode("utf-16-le")) // 2


def _entry_text(lines: list[str]) -> str:
    """An entry's text: its first line, then its continuation without the common indent.

    A blank line inside the entry is kept — it separates the entry's own paragraphs.
    """
    first = lines[0].strip()
    rest = textwrap.dedent("\n".join(lines[1:])).rstrip()
    if not rest.strip():
        return first
    return f"{first}\n{rest}".strip() if first else rest.strip()


def split_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """A docstring as (description without its `Args:` block, {parameter: its documentation}).

    The block starts at a line reading exactly `Args:` and ends at the first non-blank line back
    at the left margin. Inside it, a line at the entries' own indentation that reads
    `name:` or `name (type):` starts an entry; everything deeper — or blank — continues the current
    one, so an indented example full of colons stays where it is.
    """
    lines = inspect.cleandoc(doc or "").splitlines()
    start = next((i for i, line in enumerate(lines) if _ARGS_HEADER.fullmatch(line)), None)
    if start is None:
        return "\n".join(lines).strip(), {}

    entries: dict[str, list[str]] = {}
    current: str | None = None
    indent: int | None = None
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line[:1].isspace():
            break
        match = _ENTRY.fullmatch(line)
        if match and (indent is None or len(match["indent"]) == indent):
            indent = len(match["indent"])
            current = str(match["name"])
            entries[current] = [match["rest"] or ""]
        elif current is not None:
            entries[current].append(line)
        end += 1

    description = "\n".join(lines[:start] + lines[end:]).strip()
    description = re.sub(r"\n{3,}", "\n\n", description)
    return description, {name: _entry_text(body) for name, body in entries.items()}


def _portable(node: Any, defs: dict[str, Any], seen: tuple[str, ...]) -> Any:  # noqa: ANN401
    if isinstance(node, list):
        return [_portable(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        name = str(node["$ref"]).rsplit("/", 1)[-1]
        if name in seen or name not in defs:
            msg = f"schema reference {node['$ref']!r} cannot be inlined"
            raise ValueError(msg)
        target = _portable(defs[name], defs, (*seen, name))
        siblings = _portable({k: v for k, v in node.items() if k != "$ref"}, defs, seen)
        return {**target, **siblings}
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("$defs", "discriminator"):
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: _portable(sub, defs, seen) for name, sub in value.items()}
        elif key in _DATA_KEYS:
            out[key] = value
        elif key == "const":
            out["enum"] = [value]
        elif key == "oneOf":
            out["anyOf"] = _portable(value, defs, seen)
        else:
            out[key] = _portable(value, defs, seen)
    return out


def portable_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """`schema` inside the JSON Schema subset every client accepts — see the module docstring."""
    return _portable(schema, dict(schema.get("$defs") or {}), ())


def publish_tool_contract(tool: object) -> bool:
    """Move the tool's parameter documentation into its schema; False when already published.

    Idempotent, and it never raises: a tool that cannot be published must not stop the server
    from starting — the gate is where that fails.
    """
    if getattr(tool, _PUBLISHED_FLAG, False):
        return False
    parameters = getattr(tool, "parameters", None)
    if not isinstance(parameters, dict):
        return False
    name = getattr(tool, "name", "?")
    description, documented = split_docstring(getattr(tool, "description", "") or "")

    properties = parameters.get("properties") or {}
    for param, spec in properties.items():
        text = documented.get(param)
        if text and isinstance(spec, dict) and not spec.get("description"):
            spec["description"] = text
    stray = sorted(set(documented) - set(properties))
    setattr(tool, STRAY_ATTR, stray)
    if stray:
        logger.warning("tool %s documents parameters it does not have: %s", name, stray)

    try:
        published = portable_schema(parameters)
    except ValueError:
        logger.warning("tool %s: schema left as generated", name, exc_info=True)
        published = parameters
    tool.parameters = published  # type: ignore[attr-defined]
    tool.description = description  # type: ignore[attr-defined]
    setattr(tool, _PUBLISHED_FLAG, True)
    if client_length(description) > CLIENT_DESCRIPTION_CAP:
        logger.warning(
            "tool %s: description is %d characters, over the %d the client delivers",
            name, client_length(description), CLIENT_DESCRIPTION_CAP,
        )
    return True


def tools_that_only_read() -> frozenset[str]:
    """The tools marked `ReadOnly`, and neither `Write` nor `ModelRun` — open and extension tools alike."""
    registry = marker_registry()
    return frozenset(
        name for name, markers in registry.tool_markers.items()
        if ToolMarker.ReadOnly in markers and not markers & {ToolMarker.Write, ToolMarker.ModelRun}
    )


def publish_read_only_hint(tool: object, readers: frozenset[str]) -> None:
    """`readOnlyHint: true` on a tool that only reads, keeping any other annotation it carries."""
    if getattr(tool, "name", None) not in readers:
        return
    current = getattr(tool, "annotations", None)
    hinted = current.model_copy(update={"read_only_hint": True}) if current else ToolAnnotations(read_only_hint=True)
    tool.annotations = hinted  # type: ignore[attr-defined]


def publish_tool_contracts(mcp_instance: MCPServer) -> int:
    """Publish every tool registered now, and every tool registered later.

    Returns how many tools this sweep published, so the caller logs a measured number.
    """
    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    readers = tools_that_only_read()
    for tool in list(tool_manager._tools.values()):  # noqa: SLF001
        publish_read_only_hint(tool, readers)
    published = sum(
        1 for tool in list(tool_manager._tools.values())  # noqa: SLF001
        if publish_tool_contract(tool)
    )
    _seal_against_late_registration(tool_manager, readers)
    logger.info("tool contract: %d tool(s) now carry their parameter docs in the schema", published)
    return published


def _seal_against_late_registration(tool_manager: object, readers: frozenset[str]) -> None:
    """A tool registered after the sweep is published on the way in — outermost, after strict."""
    original = getattr(tool_manager, "add_tool", None)
    if original is None or getattr(original, _SEAL_FLAG, False):
        return

    def add_tool(*args: object, **kwargs: object) -> object:
        result = original(*args, **kwargs)
        publish_read_only_hint(result, readers)
        publish_tool_contract(result)
        return result

    setattr(add_tool, _SEAL_FLAG, True)
    tool_manager.add_tool = add_tool  # type: ignore[attr-defined]


__all__ = [
    "CLIENT_DESCRIPTION_CAP",
    "STRAY_ATTR",
    "client_length",
    "portable_schema",
    "publish_read_only_hint",
    "publish_tool_contract",
    "publish_tool_contracts",
    "split_docstring",
    "tools_that_only_read",
]
