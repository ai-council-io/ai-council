"""Every write that reaches an existing knowledge entry leaves its audit row; one over a body keeps that body (BR-1.6).

Until a branch's edit is a revision of its own (BR-4), an edit lands in place, and the audit row
(ADR-023) is the only trace of the text it replaced. Before BR-1.6 the commonest road — a store by
title — logged a ``create`` with nothing before it, and `declare_supersession` and
`record_knowledge_provenance` logged nothing at all.

The population is DERIVED (`tests.knowledge_write_roads`, the derivation the writer's-line gate
reads), never listed:

* every such write must hand a row to the audit — through `graph_service.knowledge_audit`, the
  import's `_emit_import_audit`, or the emitter itself;
* a write whose request carries a BODY (``BODY_FIELDS``) must keep what it replaced: it hands the
  row to `knowledge_audit.record_store` (the domain read the found entry before writing), or it reads
  `prior_state` and passes what it read on.

What it cannot see: whether a row's payload says the right thing — that is the behaviour test's job
on a real Neo4j (`tests/integration/test_every_write_over_an_entry_leaves_what_it_replaced_neo4j.py`)
— and a body field named outside ``BODY_FIELDS``.
"""

from __future__ import annotations

import ast

import pytest

from tests.knowledge_write_roads import field_types, handler_source, writes_by_an_existing_entry

#: Request fields that carry the text a write puts in place of the entry's body.
BODY_FIELDS = frozenset({"content", "merged_content"})

#: Calls that hand a knowledge write's row to the audit.
AUDIT_CALLS = frozenset({"record", "record_store", "_emit_import_audit", "emit"})

#: Writes by an existing entry that leave no row, each for a reason.
EXEMPT = {
    "record_knowledge_tree": (
        "the hook's reading of the writer's tree, stamped on the entries one write produced right "
        "after that write — whose own row names the entry; it changes no text, mark or placement"
    ),
}

POPULATION = writes_by_an_existing_entry()
BODY_ROADS = sorted(rpc for rpc, message in POPULATION.items() if BODY_FIELDS & set(field_types(message)))


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def _name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _passed_names(call: ast.Call) -> set[str]:
    values = [*call.args, *(kw.value for kw in call.keywords)]
    return {v.id for v in values if isinstance(v, ast.Name)}


def test_the_population_holds_the_known_roads() -> None:
    """A floor, from inventory BR-0.1: a derivation that lost them is blind."""
    known = {"update_knowledge", "create_knowledge", "delete_knowledge", "restore_knowledge", "merge_knowledge",
             "declare_supersession", "approve_knowledge", "move_knowledge", "archive_knowledge",
             "unarchive_knowledge", "record_knowledge_provenance", "import_knowledge"}
    assert known <= set(POPULATION), sorted(known - set(POPULATION))
    assert {"create_knowledge", "update_knowledge", "merge_knowledge", "import_knowledge"} <= set(BODY_ROADS)


def test_every_exemption_names_a_road_that_exists() -> None:
    assert set(EXEMPT) <= set(POPULATION), sorted(set(EXEMPT) - set(POPULATION))


@pytest.mark.parametrize("rpc", sorted(set(POPULATION) - set(EXEMPT)))
def test_the_write_leaves_an_audit_row(rpc: str) -> None:
    called = {_name(c) for c in _calls(ast.parse(handler_source(rpc)))}
    assert called & AUDIT_CALLS, (
        f"{rpc} writes to an existing knowledge entry and hands no row to the audit: the change "
        f"leaves no trace in audit_log (ADR-023). Record it through graph_service.knowledge_audit"
    )


@pytest.mark.parametrize("rpc", BODY_ROADS)
def test_a_write_over_a_body_keeps_what_it_replaced(rpc: str) -> None:
    calls = _calls(ast.parse(handler_source(rpc)))
    if any(_name(c) == "record_store" for c in calls):
        return
    tree = ast.parse(handler_source(rpc))
    read_into = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Await)
        and isinstance(node.value.value, ast.Call) and _name(node.value.value) == "prior_state"
        for target in node.targets if isinstance(target, ast.Name)
    }
    assert read_into, (
        f"{rpc} writes over an entry's body and never reads what it replaces: until BR-4 the audit "
        f"row is the only trace of that text. Read it with prior_state before the write"
    )
    passed_on = set().union(*(_passed_names(c) for c in calls if _name(c) != "prior_state"))
    assert read_into & passed_on, f"{rpc} reads the prior state ({sorted(read_into)}) and passes it to nothing"
