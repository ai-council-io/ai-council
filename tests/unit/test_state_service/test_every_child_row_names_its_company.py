"""Every row that belongs to a project or a VM is constructed with its company named.

What this does NOT check: that the company named is the RIGHT one. That is a question about
values, answered against a real database in
``tests/integration/test_a_child_row_takes_its_owners_company.py``. This gate answers the one
thing an integration test cannot: whether a writer added NEXT MONTH will think about it at all.

Measured 2026-09-21: of the 18 places that build such rows, none named a company. The rows were
written empty and stamped with the DEFAULT company at the next state-service start, so every
row of a project in another company was filed under Default Company.

The population is derived from the models, not listed: a table carrying ``company_id`` and an
owner column (``project_id`` / ``vm_id``) is a child, and ``audit_log`` is one whatever its
columns say, because its owner is resolved per row. A ``**kwargs`` does not count as naming the
company — it is exactly how the old writers stayed silent about it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import state_service
from sqlalchemy import Table
from state_service.models import Base
from state_service.repository import StateRepository

_OWNER_COLUMNS = frozenset({"project_id", "vm_id"})
# The package that was IMPORTED, not a path from this file: the writers are read from the code
# under test, so a copy put first on PYTHONPATH (a mutation run) is the code that is read.
_SOURCE_ROOT = Path(state_service.__file__).resolve().parent


def _child_classes() -> dict[str, str]:
    """Mapped class name -> table name, for every table whose rows belong to an owner."""
    children: dict[str, str] = {}
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if not isinstance(table, Table):  # every model here maps one table; a join would be news
            raise AssertionError(f"{mapper.class_.__name__} maps {table!r}, not a table")
        columns = set(table.c.keys())
        if "company_id" not in columns:
            continue
        if table.name == "audit_log" or _OWNER_COLUMNS & columns:
            children[mapper.class_.__name__] = table.name
    return children


def _constructions(names: set[str]) -> list[tuple[str, int, str, bool]]:
    """(file, line, class, names_company) for every call of a child model's constructor."""
    found: list[tuple[str, int, str, bool]] = []
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else ""
            )
            if name not in names:
                continue
            names_company = any(kw.arg == "company_id" for kw in node.keywords)
            found.append((str(path.relative_to(_SOURCE_ROOT)), node.lineno, name, names_company))
    return found


def test_the_derivation_sees_the_tables_it_exists_for() -> None:
    """Positive control: a broken derivation would find nothing and pass everything."""
    children = _child_classes()
    for known in ("AuditLog", "AnalysisJob", "Task", "ChatMessage", "Conversation",
                  "ConversationMessage", "VMAgentToken"):
        assert known in children, f"{known} fell out of the derived population"
    assert "Project" not in children, "a root was read as a child"


def test_every_child_row_is_built_with_its_company_named() -> None:
    children = _child_classes()
    calls = _constructions(set(children))
    constructed = {cls for _file, _line, cls, _named in calls}
    # Positive control for the AST walk: every child class that has a writer here is seen.
    assert {"AuditLog", "AnalysisJob", "Task", "ChatMessage", "Conversation",
            "ConversationMessage", "VMAgentToken"} <= constructed, sorted(constructed)

    silent = [f"{file}:{line} {cls}(...)" for file, line, cls, named in calls if not named]
    assert silent == [], (
        "these rows would be written without a company and later filed under the default "
        "one — name company_id explicitly (the owner's, resolved in state-service):\n  "
        + "\n  ".join(silent)
    )


def test_the_startup_backfill_stamps_no_child_table() -> None:
    """The ADR-041 phase 1.4 pass gives legacy ROOT rows the default company. A child table in its
    list would be stamped with the default company again on every start — the defect itself."""
    tables = Base.metadata.tables
    stamped = StateRepository._LEGACY_TENANT_ROOTS  # noqa: SLF001 — the list under test
    assert stamped, "the pass stamps nothing — the control would pass vacuously"
    children = [t for t in stamped if _OWNER_COLUMNS & set(tables[t].c.keys()) or t == "audit_log"]
    assert children == [], f"child tables in the default-company stamp: {children}"
