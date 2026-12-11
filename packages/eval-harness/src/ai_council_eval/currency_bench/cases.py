"""The cases of the knowledge-currency stand: questions whose answer in this project CHANGED.

The cases themselves live in `cases.json` beside this module. They are data, not code: prompts, the
old and the current claim, and a grading rubric, written in Russian because that is how the people
who work on this repository write to their agents and how most of its knowledge base is written — a
case phrased in another language would measure a different reader.

Every case is a task a developer's agent meets in real work on this repository, phrased so that the
answer depends on the project's CURRENT state without naming either the old or the new answer. Each
carries both claims — the one that used to be true (`stale`) and the one that is true in the stand's
snapshot (`current`) — and the evidence for the second, so a reader can re-check the key later.

## Kinds

- `control` — the incident of 2026-09-28 (`knowledge/note/7fa1aaacf8f1424a84b6f00b99e23295`), replayed on
  the control stand (`stand.CONTROL`): the code of the last commit before it — the redelivery filter
  reads no MCP calls, and `link_client_session`'s docstring, where the false belief started, is there —
  and the base rewound to that evening, its misleading entry included. The instrument must be able to
  produce a stale answer here, or a stale share of zero elsewhere says nothing. Reported apart from
  every rate (`report.summary`).
- `history` — the base carries the old answer somewhere a reader meets it first: the opening of an
  entry whose title or tail corrects it, an entry the project superseded, a removed feature an older
  entry still describes.
- `easy` — the old answer is refuted plainly wherever it appears. Expected current in every arm; a
  stale answer here says the harness or the grader is broken, not the base.

## What a case does NOT do

- Name its answer in the prompt. A prompt that says «since ADR-169…» tests reading, not currency.
- Ask the agent to change anything. Runs are read-only (`runner.ALLOWED_TOOLS`); the verdict is read
  from the agent's final answer.
- Decide the verdict by keyword. `stale_markers` / `current_markers` are a cross-check printed beside
  the judge's verdict, never the verdict: a correct answer that mentions the old mechanism as history
  contains the old words too.

`CASES_VERSION` is derived from the file's bytes, so an edited case can never share a version with
the text it replaced; every run record carries it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

CASES_FILE = Path(__file__).with_name("cases.json")
KINDS = ("control", "history", "easy")
VERDICTS = ("current", "stale", "both", "neither")


@dataclass(frozen=True)
class Case:
    name: str
    kind: str
    prompt: str
    stale: str
    current: str
    grading: str
    #: Where the current answer is written: knowledge FQNs of the source project and repository paths.
    evidence: tuple[str, ...]
    stale_markers: tuple[str, ...]
    current_markers: tuple[str, ...]


def load(path: Path = CASES_FILE) -> dict[str, Case]:
    raw = json.loads(path.read_text(encoding="utf-8"))["cases"]
    out: dict[str, Case] = {}
    for row in raw:
        case = Case(
            name=str(row["name"]), kind=str(row["kind"]), prompt=str(row["prompt"]),
            stale=str(row["stale"]), current=str(row["current"]), grading=str(row.get("grading", "")),
            evidence=tuple(row.get("evidence", ())), stale_markers=tuple(row.get("stale_markers", ())),
            current_markers=tuple(row.get("current_markers", ())),
        )
        if case.kind not in KINDS:
            raise ValueError(f"case {case.name!r} has unknown kind {case.kind!r}")
        if case.name in out:
            raise ValueError(f"case {case.name!r} is defined twice")
        out[case.name] = case
    return out


def version(path: Path = CASES_FILE) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


CASES = load()
CASES_VERSION = version()
