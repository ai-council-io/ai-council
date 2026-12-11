"""A call whose parameters were glued into one string is refused before anything is written.

Production, 2026-09-22 (System Health): a distilled knowledge entry's BODY held
`…</content><title>…<tags>…`, and four of five agent impediment reports carried `could_not` values
ending in `</could_not> <parameter name="worked_around">…` with the following fields empty. The
model had closed a parameter with its own name and written the next ones INSIDE its value; the
server validated the result as one long string and stored it — 27 live knowledge entries in five
projects carry such markup.

The guard: a string argument `F` in which `</F>` is followed — after whitespace only — by the
opening of ANOTHER parameter of the same tool (`<G>` or `<parameter name="G"`). The sibling names
come from the tool's own argument model, so a tool added tomorrow is covered without a list.

The controls are the other half: markup about a name the tool does not have, a lone `</content>`,
a quotation with words between the tags, and the glued shape itself quoted as Markdown code (inline
or fenced) must all still pass — a guard that refuses prose about markup would make this very
defect impossible to write about. The code case is not hypothetical: the knowledge entry for
ADR-135 quotes the shape in backticks, and the first version of this guard refused it (2026-09-23).

The same production read found a milder shape three times as often: 19 of the 27 entries simply
END with `</content>` (twice followed by `</invoke>`), their bodies and metadata intact. Nothing was
displaced, so refusing would make an agent resend a whole body to lose one tag; the guard cuts that
tail instead, as ADR-054 repairs what is simple. Its controls: a value that OPENS its own tag keeps
the close (a quotation of XML), and a close of any other name is left alone.

Driven against the REAL registry, in a child process, for the reason
`test_unknown_arguments_are_refused.py` gives: importing the server mutates the registry.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_CHILD = '''
import json, pkgutil, importlib
import mcp_server.tools
for m in pkgutil.iter_modules(mcp_server.tools.__path__):
    try:
        importlib.import_module(f"mcp_server.tools.{m.name}")
    except Exception:
        pass
from mcp_server.server import _bootstrap_strict_arguments, mcp
_bootstrap_strict_arguments()
tools = mcp._tool_manager._tools

def attempt(tool, args):
    try:
        model = tools[tool].fn_metadata.arg_model.model_validate(args)
        return {"refused": False, "message": "", "values": model.model_dump(mode="json")}
    except Exception as exc:
        return {"refused": True, "message": str(exc), "values": {}}

KN = {"title": "t", "project": "p"}
out = {
    "impediment_glued": attempt("report_impediment", {
        "could_not": 'store the entry</could_not> <parameter name="worked_around">wrote it down',
    }),
    "knowledge_glued": attempt("store_knowledge", {
        **KN, "content": "The body.</content>\\n<title>Another title</title><tags>a,b</tags>",
    }),
    # The SAME shape as a glue — a close of this field, then a parameter opening — except the name
    # is one store_knowledge does not have. Without the close, this control could not tell a guard
    # that checks sibling names from one that does not (a mutation adding `query` survived it).
    "control_foreign_name": attempt("store_knowledge", {
        **KN, "content": 'Quoted call: </content> <parameter name="query">auth</parameter>',
    }),
    "control_lone_close": attempt("store_knowledge", {
        **KN, "content": "An HTML fragment ends with </content> and nothing else.",
    }),
    "control_quotation": attempt("store_knowledge", {
        **KN, "content": "The body held </content> and, further on, a <title> tag.",
    }),
    # The glued shape itself, quoted as Markdown code — how a note about this defect writes it.
    # Found 2026-09-23: the knowledge entry for ADR-135 has exactly this line, and the guard
    # refused it, so the note documenting the defect could not have been stored.
    "control_code_span": attempt("store_knowledge", {
        **KN, "content": "The body held `...</content><title>...<tags>...` in the end.",
    }),
    "control_fenced": attempt("store_knowledge", {
        **KN, "content": 'Example:\\n```\\nbody</content>\\n<parameter name="tags">["a"]\\n```\\nWhat it wrote.',
    }),
    "control_clean": attempt("report_impediment", {"could_not": "reach the gateway"}),
    # The production majority: the body is whole and only the call's own close leaked.
    "tail_close": attempt("store_knowledge", {**KN, "content": "The body.\\n</content>\\n"}),
    "tail_close_then_invoke": attempt("store_knowledge", {
        **KN, "content": "The body.</content>\\n</invoke>\\n",
    }),
    "tail_close_impediment": attempt("report_impediment", {"could_not": "reach the gateway</could_not>"}),
    "tail_close_doubled": attempt("store_knowledge", {
        **KN, "content": "The body.\\n</content>\\n</content>",
    }),
    "control_tail_quoted_xml": attempt("store_knowledge", {
        **KN, "content": "The feed entry:\\n<content>kept</content>",
    }),
    "control_tail_other_name": attempt("store_knowledge", {**KN, "content": "Ends with </title>"}),
}

@mcp.tool()
async def zzz_late_glue_probe(first: str, second: str = "") -> str:
    return first

out["late_tool_glued"] = attempt("zzz_late_glue_probe", {"first": "x</first><second>y"})
out["late_tool_tail"] = attempt("zzz_late_glue_probe", {"first": "x</first>"})
print(json.dumps(out))
'''


@pytest.fixture(scope="module")
def outcomes() -> dict:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "all",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        "PYTHONPATH": str(_REPO / "services" / "mcp-server" / "src")
        + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    result = subprocess.run(
        [sys.executable, "-c", _CHILD],
        check=False, capture_output=True, text=True, env=env, cwd=str(_REPO), timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_impediment_shape_seen_in_production_is_refused(outcomes: dict) -> None:
    glued = outcomes["impediment_glued"]
    assert glued["refused"], "the report would have been stored with its fields inside `could_not`"
    assert "could_not" in glued["message"] and "worked_around" in glued["message"], glued["message"]
    assert "nothing was" in glued["message"].lower(), "the refusal says nothing was written"


def test_the_knowledge_shape_seen_in_production_is_refused(outcomes: dict) -> None:
    glued = outcomes["knowledge_glued"]
    assert glued["refused"]
    assert "content" in glued["message"] and "title" in glued["message"], glued["message"]


@pytest.mark.parametrize(
    "case",
    [
        "control_foreign_name", "control_lone_close", "control_quotation", "control_clean",
        "control_code_span", "control_fenced",
    ],
)
def test_prose_about_markup_still_passes(outcomes: dict, case: str) -> None:
    assert not outcomes[case]["refused"], outcomes[case]["message"]


@pytest.mark.parametrize(
    ("case", "kept"),
    [
        ("control_code_span", "The body held `...</content><title>...<tags>...` in the end."),
        ("control_fenced", 'Example:\n```\nbody</content>\n<parameter name="tags">["a"]\n```\nWhat it wrote.'),
    ],
)
def test_markup_quoted_as_code_is_stored_whole(outcomes: dict, case: str, kept: str) -> None:
    assert outcomes[case]["values"]["content"] == kept, outcomes[case]["values"]


def test_a_tool_registered_after_the_bootstrap_is_guarded_too(outcomes: dict) -> None:
    assert outcomes["late_tool_glued"]["refused"], (
        "the guard rides the seal on add_tool, as strictness does — a late tool is covered"
    )
    assert outcomes["late_tool_tail"]["values"].get("first") == "x", outcomes["late_tool_tail"]


@pytest.mark.parametrize(
    ("case", "field", "stored"),
    [
        ("tail_close", "content", "The body."),
        ("tail_close_then_invoke", "content", "The body."),
        ("tail_close_impediment", "could_not", "reach the gateway"),
        ("tail_close_doubled", "content", "The body."),
    ],
)
def test_the_calls_own_close_at_the_end_is_cut_and_the_value_kept(
    outcomes: dict, case: str, field: str, stored: str,
) -> None:
    outcome = outcomes[case]
    assert not outcome["refused"], (
        "nothing was displaced, so the call goes through: " + outcome["message"]
    )
    assert outcome["values"][field] == stored, outcome["values"][field]


@pytest.mark.parametrize(
    ("case", "kept"),
    [
        ("control_tail_quoted_xml", "The feed entry:\n<content>kept</content>"),
        ("control_tail_other_name", "Ends with </title>"),
    ],
)
def test_a_close_that_is_part_of_the_text_stays(outcomes: dict, case: str, kept: str) -> None:
    outcome = outcomes[case]
    assert not outcome["refused"], outcome["message"]
    assert outcome["values"]["content"] == kept, outcome["values"]["content"]
