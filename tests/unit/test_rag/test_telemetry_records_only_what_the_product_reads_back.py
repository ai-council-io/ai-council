"""Telemetry records an address only of a kind the product can read back (KR-53, decided 2).

`safe_identifier` keeps an address only when the address grammar names its kind knowledge or a
convention (`RECORDABLE_KINDS`). That list is not a registry somebody remembers to keep: it is held
here against the reader. The product reads stored addresses back in one place that resolves every
kind it can — the MCP Live feed's candidates (`rag_service.knowledge_access._pull_candidates`: the
project's entries through the narrow read, its rules through `GetConventions`); the Most-read panel
resolves a subset of that (knowledge only, `_RESOLVABLE_KIND`).

So the set of kinds is DERIVED from the reader: the feed is run against a graph whose answers carry
addresses minted by graph-service's own writers (`knowledge._knowledge_fqn`, `conventions._convention_fqn`)
and built into the narrow read's payload by graph-service's own `list_knowledge_titles`. Every kind the
reader resolves must survive `safe_identifier`, and every kind `safe_identifier` keeps must be one the
reader resolves — an address nobody can read back is a hash kept for nobody, and for a code entity it is
a path recoverable by hashing candidate paths (defect `knowledge/note/dbc057a0abc14e76b60f49450b9d98a5`).

WHAT TURNS THIS RED: `RECORDABLE_KINDS` without `convention` (the feed reads rules back and telemetry
would drop them); `RECORDABLE_KINDS` with a kind the feed has no candidates for; the feed starting to
resolve a third kind (a new candidate list) without the identifier rule recording it; a writer in
graph-service minting addresses the grammar does not call knowledge or a rule.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from ai_council_shared.telemetry.identifiers import RECORDABLE_KINDS, identifier_kind, safe_identifier
from graph_service.domain.conventions import _convention_fqn
from graph_service.domain.knowledge.rows import _knowledge_fqn
from rag_service import knowledge_access

from tests.unit.test_rag.test_the_panel_and_the_feed_read_titles_not_the_listing import PROJECT, _produced, _stubs

#: Entry types the narrow read lists, and rule names the seed writes: Latin, Cyrillic (which slugs to a
#: hash) and one with digits — the shapes `_convention_fqn` mints differently.
ENTRY_TYPES = ("note", "decision", "changelog", "diagram")
RULE_NAMES = ("Knowledge base first", "Правило без латиницы", "ADR-018 binding 2")


class _MintedGraph:
    """graph-service as the feed meets it, every address minted by graph-service's own writers."""

    def __init__(self, titles_payload: str, rules: list[tuple[str, str]]) -> None:
        self._titles_payload = titles_payload
        self._rules = rules

    async def list_knowledge_titles(self, _request: object) -> object:
        return SimpleNamespace(json_payload=self._titles_payload)

    async def get_conventions(self, _request: object) -> object:
        return SimpleNamespace(
            json_payload=json.dumps({"conventions": [{"fqn": fqn, "name": name} for fqn, name in self._rules]}),
        )


async def _what_the_feed_reads_back() -> list[knowledge_access.AddressSubject]:
    entries = [(_knowledge_fqn(PROJECT, kind), f"An entry of type {kind}", kind) for kind in ENTRY_TYPES]
    rules = [(_convention_fqn(PROJECT, name), name) for name in RULE_NAMES]
    graph = _MintedGraph(await _produced(entries), rules)
    with _stubs(graph):  # type: ignore[arg-type]
        return await knowledge_access._pull_candidates("g:1", PROJECT)  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_kinds_telemetry_records_are_the_kinds_the_feed_reads_back() -> None:
    subjects = await _what_the_feed_reads_back()
    assert len(subjects) == len(ENTRY_TYPES) + len(RULE_NAMES), "the double did not reach the reader"

    read_back = {identifier_kind(subject.fqn) for subject in subjects}
    assert "" not in read_back, (
        f"graph-service minted an address the grammar names no kind for: "
        f"{[s.fqn for s in subjects if not identifier_kind(s.fqn)]}"
    )
    assert read_back == set(RECORDABLE_KINDS), (
        f"the feed reads back {sorted(read_back)}, telemetry records {sorted(RECORDABLE_KINDS)}: "
        f"read back and refused — {sorted(read_back - set(RECORDABLE_KINDS))}; "
        f"recorded and never read back — {sorted(set(RECORDABLE_KINDS) - read_back)}"
    )


@pytest.mark.asyncio
async def test_every_address_the_feed_reads_back_survives_the_identifier_rule_with_its_kind() -> None:
    for subject in await _what_the_feed_reads_back():
        recorded = safe_identifier(subject.fqn)
        assert recorded, f"telemetry drops {subject.fqn!r}, which the feed reads back as {subject.title!r}"
        assert identifier_kind(recorded) == identifier_kind(subject.fqn)
