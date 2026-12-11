"""The defect register's status rules, derived from `defects_tool` into the case file the Defects page is held to.

`update_defect` (Python) and the Defects page (TypeScript, `ui/src/features/defects/lib/defect-register.ts`) move a
defect's status by one set of rules; the register's counts are graph-service's (`defect_tags.register_counts`), and
the page's own count of its rows is held to them here. This module derives the cases from the Python; the case file
it writes is read by `tests/unit/test_mcp_server/test_the_defect_page_moves_a_status_by_the_tool_s_rules.py`
(against the Python, and against this derivation) and by `defect-register.test.ts` (against the TypeScript).

A rule changes in `defects_tool` first; then `uv run --frozen python -m tests.defect_register_cases` rewrites the
file, and the TypeScript is changed until its test is green again.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from graph_service.domain.knowledge import defect_tags
from mcp_server.tools import defects_tool as dt

CASES_FILE = Path(__file__).resolve().parents[1] / "ui/src/features/defects/lib/__fixtures__/defect-register-cases.json"

#: The date every expected section carries; the code under test takes it as an argument.
TODAY = "2026-12-04"
_BASE = ["defect", "ui", "defect-severity-major", "defect-component-ui", "measured"]
_EVIDENCE = {"note": "Reproduced on the stand.", "evidence": "test_x seen red on the old code, green on the new"}


def _with_status(*statuses: str) -> list[str]:
    return [*_BASE[:2], *(f"defect-status-{s}" for s in statuses), *_BASE[2:]]


CURRENT: dict[str, list[str]] = {
    "none": list(_BASE),
    **{s: _with_status(s) for s in dt.STATUSES},
    "several": _with_status("open", "fixed"),
}


def _case(name: str, tags: list[str], status: str, **said: str) -> dict[str, Any]:
    change = dt.StatusChange(status, said.get("note", ""), said.get("evidence", ""),
                             said.get("severity", ""), said.get("component", ""))
    new_tags = dt.changed_tags(tags, change)
    unchanged = set(new_tags) == set(tags)
    refusal = "" if unchanged else dt.change_refusal(dt.DefectTags.of(tags), change)
    written = not (unchanged or refusal)
    before = dt.DefectTags.of(tags).status_label
    return {
        "name": name, "tags": tags,
        "change": {"status": status, "note": change.note, "evidence": change.evidence,
                   "severity": change.severity, "component": change.component},
        "unchanged": unchanged, "refusal": refusal,
        "tags_after": new_tags if written else [],
        "section": dt.status_section(before, change, TODAY) if written else "",
    }


def _changes() -> list[dict[str, Any]]:
    cases = [_case(f"{cur} -> {t}", tags, t, **_EVIDENCE) for cur, tags in CURRENT.items() for t in dt.STATUSES]
    cases += [_case(f"open -> {t} with nothing said", CURRENT["open"], t) for t in ("fixed", "duplicate", "wontfix")]
    return [
        *cases,
        _case("open -> fixed with whitespace evidence", CURRENT["open"], "fixed", evidence="   "),
        _case("open -> wontfix with a note only", CURRENT["open"], "wontfix", note="Owner keeps the behaviour."),
        _case("open -> in-progress with no words", CURRENT["open"], "in-progress"),
        _case("open, same status, new severity", CURRENT["open"], "open", severity="blocker"),
        _case("open, same status, new component", CURRENT["open"], "open", component="graph-service"),
        _case("open -> fixed, status tag last", [*_BASE, "defect-status-open"], "fixed", **_EVIDENCE),
    ]


def _register() -> dict[str, Any]:
    rows = [
        *(CURRENT[k] for k in ("open", "in-progress", "fixed", "wontfix", "duplicate", "none", "several")),
        ["defect", "defect-status-open", "defect-severity-blocker", "defect-component-graph-service"],
        ["defect", "defect-status-open", "defect-component-ui"],
        ["defect", "defect-status-in-progress", "defect-severity-minor", "defect-severity-major",
         "defect-component-ui"],
    ]
    tagged = [dt.DefectTags.of(t) for t in rows]
    # The counts are graph-service's (DF-7.7): the one function `GetDefectRegister` counts with.
    counts = defect_tags.register_counts(rows)
    return {
        "rows": [{"tags": t, "status": d.status_label, "severity": d.severity, "component": d.component}
                 for t, d in zip(rows, tagged, strict=True)],
        "by_status": counts["by_status"],
        "open_by_severity": counts["open_by_severity"],
    }


def build_cases() -> dict[str, Any]:
    """Every case, as `defects_tool` answers it today."""
    fqns = ("a1000000-0000-4000-8000-000000000001::knowledge/note/b3a8fbb4c3f7456b89216ffdd90dd580",
            "p::knowledge/decision/abc")
    return {
        "today": TODAY,
        "transitions": {k: sorted(v) for k, v in dt.NEXT_STATUS.items()},
        "changes": _changes(),
        "appends": [{"body": b, "section": "## Status x\n", "joined": dt.appended(b, "## Status x\n")}
                    for b in ("", "text", "text\n", "text\n\n")],
        "register": _register(),
        "short_ids": [{"fqn": f, "id": dt.short_id(f)} for f in fqns],
    }


def render(cases: dict[str, Any]) -> str:
    return json.dumps(cases, ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    CASES_FILE.write_text(render(build_cases()), encoding="utf-8")
