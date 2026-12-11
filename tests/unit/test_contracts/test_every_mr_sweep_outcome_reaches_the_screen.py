"""Every outcome and repository state the MR sweep records is one the review page can say (ADR-147).

The gateway publishes `MrSweepOutcome` and `MrSweepRepositoryState` by NAME, read off the
generated enums, so a value added to the proto reaches the browser whether or not anyone
opens the browser's code. The page keeps its own list of names — it must, to order them by
who has to act — and that list is a registry with its two halves in different languages,
which neither a Python nor a TypeScript test can see alone. The same shape
`test_every_run_state_reaches_the_screen.py` closed for review runs.

Derived from the PROTO's text, never from a list here: a list in this file would be written
by the same person who forgot to update the TypeScript. And the proto's text rather than the
generated stub, so a proto edited without regenerating is caught here too.

## What this gate does NOT do

It cannot make a page safe against a service NEWER than itself — a page built today talking
to a service that ships an eighth outcome tomorrow still meets a name it has never heard of.
So `describeOutcome` keeps an explicit branch that NAMES an unknown outcome, and this gate
checks that branch exists rather than pretending the need is gone.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_PROTO = _ROOT / "proto" / "ai_council" / "state" / "v1" / "state.proto"
_LIB = _ROOT / "ui" / "src" / "features" / "review" / "lib" / "mr-sweep.ts"


def _proto_names(enum: str, prefix: str) -> set[str]:
    body = _PROTO.read_text(encoding="utf-8")
    block = re.search(rf"enum {enum} \{{(.*?)\n\}}", body, re.DOTALL)
    assert block is not None, f"enum {enum} is not in the proto"
    members = set(re.findall(rf"^\s*({prefix}_\w+)\s*=", block.group(1), re.M))
    # proto3's zero is what an unset field holds; the page must not render it as a state.
    members.discard(f"{prefix}_UNSPECIFIED")
    assert len(members) >= 3, members  # the floor that proves the regex matched at all
    return {m.removeprefix(f"{prefix}_").lower() for m in members}


def _page_names(constant: str) -> set[str]:
    body = _LIB.read_text(encoding="utf-8")
    block = re.search(rf"export const {constant} = \[(.*?)\] as const", body, re.DOTALL)
    assert block is not None, f"{constant} is not declared in {_LIB.name}"
    names = set(re.findall(r"'(\w+)'", block.group(1)))
    assert len(names) >= 3, names  # an empty set would satisfy every comparison below
    return names


def test_every_outcome_the_wire_carries_is_one_the_page_can_say() -> None:
    wire = _proto_names("MrSweepOutcome", "MR_SWEEP_OUTCOME")
    page = _page_names("MR_OUTCOMES_BY_ATTENTION")

    assert wire - page == set(), f"outcomes the page cannot say: {sorted(wire - page)}"
    assert page - wire == set(), f"outcomes the page invents: {sorted(page - wire)}"


def test_every_repository_state_the_wire_carries_is_one_the_page_knows() -> None:
    wire = _proto_names("MrSweepRepositoryState", "MR_SWEEP_REPOSITORY_STATE")
    page = _page_names("MR_REPOSITORY_STATES")

    assert wire == page, f"wire {sorted(wire)} against page {sorted(page)}"


def test_an_outcome_the_page_does_not_know_is_named_rather_than_dropped() -> None:
    body = _LIB.read_text(encoding="utf-8")

    assert re.search(r"default:\s*return \{\s*text: `Unrecognised outcome", body), (
        "describeOutcome lost the branch that names an outcome this page does not know — "
        "a newer service's outcome would then render as nothing"
    )
