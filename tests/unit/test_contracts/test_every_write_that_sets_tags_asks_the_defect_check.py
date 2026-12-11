"""Every knowledge write that sets an entry's tags asks the one defect check before it writes (ADR-234, decision 8).

The population is DERIVED, never listed: every handler of a knowledge write module of
`GraphServiceImpl` (`tests.knowledge_write_roads.handlers`, the derivation the writer's-line and
audit gates read) whose request carries a tag field (``TAG_FIELDS``). For each, some domain function
the handler calls must CALL `defect_tags.defect_tags_refusal` on its road (`knowledge_road_calls`: a
call, not a mention).

Every call of the check in graph-service also hands it the title the entry will carry and the entry before the
write (``title=``, ``stored=``, ADR-234 decision 4): a call without them passes every title unread.

What it cannot see: whether the check is asked with the tags and title the entry will carry AFTER the write —
that is the behaviour test's job on a real Neo4j
(`tests/integration/test_a_defect_entry_is_written_whole_or_refused_neo4j.py`); a step in another
module than the domain function's own (the road does not follow it); a tag field named outside
``TAG_FIELDS``; a write of tags that does not go through a knowledge write handler.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from tests.knowledge_modules import knowledge_namespace, knowledge_road_calls
from tests.knowledge_write_roads import field_types, handler_source, handlers, request_type

#: Request fields that carry the tags a write leaves on the entry.
TAG_FIELDS = frozenset({"tags", "merged_tags"})
CHECK = "defect_tags_refusal"

#: Writes of tags that do not ask the check, each for a reason.
EXEMPT = {
    "import_knowledge": (
        "replays an entry as it stood in the source project; a refusal stops the whole import run "
        "(rag_service.import_project_knowledge._import_one), so one old defect in a backup would "
        "block the restore of everything after it. The entry is checked at its first write here"
    ),
}


def _tag_roads() -> list[str]:
    roads = []
    for rpc, handler in handlers().items():
        message = request_type(handler)
        if message is not None and TAG_FIELDS & set(field_types(message)):
            roads.append(rpc)
    return sorted(roads)


POPULATION = _tag_roads()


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


def test_the_population_holds_the_known_roads() -> None:
    """A floor: the four roads that set tags today. A derivation that lost them is blind."""
    assert {"create_knowledge", "update_knowledge", "merge_knowledge", "import_knowledge"} <= set(POPULATION), (
        POPULATION
    )


def test_every_exemption_names_a_road_that_exists() -> None:
    assert set(EXEMPT) <= set(POPULATION), sorted(set(EXEMPT) - set(POPULATION))


@pytest.mark.parametrize("rpc", sorted(set(POPULATION) - set(EXEMPT)))
def test_the_write_asks_the_defect_check(rpc: str) -> None:
    called = _domain_calls(rpc)
    asking = sorted(fn for fn in called if knowledge_road_calls(fn, CHECK))
    assert asking, (
        f"{rpc} sets an entry's tags and none of the domain functions it calls ({sorted(called)}) asks "
        f"{CHECK}: a defect could be written without its status, severity or component tag (ADR-234). "
        f"Call graph_service.domain.knowledge.defect_tags.{CHECK} with the tags the entry will carry, "
        f"before anything is written — or exempt the road here with the reason"
    )


#: Arguments without which the check passes a defect's title unread.
TITLE_ARGUMENTS = frozenset({"title", "stored"})
_GRAPH_SERVICE = Path(__file__).resolve().parents[3] / "services" / "graph-service" / "src" / "graph_service"


def _check_calls() -> list[tuple[str, int, set[str]]]:
    calls = []
    for path in sorted(_GRAPH_SERVICE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == CHECK:
                calls.append((path.name, node.lineno, {kw.arg for kw in node.keywords if kw.arg}))
    return calls


def test_the_check_is_called_somewhere() -> None:
    """A floor: create, update and merge. A walk that finds no call is blind, not clean."""
    assert len(_check_calls()) >= 3, _check_calls()


def test_every_call_of_the_check_hands_it_the_title() -> None:
    blind = [f"{name}:{line}" for name, line, given in _check_calls() if not given >= TITLE_ARGUMENTS]
    assert not blind, (
        f"{CHECK} is called without {sorted(TITLE_ARGUMENTS)} at {blind}: the title of the defect that write "
        f"leaves is never read, so a status in it passes (ADR-234, decision 4). Pass the title the entry will "
        f"carry and the entry before the write (None for a new one)"
    )
