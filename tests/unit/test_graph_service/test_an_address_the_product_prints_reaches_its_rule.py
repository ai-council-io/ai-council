"""Every domain entry point accepts the fqn form the product actually prints.

No surface shows a full fqn: `_short_fqn` and `_display_fqn` strip the `<project_id>::` prefix
in the Read hook, in the MCP renderers and in the UI, because a uuid in front of every line is
noise. So the string an agent has in front of it is never the string the lookup wants, and a
road that accepts only the long form refuses the only address its own product displays.

Fixed for KNOWLEDGE on 2026-08-23, and the gate below is the one written then — it caught
`update_knowledge` failing the same way as `get_knowledge` twenty minutes later. It derived its
population from ONE module, so the class stayed open one module over: measured 2026-10-13 from a
user's report, on a synthetic project through the real servicer, with the full form as the
control —

    get     short -> Convention not found          get    full -> found
    update  short -> NOT_FOUND                     delete full -> deleted
    approve short -> Convention not found
    delete  short -> {'deleted': False}            <- the report, and no error either

The gate now reads both modules. It lives here rather than in `tests/integration/`, where it
was written: it needs no database, and the integration suite is in no release gate.

## Two halves, because neither is enough alone

The DERIVED half reads the module and finds the entry points, including ones added later — a
hand-written list is written by the person who forgot an entry. It cannot say whether the
qualification is used: a function may qualify a value and then pass the raw one.

The EXECUTING half drives the four roads a person addresses a single rule by, against a graph
holding that rule under its canonical fqn ALONE, and reads what reached the store. It covers
those four; the entity-side roads (`get_conventions_for_entity`, `path_rules_for_entity`,
`rebind_conventions_for_entities`) are held by the derived half only, because driving them
needs the whole file-scope resolver.
"""

from __future__ import annotations

import inspect
import json
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

import pytest
from graph_service.domain import conventions as conv
from graph_service.domain.knowledge import entries as knowledge_entries

from tests.knowledge_modules import knowledge_modules

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

PID = "p-1"
NAME = "A rule with a printed address"
SHORT = "convention/a-rule-with-a-printed-address"
FULL = f"{PID}::{SHORT}"
OWNER = "u-1"

#: Parameters that must NOT be qualified with THIS project's id, and why.
#:
#: Both import parameters are decisions, not oversights. `source_fqn` names a node in the
#: SOURCE project: qualifying it here would silently re-point an import at a local node sharing
#: the slug — a wrong answer where the current behaviour is a loud failure. A convention
#: bundle's `target_fqn` must arrive fully qualified because `_validate_import_target_fqn`
#: refuses anything else by design, so that a direct gRPC caller cannot create a node stored
#: under project A and named under project B.
DELIBERATELY_UNQUALIFIED = {
    ("import_knowledge", "source_fqn"),
    ("import_convention", "source_fqn"),
    ("import_convention", "target_fqn"),
}

#: A floor per module: the discovery walks the live module, so the honest failure mode is that
#: it stops finding parameters at all and passes while covering nothing.
#: The knowledge domain is a family of modules (RF-2.6): its floor counts the whole family.
_FLOORS = ((knowledge_modules(), 12), ((conv,), 9))


def _as_repo(fake: object) -> Neo4jRepository:
    """Present a fake as the repository the domain declares.

    The fake implements the only method the domain uses (`query`), so structurally it fits;
    the annotation is nominal, so pyright refuses without the cast.
    """
    return cast("Neo4jRepository", fake)


@pytest.mark.parametrize(
    ("modules", "floor"), _FLOORS, ids=lambda v: v[0].__name__ if isinstance(v, tuple) else str(v),
)
def test_every_entry_point_accepts_the_form_the_product_prints(
    modules: tuple[ModuleType, ...], floor: int,
) -> None:
    """Derived from the modules, not from a list here."""
    gaps: list[tuple[str, str]] = []
    checked = 0
    defined = [
        (name, fn) for domain in modules for name, fn in vars(domain).items()
        if getattr(fn, "__module__", "") == domain.__name__
    ]
    for name, fn in defined:
        if not (inspect.iscoroutinefunction(fn) and not name.startswith("_")):
            continue
        params = inspect.signature(fn).parameters
        if "project_id" not in params:
            continue
        # Every spelling the modules actually use — `fqn`, `target_fqn`, `fqns`,
        # `source_fqns`, `knowledge_fqn`, `convention_fqn`. The first version of this gate
        # looked for the literal name `fqn` and passed while four mutations took only the long
        # form: `merge_knowledge`, `unmerge_knowledge`, `get_knowledge_batch`,
        # `import_knowledge`.
        for p in params:
            if not (p == "fqn" or p.endswith("_fqn") or p.endswith("fqns")):
                continue
            if (name, p) in DELIBERATELY_UNQUALIFIED:
                continue
            checked += 1
            body = inspect.getsource(fn)
            if (f"qualify_fqn(project_id, {p})" not in body
                    and f"qualify_fqn(project_id, f) for f in {p}" not in body):
                gaps.append((name, p))

    assert checked >= floor, f"the discovery stopped finding parameters: {checked}"
    assert not gaps, (
        f"these accept only the long fqn, and no surface prints that form: {sorted(gaps)}"
    )


