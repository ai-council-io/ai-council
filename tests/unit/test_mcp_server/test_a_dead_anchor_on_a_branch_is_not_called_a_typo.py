"""A `no_match` anchor whose file lives on a branch gets its own group and its own advice.

The plain `no_match` advice is written for a typo, a constant, or code outside the analysed
snapshot — every one of them something the author should go and fix. For a file that exists only on
a branch (production 2026-09-22: three anchors on files of `PROJ-10454`) there is nothing to fix: the
linker binds knowledge to the base graph, and the anchor starts delivering once the branch reaches
the base. Sending that author to the typo advice is the "guard measured right and prescribed
something inapplicable" shape this project has recorded four times already.

The binding comes from graph-service as a plain dict; `on_branches` is what the linker recorded.
"""

from __future__ import annotations

import re

from mcp_server.tools.formatters import fmt_dead_anchors


def _render(bindings: list[dict[str, object]]) -> str:
    return "\n".join(
        fmt_dead_anchors(
            {"pattern_bindings": bindings}, linked=0, patterns=[str(b["pattern"]) for b in bindings],
        ),
    )


def test_an_anchor_found_on_a_branch_is_grouped_apart_and_names_the_branch() -> None:
    rendered = _render([
        {"pattern": "crm_report_builder.py", "matched": 0, "verdict": "no_match",
         "on_branches": ["PROJ-10454"]},
        {"pattern": "no_such_thing.py", "matched": 0, "verdict": "no_match"},
    ])

    branch_group = re.search(r"<only_on_branch count=\"1\">(.*?)</only_on_branch>", rendered, re.S)
    assert branch_group is not None, rendered
    assert "nothing to fix" in branch_group.group(1).lower()
    assert re.search(r'<anchor pattern="crm_report_builder\.py"[^>]*branches="PROJ-10454"', rendered)
    typo_group = re.search(r'<no_match count="(\d+)">', rendered)
    assert typo_group is not None and typo_group.group(1) == "1", (
        "control: the real miss stays under the plain advice, and only it"
    )
    assert rendered.count("<anchor ") == 2, "each anchor is listed exactly once"


def test_without_a_recorded_branch_nothing_changes() -> None:
    rendered = _render([{"pattern": "no_such_thing.py", "matched": 0, "verdict": "no_match"}])

    assert "only_on_branch" not in rendered
    assert '<no_match count="1">' in rendered
