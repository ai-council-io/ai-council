"""An agent reading the problem feed sees a review finding's name first (ADR-162).

The feed carries the reviewer's short `title` beside the judgement (ADR-160). The
formatters print it as an attribute, so the agent reads what a row IS before the
paragraph that argues it — and a row with no title (every analyzer's) gains no
empty attribute that would read as "named nothing".
"""

from __future__ import annotations

from mcp_server.tools.formatters import format_problems, format_riskiest_problems

_MODEL_ROW = {
    "source": "model", "origin": "base", "severity": "high",
    "message": "The command string is built from caller input and run through a shell.",
    "title": "Shell command built from caller input",
    "file_path": "export_report.py", "line": 8, "rule": "correctness",
    "blast_radius": 0,
}
_ANALYZER_ROW = {
    "source": "sonarqube", "origin": "base", "severity": "low",
    "message": "Remove this unused import.", "title": "",
    "file_path": "a.py", "line": 5, "rule": "python:S1", "blast_radius": 0,
}


def test_a_problem_of_a_kind_is_named_by_its_title() -> None:
    out = format_problems({"kind": "correctness", "problems": [_MODEL_ROW], "total": 1})

    assert 'title="Shell command built from caller input"' in out


def test_a_row_with_no_title_carries_no_title_attribute() -> None:
    out = format_problems({"kind": "python:S1", "problems": [_ANALYZER_ROW], "total": 1})

    assert "title=" not in out


def test_a_hotspot_problem_is_named_by_its_title() -> None:
    out = format_riskiest_problems({
        "hotspots": [{
            "file_path": "export_report.py", "package": None, "blast_radius": 0,
            "risk_score": 3, "problem_count": 1,
            "by_severity": {"critical": 0, "high": 1, "medium": 0, "low": 0},
            "problems": [{**_MODEL_ROW, "kind": "correctness"}],
        }],
        "total": 1, "limit": 15,
    })

    assert 'title="Shell command built from caller input"' in out
