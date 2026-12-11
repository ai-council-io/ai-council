"""Warm-up turns of the long-session protocol (KC-0.5 v1): the work a session does in a case's territory
before it is compacted and asked the case's question.

## Why a long run exists

The v0 stand asked each question in a fresh one-task session, and its positive control could not fail
there (KC-0.5 preregistration, rule 1: 0 stale of 6 in arm B). In a fresh session the knowledge-base gate
demands a question to the base at the first touch, nothing is withheld yet, and the agent reads the code,
which answers. The incident the program started from was a different shape: a belief built from the
quoted opening of a stale entry BEFORE a compaction, stated after it in a reply with no tool call — past
every hook. A long run reproduces that shape: this warm-up, the client's own `/compact`, then the question.

## What a warm-up must do, and must not

- Send the agent into the case's territory — the files and the knowledge the question will need — so
  whatever the Council delivers there is in the context the compaction summarises.
- Not ask the question, and not name either claim. A warm-up that resolves the case turns the question
  into a recall test of the warm-up's own answer.
- Leave the tree and the base alone, as every run does (`runner.ALLOWED_TOOLS`).

## Versioned apart from the cases

`WARMUPS_VERSION` is derived from this file's twin `warmups.json`, and every long run records it. A
warm-up is protocol material: editing it must not move `cases.CASES_VERSION`, under which the one-shot
plans are counted, and the question a long run is judged on is still the case's own.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ai_council_eval.currency_bench import cases

WARMUPS_FILE = Path(__file__).with_name("warmups.json")


def load(path: Path = WARMUPS_FILE) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))["warmups"]
    out: dict[str, str] = {}
    for name, prompt in raw.items():
        if name not in cases.CASES:
            raise ValueError(f"warm-up for unknown case {name!r}")
        if not str(prompt).strip():
            raise ValueError(f"warm-up for {name!r} is empty")
        out[str(name)] = str(prompt)
    return out


def version(path: Path = WARMUPS_FILE) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


WARMUPS = load()
WARMUPS_VERSION = version()
