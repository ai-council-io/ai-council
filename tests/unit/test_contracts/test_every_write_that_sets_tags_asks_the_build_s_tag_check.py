"""Every knowledge write that sets an entry's tags asks the build's own tag check too (ADR-230, `GraphExtension`).

The roads are exactly the defect check's: the population and its exemptions are read from that gate
(`test_every_write_that_sets_tags_asks_the_defect_check`), so a road added there is judged here without a second
list. For each, some knowledge domain function the handler calls must CALL `extension.build_tags_refusal` on its
road (`knowledge_road_calls`: a call, not a mention), and every call hands it the title and the entry before
the write, as the defect check is handed them.

What it cannot see: whether the open build's answer (refuse nothing) stays what it is, and whether a refusal stops
the write — that is `tests/integration/test_a_build_s_tag_check_refuses_a_write_on_every_road_neo4j.py`; a step
in another module than the domain function's own; a write of tags outside a knowledge write handler.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from tests.knowledge_modules import knowledge_namespace, knowledge_road_calls
from tests.knowledge_write_roads import handler_source
from tests.unit.test_contracts.test_every_write_that_sets_tags_asks_the_defect_check import EXEMPT, POPULATION

CHECK = "build_tags_refusal"
TITLE_ARGUMENTS = frozenset({"title", "stored"})
_GRAPH_SERVICE = Path(__file__).resolve().parents[3] / "services" / "graph-service" / "src" / "graph_service"


def _domain_calls(rpc: str) -> set[str]:
    """The knowledge domain functions a handler calls through a module alias (`knowledge_entries.f(...)`)."""
    family = knowledge_namespace()
    return {
        node.func.attr
        for node in ast.walk(ast.parse(handler_source(rpc)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and inspect.isfunction(fn := family.get(node.func.attr))
        and fn.__module__.startswith("graph_service.domain.knowledge")
    }


@pytest.mark.parametrize("rpc", sorted(set(POPULATION) - set(EXEMPT)))
def test_the_write_asks_the_build_s_check(rpc: str) -> None:
    called = _domain_calls(rpc)
    asking = sorted(fn for fn in called if knowledge_road_calls(fn, CHECK))
    assert asking, (
        f"{rpc} sets an entry's tags and none of the domain functions it calls ({sorted(called)}) asks {CHECK}: "
        f"a paid build's rule on tags would not hold on this road. Call graph_service.extension.{CHECK} right "
        f"beside defect_tags_refusal, with the same arguments"
    )


def _check_calls() -> list[tuple[str, int, set[str]]]:
    calls = []
    for path in sorted(_GRAPH_SERVICE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == CHECK:
                calls.append((path.name, node.lineno, {kw.arg for kw in node.keywords if kw.arg}))
    return calls


def test_the_check_is_called_on_create_update_and_merge() -> None:
    """A floor: a walk that finds no call is blind, not clean."""
    assert len(_check_calls()) >= 3, _check_calls()


def test_every_call_of_the_check_hands_it_the_title() -> None:
    blind = [f"{name}:{line}" for name, line, given in _check_calls() if not given >= TITLE_ARGUMENTS]
    assert not blind, (
        f"{CHECK} is called without {sorted(TITLE_ARGUMENTS)} at {blind}: the build would judge tags without the "
        f"title the entry will carry and the entry before the write"
    )
