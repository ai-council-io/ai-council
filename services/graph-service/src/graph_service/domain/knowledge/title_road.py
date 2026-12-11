"""Where a store by title searches, and the version its caller read (HK-7.31).

What it does NOT do, first: it does not write over the entry it finds. `entries._write_over_found`
does that, and it judges the found entry against the expectation this search comes back with — this
module only says where to look and what the caller had seen.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from ai_council_shared.knowledge_source_key import source_key

from graph_service.domain import visibility
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.rows import (
    TitleAsk,
    TitleRoad,
    _find_entry_by_title_type,
    _TitleLookup,
)
from graph_service.domain.knowledge.write_scope import SeenFrom

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class TitledAsk(Protocol):
    """What a title search reads off the entry a caller asked to write.

    Read-only on purpose: the ask is a frozen dataclass, and a writable attribute in a protocol is
    not satisfied by one.
    """

    @property
    def title(self) -> str: ...

    @property
    def entry_type(self) -> str: ...

    @property
    def tags(self) -> list[str] | None: ...

    @property
    def work_ref(self) -> str: ...

    @property
    def is_draft(self) -> bool: ...

    @property
    def layer(self) -> EntryLayer: ...

    @property
    def writer_uid(self) -> str: ...


async def found_by_title(
    repo: Neo4jRepository, project_id: str, ask: TitledAsk, search: bool | SeenFrom | TitleRoad,
) -> _TitleLookup:
    """The same-titled entry an upsert writes over — searched where the writer's line sees, when it says (BR-1.3).

    A ``TitleRoad`` says where the search spans and what version its caller read; the entry found comes
    back carrying that expectation (HK-7.31).
    """
    if isinstance(search, TitleRoad):
        road, term = search, search.search
    else:
        road, term = TitleRoad(), search
    if not term or ask.is_draft or ask.layer.outside_trusted:
        return _TitleLookup()
    scope = (
        await visibility.writer_scope(repo, project_id=project_id, line=term.line)
        if isinstance(term, SeenFrom) else None
    )
    key = TitleAsk(ask.title, ask.entry_type, ask.writer_uid, source_key(ask.tags or [], ask.work_ref))
    found = await _find_entry_by_title_type(repo, project_id, key, scope)
    found = replace(found, writer=term.line) if isinstance(term, SeenFrom) else found
    return replace(found, expected=road.expected) if found.fqn else found
