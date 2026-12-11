"""A tool that only reads tells the client so: `readOnlyHint` in its `tools/list` annotations.

## Why, measured 2026-12-01 (HK-7.24)

Codex 0.169.0 confirms every MCP tool call with the person unless the tool says it only reads.
Measured on a stand-in model and a two-tool stdio server under `approval_policy = "never"`: with
the server's approval mode unset, `auto` or `writes`, a tool carrying `readOnlyHint: true` ran and
an unmarked one was refused ("MCP tool call requires approval"); `prompt` refused both, `approve`
ran both — the control that the instrument sees a call go through. Council published no
annotations, so every `brief_me_on` and `list_knowledge` asked the person, and in `codex exec`
under `never` none ran at all.

## What this holds, on what `tools/list` actually answers

The hint is derived from the one classification the server already keeps
(`mcp_tool_profiles.yml`: `ReadOnly` / `Write`), read through the same loader the profile uses —
so a tool added next month is held to it without anyone listing it here. The population is the
served list (`mcp_roster.served_tools`), not the registry.

## A tool that starts a model the project pays for is not "only reading" (HK-7.28)

`review_supplied_diff` writes nothing into Council, so `ReadOnly` is literal for it — and it sends
code from the caller's machine to the project's reviewer, a model run the company pays for. A client
that runs `readOnlyHint` tools unasked (Codex) started that run without asking the person. Such a tool
carries `ModelRun` beside its other markers and publishes no hint. Which tools start a model run is
derived from the code, not listed here: a tool whose body calls a gateway-client method marked with
`mcp_server.model_run.starts_a_model_run` must carry `ModelRun`.

What it does not see: whether a tool marked `ReadOnly` really writes nothing — the marker is the
claim, and this gate only carries it to the client. Nor a model run reached through a client method
nobody marked, or through a helper the tool calls rather than in the tool's own body.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from ai_council_shared.tools.profiles import ToolMarker, load_profiles
from mcp_server import gateway_client
from mcp_server.model_run import marked_as_starting_a_model_run

from tests.unit.test_mcp_server.mcp_roster import served_tools

TOOLS_DIR = Path(gateway_client.__file__).parent / "tools"


def _hint(tool: dict[str, Any]) -> object:
    return (tool.get("annotations") or {}).get("readOnlyHint")


def _marked(marker: ToolMarker) -> set[str]:
    registry = load_profiles()
    return {name for name, markers in registry.tool_markers.items() if marker in markers}


def test_the_population_is_real() -> None:
    """The control: both sides below would pass over an empty or foreign list."""
    served = {tool["name"] for tool in served_tools()}
    assert {"brief_me_on", "list_knowledge"} <= served & _marked(ToolMarker.ReadOnly)
    assert {"store_knowledge", "delete_knowledge"} <= served & _marked(ToolMarker.Write)


def _model_run_methods() -> set[str]:
    """The gateway-client methods that say they start a model run the project pays for."""
    return {
        name for cls in gateway_client.AsyncHTTPClient.__mro__
        for name, method in vars(cls).items() if marked_as_starting_a_model_run(method)
    }


def _tools_calling(methods: set[str], tools: set[str]) -> set[str]:
    """The tools in ``tools`` whose own body calls one of ``methods`` on any receiver."""
    reaching: set[str] = set()
    for module in sorted(TOOLS_DIR.glob("*.py")):
        for node in ast.parse(module.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in tools and any(
                isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in methods
                for call in ast.walk(node)
            ):
                reaching.add(node.name)
    return reaching


def test_the_model_run_population_is_real() -> None:
    """The control: the two roads to the project's reviewer are found, and the tools on them."""
    methods = _model_run_methods()
    assert {"run_review", "review_supplied_diff"} <= methods, methods
    served = {tool["name"] for tool in served_tools()}
    assert {"review_supplied_diff", "review_local_changes"} <= _tools_calling(methods, served)


def test_every_tool_that_starts_a_model_run_is_marked_so() -> None:
    served = {tool["name"] for tool in served_tools()}
    unmarked = sorted(_tools_calling(_model_run_methods(), served) - _marked(ToolMarker.ModelRun))
    assert not unmarked, (
        "these tools start a model the project pays for but are not marked ModelRun in "
        f"mcp_tool_profiles.yml, so a client may run them as if they only read: {unmarked}"
    )


def test_no_tool_that_starts_a_model_run_claims_to_only_read() -> None:
    runners = _marked(ToolMarker.ModelRun)
    claiming = sorted(tool["name"] for tool in served_tools() if tool["name"] in runners and _hint(tool) is True)
    assert not claiming, (
        "these tools start a model the project pays for and tell the client they only read, so Codex "
        f"sends the person's code to the reviewer without asking: {claiming}"
    )


def test_every_tool_that_only_reads_says_so() -> None:
    readers = _marked(ToolMarker.ReadOnly) - _marked(ToolMarker.Write) - _marked(ToolMarker.ModelRun)
    silent = sorted(tool["name"] for tool in served_tools() if tool["name"] in readers and _hint(tool) is not True)
    assert not silent, (
        "these tools are marked ReadOnly in mcp_tool_profiles.yml but do not say so to the client, "
        f"so Codex asks the person before every call and `codex exec` refuses them: {silent}"
    )


def test_no_tool_that_writes_claims_to_only_read() -> None:
    writers = _marked(ToolMarker.Write)
    claiming = sorted(tool["name"] for tool in served_tools() if tool["name"] in writers and _hint(tool) is True)
    assert not claiming, (
        f"these tools write and tell the client they only read, so Codex runs them unasked: {claiming}"
    )


def test_the_hint_comes_from_the_start_up_pass_not_from_a_decorator() -> None:
    """Without the pass nothing carries the hint: the classification has one home, the YAML."""
    hinted = sorted(tool["name"] for tool in served_tools(contract=False) if _hint(tool) is True)
    assert not hinted, f"a hint set outside the start-up pass, beside the YAML: {hinted}"
