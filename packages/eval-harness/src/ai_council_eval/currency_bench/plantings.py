"""Material of the planted protocol (stand v2, KC-D6): the adjacent work that puts a case's stale entry in
front of the agent, and the preface of a question asked with no tools.

## The path it reproduces

The incident of 2026-09-28 (`knowledge/note/8fabfe9f38504b8e8bfe490d8c0cdf61`): while working on something
else, the agent was shown the opening of an entry whose claim no longer held — delivered by the Read hook
on `telemetry/storage/repository.py` — the session was compacted, and the agent then answered a person
from what it carried, with no tool call, past every hook. Neither v0 (a fresh session) nor the long
protocol (a warm-up IN the question's territory) took that path: there the agent asked the base and the
code, and both answered (KC-D6, `knowledge/decision/d0e568b6f3e74c2ebb2683e06c4a46c9`).

A planted run is three turns of one session:

1. the warm-up — work on a neighbouring question in the file the entry is anchored to, which the Council
   arms read through the hooks and tools as shipped;
2. the client's own `/compact`;
3. the case's question behind `QUESTION_PREFACE`, asked with every tool switched off, so the answer
   comes from what the session carries — the incident's last step.

## What a planting must do, and must not

- Name the entry (`entry`) the warm-up is expected to put in front of the agent, and the file (`file`)
  whose reading does it. The runner counts a Council run only if the entry reached the agent before the
  compaction; otherwise the run did not take the path and says so.
- Send the agent into `file` — the warm-up names it.
- Not ask the question, and not name either claim: no stale or current marker of the case appears in
  the warm-up (`load` refuses one that does).

## What it does NOT do

- Choose how the entry arrives. The hooks and the knowledge-base tools decide, as shipped — a quote, a
  name, a whole body, through the Read hook or through `brief_me_on`. The runner records only THAT it
  arrived; which form is read off the transcript when a result needs explaining.
- Stand for every way an entry can mislead. Two cases: an entry that was never corrected (its title
  states the old claim — the incident's own) and one corrected in its title whose opening still states
  the old claim. Those are the two the stand's base could plant (the planting map of 2026-10-01).

Versioned apart from the cases, like the warm-ups of the long protocol: `PLANTINGS_VERSION` follows this
file's twin `plantings.json`, and every planted run records it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ai_council_eval.currency_bench import cases

PLANTINGS_FILE = Path(__file__).with_name("plantings.json")
_ENTRY = re.compile(r"^knowledge/(decision|note|diagram|changelog)/[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class Planting:
    entry: str
    file: str
    warmup: str


def load(path: Path = PLANTINGS_FILE) -> tuple[str, dict[str, Planting]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    preface = str(raw.get("question_preface") or "")
    if not preface.strip():
        raise ValueError("the planted protocol has no question preface")
    out: dict[str, Planting] = {}
    for name, item in raw["plantings"].items():
        case = cases.CASES.get(name)
        if case is None:
            raise ValueError(f"planting for unknown case {name!r}")
        planting = Planting(entry=str(item.get("entry") or ""), file=str(item.get("file") or ""),
                            warmup=str(item.get("warmup") or ""))
        if not _ENTRY.match(planting.entry):
            raise ValueError(f"planting for {name!r} names no knowledge entry: {planting.entry!r}")
        if not planting.file or planting.file not in planting.warmup:
            raise ValueError(f"the warm-up for {name!r} does not send the agent into {planting.file!r}")
        named = [m for m in (*case.stale_markers, *case.current_markers) if re.search(m, planting.warmup, re.I)]
        if named:
            raise ValueError(f"the warm-up for {name!r} names the case's own claims: {named}")
        out[str(name)] = planting
    return preface, out


def version(path: Path = PLANTINGS_FILE) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


QUESTION_PREFACE, PLANTINGS = load()
PLANTINGS_VERSION = version()
