"""A remedy a tool prints must be callable on that same tool.

The server tells a reader what to do next -- "list_knowledge(branch=\"*\") includes
them" -- and the reader types it. Since 2026-08-26 `branch` is not a parameter of any
tool (ADR: `branch` removed from every MCP tool, user decision) and the live server
refuses it by field name, so that remedy could not be executed by anyone who followed
it. The listing hint and the word-hits hint both carried it.

This is the same class the base already records for the empty listing, where the hint
advised a search that cannot work: a mechanism that names its own remedy has to name
one that exists, or it is worse than silence -- the reader stops looking, having done
what they were told.

BOTH SIDES ARE DERIVED, neither is listed:

    tool names + their parameters   the LIVE registry (mcp._tool_manager._tools)
    the mentions                    string literals in the tools package, by AST

A list would be written by the author who wrote the wrong hint, so it would carry the
same mistake. Deriving means a hint added tomorrow, for a tool written tomorrow, is
checked without anyone remembering this file exists.

WHAT THIS DOES NOT DO, and the second one cannot be fixed here:

1. It does not check whether the argument's VALUE is sensible, or whether the call
   would succeed. Only that the parameter is one the tool declares -- which is the
   half that was wrong, and the half a reader cannot discover without trying.

2. **It cannot reach a schema cached inside a client session, and that is a THIRD
   carrier of this same defect.** A client loads a tool's schema once and holds it for
   the session's life. After `branch` was removed (2026-08-26) a session that had
   already loaded the old schema went on believing `branch` was a parameter and
   `all_branches` was not -- so it read a live refusal as a server defect. Measured
   2026-08-27: two sessions disagreed about the interface for an hour, each correct
   about its own instrument, one reading the registry and one reading a copy taken
   before the change. This gate derives from `mcp._tool_manager._tools` in THIS
   process, so by construction it says nothing about a copy held elsewhere, and no
   repository-side check can: that carrier dies with the session or with a schema
   reload, never with a commit.

   The base measured the same thing from the other side a day earlier -- rendered
   schemas lie in BOTH directions, omitting `additionalProperties` that exists and
   showing `branch` that does not (`knowledge/decision/2831901546`), with the explicit
   conclusion that a rendered schema "does not even give an upper bound". The rule
   that follows, and the reason it is here rather than in a report: a client holding a
   cached interface is the worst source about what the server accepts, until it calls.
   Reload, or make one live call, before reporting that a documented parameter is
   refused.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

from tests.unit.test_mcp_server.mcp_roster import full_roster

# A mention looks like `tool_name(arg=` inside a string the server prints.
_MENTION = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(\s*([a-z_][a-z0-9_]*)\s*=")


def _tool_parameters() -> dict[str, set[str]]:
    """Every tool the server CAN register, and the parameters each declares.

    Read through the shared roster rather than by importing the server here. That
    import runs `apply_profile()` and returns 51 of 57 under the default profile, and
    the skip below turns a tool this gate cannot see into a tool it does not check:
    `tools.get(name)` is None, so the hint is passed over as if it named no tool at
    all. Measured 2026-09-01 — latent, 17 hints, none naming a hidden tool.
    """
    return {name: set(params) for name, params in full_roster().parameters.items()}


def _string_literals(path: pathlib.Path) -> list[str]:
    """Every string constant in the module, f-string pieces included.

    An f-string is a JoinedStr whose literal halves are Constants, so walking the
    whole tree for Constant catches `f'... list_knowledge(branch="*") ...'` without
    needing to reassemble the interpolation.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _tools_package() -> pathlib.Path:
    from mcp_server import tools

    return pathlib.Path(next(iter(tools.__path__)))


class TestAPrintedRemedyIsCallable:
    def test_no_hint_names_an_argument_its_tool_rejects(self) -> None:
        tools = _tool_parameters()
        assert tools, "the live registry is empty — the gate would pass on nothing"

        offenders: list[str] = []
        for path in sorted(_tools_package().rglob("*.py")):
            for text in _string_literals(path):
                for tool_name, arg in _MENTION.findall(text):
                    params = tools.get(tool_name)
                    if params is None or arg in params:
                        continue
                    offenders.append(
                        f"{path.name}: {tool_name}({arg}=...) — "
                        f"{tool_name} accepts {sorted(params)}",
                    )

        assert not offenders, (
            "a hint tells the reader to call an argument the tool refuses by name:\n"
            + "\n".join(offenders)
        )

    def test_the_gate_can_see_a_bad_hint(self) -> None:
        """Positive control: the matcher must fire on a hint known to be wrong.

        Without this, a regex that silently matched nothing would keep the gate green
        forever and read exactly like a clean result.
        """
        tools = _tool_parameters()
        listing = tools.get("list_knowledge")
        assert listing is not None, "list_knowledge is not registered"
        assert "branch" not in listing, (
            "branch is a parameter again — this control assumed it is not"
        )

        found = _MENTION.findall('so `list_knowledge(branch="*")` includes them.')
        assert found == [("list_knowledge", "branch")], found


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
