"""Everything a client needs to call a tool arrives in the part of the definition it delivers whole.

## What was wrong, measured 2026-09-23

Claude Code delivers at most 2048 characters of an MCP tool's description (a JavaScript string
length; the rest is replaced by `… [truncated]`) and the input schema whole. Measured by acting
as this server's own client over `tools/list`: three tools cut at exactly 2048, and the control,
`brief_me_on` at 1788, arrived whole.

Every docstring here documents its parameters in an `Args:` block at the END. So on the six tools
past the cap the part cut off was precisely the parameter documentation — `create_convention`
(5125 characters, `Args:` at 2073) lost the entire `binding_conditions` format, and a customer's
agent reconstructed it from three consecutive refusals. The schema could not make up for it:
every property carried a title and nothing else.

## What this gate holds, on what `tools/list` actually answers

The population is read the one correct way (`mcp_roster.served_tools`: a subprocess, profile
`all`, the bootstrap passes that rewrite the answer, then the server's own `list_tools()`), so a
tool added next month is held to the same promise without anyone listing it.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import mcp_server.server as server_module
import pytest
from mcp_server.tool_contract import CLIENT_DESCRIPTION_CAP, client_length

from tests.unit.test_mcp_server.mcp_roster import served_tools, stray_documentation

#: The source of the module this process imports — not a path computed from where the test file
#: sits. A mutation run against a copy on PYTHONPATH reaches it only this way (measured: the
#: computed path kept reading the untouched file, and a reversed build order stayed green).
_SERVER = Path(inspect.getsourcefile(server_module) or server_module.__file__ or "")

#: Keywords the server does not publish. None was ever published before typed arguments arrived;
#: some clients reject or misread them, and a rejected schema takes the whole tool set down.
_NON_PORTABLE = ("$ref", "$defs", "discriminator", "oneOf", "const")


def _keys(node: object) -> set[str]:
    """Every key used anywhere in a schema — property NAMES included, which is conservative."""
    if isinstance(node, dict):
        found = set(node)
        for value in node.values():
            found |= _keys(value)
        return found
    if isinstance(node, list):
        return set().union(*(_keys(item) for item in node)) if node else set()
    return set()


def test_the_population_is_real() -> None:
    """The control: every assertion below would pass over an empty or foreign list."""
    names = {tool["name"] for tool in served_tools()}
    assert "create_convention" in names
    assert "brief_me_on" in names


def test_every_description_fits_what_the_client_delivers() -> None:
    over = {
        tool["name"]: client_length(str(tool.get("description") or ""))
        for tool in served_tools()
        if client_length(str(tool.get("description") or "")) > CLIENT_DESCRIPTION_CAP
    }
    assert not over, (
        f"these descriptions are longer than the {CLIENT_DESCRIPTION_CAP} characters Claude Code "
        "delivers, so their tails never reach the model — move detail into the Args entries "
        f"(they travel in the schema) or shorten the text: {over}"
    )


def test_every_parameter_carries_its_documentation_in_the_schema() -> None:
    undocumented = {
        tool["name"]: sorted(
            name for name, spec in tool["inputSchema"].get("properties", {}).items()
            if not str(spec.get("description") or "").strip()
        )
        for tool in served_tools()
    }
    undocumented = {name: params for name, params in undocumented.items() if params}
    assert not undocumented, (
        "these parameters reach the client with no description — document each one in the "
        f"tool docstring's Args: block: {undocumented}"
    )


def test_no_docstring_documents_a_parameter_the_tool_does_not_have() -> None:
    """Such an entry's text would be dropped on the way to the schema with nothing saying so —
    typically a line like `Note:` written at the entries' own indentation."""
    assert not stray_documentation()


def test_no_description_still_carries_the_args_block() -> None:
    """The block moved into the schema; a second copy in the description spends the cap twice."""
    carrying = [
        tool["name"] for tool in served_tools()
        if any(line.strip() == "Args:" for line in str(tool.get("description") or "").splitlines())
    ]
    assert not carrying


@pytest.mark.parametrize("keyword", _NON_PORTABLE)
def test_no_schema_uses_a_keyword_outside_the_portable_subset(keyword: str) -> None:
    using = [tool["name"] for tool in served_tools() if keyword in _keys(tool["inputSchema"])]
    assert not using, f"{keyword!r} is published by: {using}"


def test_the_binding_structure_is_in_create_conventions_schema() -> None:
    """The one argument whose format the customer's agent could not see. Its kinds are read
    off the served schema and compared with the contract the gateway validates with."""
    from ai_council_shared.convention_binding import CONDITION_TYPES

    tool = next(t for t in served_tools() if t["name"] == "create_convention")
    spec = tool["inputSchema"]["properties"]["binding_conditions"]
    published = json.dumps(spec)
    for kind in CONDITION_TYPES:
        assert f'"{kind}"' in published, f"{kind} is not visible in the published schema"
    assert "search_code" in spec["description"], "the pattern-writing advice travels with it"


def test_the_contract_is_the_last_pass_that_writes_what_a_client_reads() -> None:
    """A pass that regenerates a tool's schema AFTER the contract would drop the documentation
    and the portable form in silence. The strict-arguments pass does regenerate it, which is
    why the order is pinned rather than assumed."""
    tree = ast.parse(_SERVER.read_text())
    main = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    # Statements in source order — `ast.walk` is breadth-first and promises no order.
    bootstraps = [
        stmt.value.func.id for stmt in main.body
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
        and stmt.value.func.id.startswith("_bootstrap_")
    ]
    assert "_bootstrap_strict_arguments" in bootstraps
    assert bootstraps[-1] == "_bootstrap_tool_contract", bootstraps
