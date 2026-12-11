"""One predicate, two languages, and a case table neither of them writes by hand (AF-120).

`is_operator_deleted` decides whether a convention is in the recycle bin. The UI has
its own copy — `ui/src/features/conventions/lib/filter-conventions.ts::isDeleted` —
because the count and the list sit on the same screen and are computed on the client.
Each copy's comment says the other must agree, and nothing checked it. A divergence
does not crash: the chip says one number and the list shows another.

The chain that closes it:

    this test          regenerates the case table from the PYTHON predicate and
                       requires the committed fixture to match  -> Python drift fails here
    the vitest test    runs the TYPESCRIPT predicate over the same fixture
                       -> TypeScript drift fails there

So neither side is written by hand and neither is the authority over the other's
behaviour: the fixture is the shared artefact, and both sides are executed against it.

WHAT THIS DOES NOT COVER, and the exclusion is deliberate rather than an oversight.
The Python predicate accepts a SECOND shape the TypeScript one never sees: the raw
Neo4j property view, where booleans arrive as the strings `"true"` / `"false"`. On
that shape the two genuinely disagree — `_truthy("false")` is False while
JavaScript's `Boolean("false")` is true — and they are right to, because the browser
receives a pydantic-validated envelope where `enabled` is a real bool and the two
stamp fields are `str | None`. Requiring agreement there would pin the TypeScript
side to a shape it cannot be handed. The case table is therefore built over the WIRE
shape, and its completeness is asserted below so the exclusion cannot quietly widen.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

from ai_council_shared.convention_state import is_operator_deleted

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "convention_state"
    / "operator_deleted_cases.json"
)

#: The wire shape, field by field, exactly as `ConventionResponse` declares it:
#: `enabled: bool`, `retired_by: str | None`, `deleted_at: str | None`. Values are
#: what each field can actually be, not a sample of them — which is what makes the
#: product below a complete truth table rather than a selection someone chose.
WIRE_VALUES: dict[str, tuple[Any, ...]] = {
    "enabled": (True, False),
    "deleted_at": (None, "2026-01-01T00:00:00Z"),
    "retired_by": (None, "council-default@v1"),
}


def _cases() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for combo in itertools.product(*WIRE_VALUES.values()):
        entry = dict(zip(WIRE_VALUES, combo, strict=True))
        rows.append({"entry": entry, "operator_deleted": is_operator_deleted(entry)})
    return rows


def test_the_table_covers_every_wire_combination() -> None:
    """A table that shrank would still 'agree' — over whatever was left."""
    expected = 1
    for values in WIRE_VALUES.values():
        expected *= len(values)
    assert expected == 8, "the wire shape gained or lost a field; widen the table on purpose"
    assert len(_cases()) == expected


def test_the_table_discriminates() -> None:
    """Both verdicts must occur, or the vitest test agrees with any implementation."""
    verdicts = {case["operator_deleted"] for case in _cases()}
    assert verdicts == {True, False}


def test_the_committed_fixture_matches_the_python_predicate() -> None:
    """The TypeScript side reads this file; a stale one would pin it to yesterday."""
    generated = _cases()
    assert FIXTURE.exists(), (
        f"{FIXTURE} is missing — regenerate it with "
        f"`uv run python -m tests.unit.test_shared.test_operator_deleted_agrees_across_languages`"
    )
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored["cases"] == generated, (
        "the Python predicate and the committed case table disagree. Regenerate with "
        "`uv run python -m tests.unit.test_shared."
        "test_operator_deleted_agrees_across_languages` and check what changed — the "
        "TypeScript mirror is judged against this file."
    )


def _write() -> None:
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(
        json.dumps(
            {
                "note": (
                    "Generated from ai_council_shared.convention_state.is_operator_deleted "
                    "by tests/unit/test_shared/"
                    "test_operator_deleted_agrees_across_languages.py. Do not edit by hand: "
                    "a Python test regenerates and compares it, and the UI's isDeleted is "
                    "executed against it by "
                    "ui/src/features/conventions/lib/filter-conventions.cross-language.test.ts."
                ),
                "cases": _cases(),
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    _write()
    print(f"wrote {FIXTURE}")
