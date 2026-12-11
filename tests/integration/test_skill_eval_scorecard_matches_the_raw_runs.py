"""The scorecard's table cells are compared to the raw runs ROW BY ROW.

Not by presence. The first version of this check asked whether each figure appeared
ANYWHERE in the document, and a mutation walked straight through it: `67.9 s` is
printed twice — once in the tech-stack row, once in the closing paragraph — so
corrupting the row left the string in the document and the check stayed green. A
search that finds a number somewhere is not evidence the number is in its cell.

What it does NOT do: the raw material lives in `.benchmarks/`, deliberately outside
git (the user's decision, 2026-08-12). On a machine without it there is nothing to
compare against and every test here SKIPS with that said out loud — a scorecard
whose source is untracked cannot be verified from the repository, and pretending
otherwise would be worse than the gap.

## Where this gate runs (2026-11-17)

The scorecard was a file, `skill-evals.md`. It moved into the knowledge base (index
`knowledge/note/c94436c5642a4b109c02f7c7078c025c`) and the file was deleted, so the gate reads the scorecard
from a live stand's Neo4j through `tracker_from_stand.py` (it skips with the reason on a stand that does not
carry the index) and compares it to the raw runs on disk. It is an integration test for that reason: the
knowledge base is a running service, not a file in the checkout.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.integration import tracker_from_stand as stand

_REPO = Path(__file__).resolve().parents[2]
_RAW = _REPO / ".benchmarks" / "skill-evals"
_INDEX = "knowledge/note/c94436c5642a4b109c02f7c7078c025c"


def _doc_text() -> str:
    """The scorecard as one text: the entries the index's table names, in order."""
    return stand.read_tracker(_INDEX, "skill-evals scorecard").text

# "| tech-stack | 6/6 → 6/6 | 251.3 s → **67.9 s** | 66 383 → **23 634** |"
_ROW = re.compile(
    r"^\|\s*(?P<task>[a-z-]+)\s*\|"
    r"(?P<passed>[^|]+)\|"
    r"(?P<time>[^|]+)\|"
    r"(?P<tokens>[^|]+)\|",
)


def _numbers(cell: str) -> list[str]:
    """Both sides of a `base → with_skill` cell, bold markers and spaces stripped."""
    return [p.replace("**", "").replace(" ", " ").replace(" ", "").strip()
            for p in cell.split("→")]


def _raw_cells() -> dict[tuple[str, str, str], dict[str, object]]:
    # Keyed by (iteration, task, CONFIG) — a raw run exists per configuration,
    # while `_doc_rows` is keyed by (iteration, task) because one scorecard row
    # carries every configuration's figures side by side. The annotation said
    # two where the loop below writes three, so pyright read the unpack at the
    # comparison as a size mismatch.
    out: dict[tuple[str, str, str], dict[str, object]] = {}
    for iteration in sorted(_RAW.glob("iteration-*")):
        for task in sorted(p for p in iteration.iterdir() if p.is_dir()):
            for cfg in sorted(p for p in task.iterdir() if p.is_dir()):
                grading = cfg / "grading.json"
                if not grading.exists():
                    continue
                exp = json.loads(grading.read_text())["expectations"]
                tim = json.loads((cfg / "timing.json").read_text())
                out[(iteration.name, task.name.removeprefix("eval-"), cfg.name)] = {
                    "passed": sum(1 for e in exp if e["passed"]),
                    "total": len(exp),
                    "seconds": tim["total_duration_seconds"],
                    "tokens": tim["total_tokens"],
                }
    return out


def _doc_rows() -> dict[tuple[str, str], tuple[str, str, str]]:
    """Task rows keyed by (iteration, task); each value is the row's three cells."""
    rows: dict[tuple[str, str], tuple[str, str, str]] = {}
    iteration = ""
    for line in _doc_text().splitlines():
        if line.startswith("## Итерация 2"):
            iteration = "iteration-2"
        elif line.startswith("## Итерация 1"):
            iteration = "iteration-1"
        elif line.startswith("## ") :
            iteration = ""
        m = _ROW.match(line)
        if iteration and m and m.group("task") not in {"задача", "---"}:
            rows[(iteration, m.group("task"))] = (
                m.group("passed"), m.group("time"), m.group("tokens"),
            )
    return rows


pytestmark = pytest.mark.skipif(
    not _RAW.is_dir(),
    reason=f"{_RAW} is gitignored raw run material and is absent on this machine — "
           "the scorecard's figures cannot be verified from the repository alone",
)


@pytest.fixture(scope="module")
def rows() -> dict[tuple[str, str], tuple[str, str, str]]:
    found = _doc_rows()
    # A parser that silently matches nothing would pass every assertion below.
    assert len(found) == 6, f"expected 6 task rows across two iterations, parsed {len(found)}"
    return found


def test_every_raw_cell_appears_in_its_own_row(
    rows: dict[tuple[str, str], tuple[str, str, str]],
) -> None:
    """Each figure is checked against the row it stands in, never against the page."""
    raw = _raw_cells()
    assert raw, "no raw runs found under .benchmarks/skill-evals"

    for (iteration, task, cfg), cell in sorted(raw.items()):
        row = rows.get((iteration, task))
        assert row is not None, f"{iteration}/{task} has raw runs and no row in the scorecard"

        passed_cell, time_cell, token_cell = row
        # `with_skill` is always the right-hand side; the baseline is the left.
        side = 1 if cfg == "with_skill" else 0

        got_passed = _numbers(passed_cell)[side]
        want_passed = f"{cell['passed']}/{cell['total']}"
        assert got_passed == want_passed, (
            f"{iteration}/{task}/{cfg}: scorecard says {got_passed}, raw runs say {want_passed}"
        )

        got_time = _numbers(time_cell)[side]
        want_time = f"{cell['seconds']}s"
        assert got_time == want_time, (
            f"{iteration}/{task}/{cfg}: scorecard time {got_time}, raw runs {want_time}"
        )

        got_tokens = _numbers(token_cell)[side]
        want_tokens = str(cell["tokens"])
        assert got_tokens == want_tokens, (
            f"{iteration}/{task}/{cfg}: scorecard tokens {got_tokens}, raw runs {want_tokens}"
        )


def test_the_stated_limits_are_still_true_of_the_material() -> None:
    """The caveats are claims about the raw files, so they are checked against them."""
    doc = _doc_text()

    # n = 1 per cell, against a template that declares 3.
    counts = {
        cfg: len(list(cfg.glob("**/grading.json")))
        for it in _RAW.glob("iteration-*")
        for task in it.iterdir() if task.is_dir()
        for cfg in task.iterdir() if cfg.is_dir()
    }
    assert counts, "no configuration directories found"
    assert set(counts.values()) == {1}, (
        f"the scorecard says n = 1 per cell; found {sorted(set(counts.values()))}"
    )
    assert "runs_per_configuration" in doc

    # The executor model is the one reason no run is reproducible.
    for summary in _RAW.glob("iteration-*/benchmark.json"):
        meta = json.loads(summary.read_text()).get("metadata", {})
        assert meta.get("executor_model") == "<model-name>", (
            f"{summary} now records an executor model — the scorecard's limit 4 is stale"
        )
