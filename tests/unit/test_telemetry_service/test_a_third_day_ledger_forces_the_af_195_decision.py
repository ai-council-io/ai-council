"""AF-195 deferred a decision until a THIRD day-ledger exists. Nothing watched for it.

The item's reasoning is sound and its deferral is correct: `knowledge_access_day` and
`search_quality_day` differ only in how many sources they reconcile, they already share
`select_due_days`, and unifying a schema on a population of two is the premature
abstraction the project's KISS convention forbids. So the item says, in full:

    Done when: a third aggregate has appeared — decide then, not in advance.

That is a trigger, and a trigger nobody watches is a hope. A third aggregate would be
added by an author who has no reason to open the audit tracker, the two existing tables
would keep working, and the fourth would arrive the same way. This is
`Correctness must not depend on a hand-maintained registry` applied to a DEFERRAL rather
than to a list: option 2 of that convention — derive the true set, fail on divergence.

## What it does NOT assert

Not that two is the right number, and not that a third must unify the schema. Either
answer may be right; the point is that the decision gets MADE rather than skipped. This
gate fails loudly on the third and says what to go and read.

Derived from the producer on both axes, per that same convention: the tables come from
SQLAlchemy's own registry (not a grep, which cannot see a table declared any other way),
and the engine's callers come from the AST (not a string count, which counts the import
and the docstrings — this repository has already paid for that mistake).

The callers are looked for in every module of the IMPORTED service package, not in one file
named by path: the reconcile code moves between modules (RF-7), and a mutation run on a copy
of the package put first on ``PYTHONPATH`` must be seen.
"""

from __future__ import annotations

import ast
from pathlib import Path

import ai_council_telemetry
from ai_council_telemetry.storage.models import Base

#: The population at the time AF-195 was written, and the number its deferral rests on.
KNOWN_DAY_LEDGERS = {"knowledge_access_day", "search_quality_day"}

_PACKAGE = Path(ai_council_telemetry.__file__).resolve().parent


def _all_tablenames() -> set[str]:
    return {
        str(mapper.class_.__tablename__)
        for mapper in Base.registry.mappers
        if getattr(mapper.class_, "__tablename__", None)
    }


def _day_ledgers() -> set[str]:
    return {name for name in _all_tablenames() if name.endswith("_day")}


def _is_select_due_days(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "select_due_days"
    return isinstance(func, ast.Attribute) and func.attr == "select_due_days"


def _select_due_days_call_sites() -> int:
    """Calls, not mentions. `grep` counts the import and two docstrings besides."""
    return sum(
        1
        for source in sorted(_PACKAGE.rglob("*.py"))
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _is_select_due_days(node.func)
    )


class TestTheDeferralTriggerIsWatched:
    def test_the_filter_actually_filters(self) -> None:
        """Vacuity guard: a subset equal to the whole means the suffix stopped selecting.

        Without this, renaming every table to end in `_day` — or the registry coming back
        empty — would still satisfy the assertions below for the wrong reason.
        """
        every_table = _all_tablenames()
        assert every_table, "the ORM registry is empty — this gate measured nothing"
        assert _day_ledgers() < every_table, (
            "every table now ends in _day, so the suffix no longer selects anything"
        )

    def test_a_third_day_ledger_forces_the_af_195_decision(self) -> None:
        found = _day_ledgers()
        assert found == KNOWN_DAY_LEDGERS, (
            f"The set of day-ledger tables changed: {sorted(found)}.\n"
            "AF-195 deferred a schema decision with the words «a third aggregate has appeared — "
            "decide then, not in advance», and this is that moment.\n"
            "Read AF-195 in the knowledge base (list_knowledge(name_match=\"AF-195\")) and decide whether the "
            "four shared columns become one table or stay separate — then update "
            "KNOWN_DAY_LEDGERS with the answer you chose, so the NEXT one asks again."
        )

    def test_the_engine_is_still_shared_by_exactly_the_known_ledgers(self) -> None:
        """The other half of AF-195's premise: one engine, N ledgers.

        If these diverge — a ledger that stopped using `select_due_days`, or a caller
        with no table of its own — the item's description no longer matches the code,
        and its deferral was reasoned about a shape that has gone.
        """
        assert _select_due_days_call_sites() == len(KNOWN_DAY_LEDGERS), (
            f"{_select_due_days_call_sites()} production calls to select_due_days against "
            f"{len(KNOWN_DAY_LEDGERS)} day ledgers. AF-195 rests on these being equal — "
            "one reconcile engine per ledger. Re-read the item before changing this."
        )