def test_the_qualifier_has_one_implementation() -> None:
    """One idea, one place.

    `qualify_fqn` lived in the knowledge domain, so the conventions domain had the choice of
    importing across domains or writing the rule again. Two spellings of one rule drift apart
    silently, which is how this class stayed open for seven weeks, so it now sits in
    `domain/fqn.py` — the module whose job is the fqn's shape — and `resolve_fqn` prefixes
    through it too.
    """
    from graph_service.domain import fqn as shape

    assert conv.qualify_fqn is shape.qualify_fqn
    assert knowledge_entries.qualify_fqn is shape.qualify_fqn
    assert "qualify_fqn(project_id, fqn)" in inspect.getsource(shape.resolve_fqn)


#: What the stored rule reads back as, on both roads that read a body.
_STORED = {
    "fqn": FULL,
    "name": NAME,
    "description": "The body before the edit.",
    "severity": "must",
    "category": "architecture",
    "scope": "project",
    "binding_conditions": "",
    "path_globs": "",
    "author_ids": json.dumps([OWNER]),
    "enabled": "true",
    "content_hash": "h0",
    "bound_count": 0,
    "bound_entities": [],
}


class _Graph:
    """A graph holding one rule, under its canonical fqn and nowhere else.

    Any other spelling answers nothing — which is what Neo4j does — so each road runs its own
    not-found path and the assertions land on the outcome rather than on whether a helper was
    called somewhere.
    """

    def __init__(self, *, is_draft: bool = False) -> None:
        self.is_draft = is_draft
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append((cypher, params))
        if params.get("fqn") != FULL:
            return []
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [{
                "is_draft": "true" if self.is_draft else None,
                "draft_owner_id": OWNER if self.is_draft else None,
            }]
        if "DETACH DELETE c" in cypher:
            return [{"deleted": 1}]
        if "SET c.enabled = 'false'" in cypher:
            return [{"deleted": 1, "was_enabled": "true", "deleted_at": "2026-10-13"}]
        if "REMOVE c.is_draft" in cypher:
            return [{"fqn": FULL, "name": NAME}]
        if " SET " in cypher:
            return [{"fqn": FULL}]
        return [dict(_STORED)]

    def spellings(self) -> set[str]:
        """Every value that travelled as ``$fqn``."""
        return {str(p["fqn"]) for _, p in self.asked if "fqn" in p}


@pytest.mark.asyncio
async def test_reading_a_rule_by_its_printed_address_finds_it() -> None:
    graph = _Graph()
    entry = await conv.get_convention(_as_repo(graph), PID, SHORT, caller_user_id=OWNER)

    assert entry.get("error") is None, "the address the product prints read as a missing rule"
    assert entry["name"] == NAME
    assert graph.spellings() == {FULL}, "the caller's spelling reached the store"


@pytest.mark.asyncio
async def test_editing_a_rule_by_its_printed_address_reaches_it() -> None:
    graph = _Graph()
    result = await conv.update_convention(
        _as_repo(graph), PID, SHORT, description="The body after the edit.",
    )

    assert not result.get("not_found"), "the edit was answered NOT_FOUND for a rule that is there"
    assert graph.spellings() == {FULL}
    assert any(" SET " in cypher for cypher, _ in graph.asked), "nothing was written"


@pytest.mark.asyncio
async def test_deleting_a_rule_by_its_printed_address_switches_it_off() -> None:
    """The user's case: the hook prints `(convention/<slug>)` and delete refused that line."""
    graph = _Graph()
    result = await conv.delete_convention(_as_repo(graph), PID, SHORT, caller_user_id=OWNER)

    assert result.get("deleted") is True
    # The receipt carries the resolved spelling, because the servicer audits what it returns.
    assert result.get("fqn") == FULL
    assert graph.spellings() == {FULL}


@pytest.mark.asyncio
async def test_approving_a_draft_by_its_printed_address_reaches_it() -> None:
    graph = _Graph(is_draft=True)
    result = await conv.approve_convention(_as_repo(graph), PID, SHORT, caller_user_id=OWNER)

    assert result.get("approved") is True
    assert graph.spellings() == {FULL}


@pytest.mark.asyncio
async def test_a_rule_that_is_not_there_is_still_answered_not_found() -> None:
    """The control: widening what resolves must not make everything resolve.

    Without this, an implementation that answered "deleted" for any input would pass every
    assertion above.
    """
    graph = _Graph()
    result = await conv.delete_convention(
        _as_repo(graph), PID, "convention/no-such-rule", caller_user_id=OWNER,
    )

    # Refused, not receipted (the second defect of the same report, fixed the same day).
    assert result.get("not_found") is True
    entry = await conv.get_convention(_as_repo(graph), PID, "convention/no-such-rule")
    assert entry.get("error")


@pytest.mark.asyncio
async def test_a_foreign_project_s_address_is_not_rewritten_to_this_one() -> None:
    """A qualified fqn passes through untouched, so a rule of another project stays unreachable."""
    graph = _Graph()
    foreign = "99999999-9999-9999-9999-999999999999::convention/theirs"
    result = await conv.delete_convention(_as_repo(graph), PID, foreign, caller_user_id=OWNER)

    assert result.get("not_found") is True
    assert graph.spellings() == {foreign}
