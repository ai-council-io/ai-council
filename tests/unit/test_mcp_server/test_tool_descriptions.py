"""Lint-style test: every MCP tool description must be trigger-first (A2).

The model picks tools by their descriptions. A description that reads like
reference documentation ("Get X for a project") never fires; one that reads
like a trigger ("Call BEFORE editing…", "Use INSTEAD of grep when…") does.
The first sentence of every tool docstring must tell the model WHEN to call.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

TOOLS_DIR = (
    Path(__file__).resolve().parents[3]
    / "services" / "mcp-server" / "src" / "mcp_server" / "tools"
)

# A trigger-first sentence starts with an imperative cue that encodes WHEN.
_TRIGGER_RE = re.compile(r"^(Call|Use)\b")


def _iter_tools() -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for f in sorted(TOOLS_DIR.glob("*.py")):
        tree = ast.parse(f.read_text())
        for node in tree.body:
            if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            if not any(
                "mcp.tool" in ast.unparse(d) or "profile_tool" in ast.unparse(d)
                for d in node.decorator_list
            ):
                continue
            doc = (ast.get_docstring(node) or "").strip()
            out.append((f.name, node.name, doc))
    return out


class TestTriggerFirstDescriptions:
    def test_all_tools_found(self) -> None:
        assert len(_iter_tools()) >= 40

    def test_every_tool_description_is_trigger_first(self) -> None:
        offenders = [
            f"{fname}:{tool} -> {doc.splitlines()[0][:80] if doc else '(no docstring)'}"
            for fname, tool, doc in _iter_tools()
            if not doc or not _TRIGGER_RE.match(doc)
        ]
        assert not offenders, (
            "Tool descriptions must start with a trigger (Call…/Use…):\n"
            + "\n".join(offenders)
        )
