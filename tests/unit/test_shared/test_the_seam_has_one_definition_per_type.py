"""No dataclass is defined on BOTH halves of the orchestrator↔agent-job-worker seam (AF-253).

## What was measured

`IngestFileResult` and `TicketDistillResult` each existed **twice** — once in the orchestrator's
activity module, once in the host worker. The copies were matched structurally by Temporal's data
converter, and both docstrings recorded that as a decision:

    "the orchestrator defines its OWN dataclass with matching field names … so there is no
     cross-package import"

The decision was made before the INPUTS moved into `agent_job_contract`. Once `TicketDistillInput`
crossed the package boundary, the reason a result could not was gone — and what remained was two
definitions obliged to agree with nothing connecting them.

The failure is silent by construction: a field added on one side arrives at the converter as a
name the other side does not declare, and is dropped. No error, no warning — which is exactly the
condition `contract_version` and `WORKER_UPDATE_HINT` exist to make loud, and they cannot fire for
a field the receiving dataclass simply lacks.

## Why the population is discovered

A list of "types that must live in the contract" would be written by whoever forgot one. Instead
both halves are walked and INTERSECTED: any name defined on both sides is, by definition, a type
the seam carries in two places.

Two exemptions, and both are decisions rather than oversights — see `_ALLOWED_ON_BOTH`.
"""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
ORCHESTRATOR = ROOT / "services" / "orchestrator" / "src"
WORKER = ROOT / "services" / "agent-job-worker" / "src"

#: Names a duplicate of which is NOT a seam defect. Empty today, and that is the point: every
#: entry added here must say why the two definitions are allowed to disagree, because a name in
#: this set is a name the converter will silently truncate if they ever do.
_ALLOWED_ON_BOTH: frozenset[str] = frozenset()


def _dataclasses_under(root: pathlib.Path) -> tuple[dict[str, str], int]:
    """`({class name: relative path}, files parsed)` for every `@dataclass` under *root*.

    The file count is returned because it, not the class count, is what proves the walk ran:
    a half of the seam is allowed to hold no dataclasses at all (that is what moving them into
    the contract DOES), but a half that parsed no files means the path is wrong.
    """
    found: dict[str, str] = {}
    parsed = 0
    for path in root.rglob("*.py"):
        if any(p in path.parts for p in (".venv", "__pycache__", "dist")):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        parsed += 1
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            decorators = {
                d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                for d in node.decorator_list
            }
            if "dataclass" in decorators:
                found.setdefault(node.name, str(path.relative_to(ROOT)))
    return found, parsed


ORCH_TYPES, ORCH_FILES = _dataclasses_under(ORCHESTRATOR)
WORKER_TYPES, WORKER_FILES = _dataclasses_under(WORKER)


def test_both_halves_were_actually_walked() -> None:
    """Without this, a walk that matched nothing would make the check below vacuous.

    The floors are on FILES PARSED, not on classes found. A class floor would have been a floor
    on the size of the code, and this very fix drove the worker's dataclass count from three to
    one by moving the duplicates into the contract — the correct outcome, which a class floor
    reported as a broken instrument. What must never be zero is the number of files the walk
    actually read on each half: that is the only way `rglob` over a wrong path can hide.
    """
    assert ORCH_FILES >= 20, f"orchestrator walk parsed {ORCH_FILES} files"
    assert WORKER_FILES >= 3, f"worker walk parsed {WORKER_FILES} files"
    assert len(ORCH_TYPES) >= 10, f"orchestrator walk found {len(ORCH_TYPES)} dataclasses"


def test_no_type_is_defined_on_both_sides_of_the_seam() -> None:
    shared = (set(ORCH_TYPES) & set(WORKER_TYPES)) - _ALLOWED_ON_BOTH
    offenders = sorted(f"{n} ({ORCH_TYPES[n]} + {WORKER_TYPES[n]})" for n in shared)

    assert not offenders, (
        "these types are defined on both halves of the orchestrator↔agent-job-worker seam and "
        "are matched structurally by Temporal's data converter, so a field added on one side is "
        "dropped on the other in silence:\n  " + "\n  ".join(offenders) + "\n"
        "Move the definition to `ai_council_shared.agent_job_contract`, where the INPUTS of the "
        "same activities already live."
    )
