"""Every write by an existing entry hands the domain the writer's line, to record the edit there (ADR-233; BR-4.3).

An edit of an entry is a revision of the line it is made from (BR-D3, BR-D4): the domain needs that line to know
whether the head takes the edit or the writer's line gets a revision. The population is the one every write-road
gate reads — ``tests.knowledge_write_roads``, derived from the servicer. A handler passes the line through one of
:data:`CARRIERS`; a road that does not yet is named in :data:`AWAITS` with the sub-item that converts it, and that
table only shrinks.

A road that names the text it writes on by the address its write answered with is declared in
:data:`BY_THE_ANSWERED_ADDRESS` instead, and its statements must reach a revision. A road whose line IS what it
writes — the move, whose target is measured from the writer's tree (ADR-116) — is declared in
:data:`BY_ITS_MEASURED_TARGET`, and the statement that takes the entry off its old lines must carry the revisions
it kept there. A road whose lines are the ones a bundle names — the import — is declared in
:data:`BY_THE_BUNDLE_S_LINES`, and the domain function it names must write through the one revision writer.

What it cannot see: whether the domain RECORDS the edit on that line — that is held on a real Neo4j and git
(``tests/integration/test_an_edit_is_recorded_on_the_writer_s_line_neo4j.py``); a carrier called and its result
dropped.
"""

from __future__ import annotations

import inspect

import pytest

from tests.knowledge_write_roads import handler_source, writes_by_an_existing_entry

#: The ways a handler hands the domain the writer's line for its edit: by address (``revision_line``) and by
#: title (``title_search``, whose ``SeenFrom`` carries the line the entry was found from).
CARRIERS = ("revision_line(", "title_search(")

AWAITS: dict[str, str] = {}

#: Roads whose lines are the ones the bundle names: an import writes the revisions it carried on their own branches
#: (BR-4.3d-2), so it carries no writer's line. Each names the servicer helper the handler calls and the domain function
#: that helper calls to write them, which must go through the one revision writer.
BY_THE_BUNDLE_S_LINES: dict[str, tuple[str, str]] = {
    "import_knowledge": ("_after_import", "replay_imported_revisions"),
}

#: Roads whose writer's line is the target they write: the move puts the entry on the lines measured from the
#: writer's tree (ADR-116), so it carries no line beside them. Each names the statement that takes the entry off its
#: old lines, which must carry the revisions the head kept there (BR-D4).
BY_ITS_MEASURED_TARGET: dict[str, str] = {
    "move_knowledge": "DETACH_ANCHORS",
}

#: Roads that name the TEXT they write on, not the line: the address the write they follow answered with — an entry, or
#: the revision an edit from another line wrote (``<entry>@<n>``) — so the domain needs no line to find it. Each is
#: held by the statements it runs reaching a revision (:func:`test_a_road_by_the_answered_address_reaches_a_revision`).
BY_THE_ANSWERED_ADDRESS: dict[str, tuple[str, ...]] = {
    # The writer's hook reports the tree of the write it follows, naming what that write answered (BR-4.3b-2).
    "record_knowledge_tree": ("ENTRY_FILES_CYPHER", "WRITE_CYPHER"),
    # The writer's hook cites the files of the write it follows, naming what that write answered; a citation belongs
    # to the text it cites, and its TOUCHED links are the entry's union, marked by text (BR-4.3c-2b-3).
    "record_knowledge_provenance": ("READ_PROVENANCE_FILES_CYPHER", "SET_PROVENANCE_CYPHER"),
}


def test_the_population_is_found() -> None:
    """A walk that finds nothing certifies everything: the two roads this gate was written for must be in it."""
    roads = writes_by_an_existing_entry()
    assert {"update_knowledge", "create_knowledge"} <= set(roads), sorted(roads)


@pytest.mark.parametrize("rpc", sorted(writes_by_an_existing_entry()))
def test_a_write_by_an_existing_entry_hands_the_domain_its_line(rpc: str) -> None:
    carries = any(carrier in handler_source(rpc) for carrier in CARRIERS)
    if rpc in BY_THE_ANSWERED_ADDRESS or rpc in BY_ITS_MEASURED_TARGET or rpc in BY_THE_BUNDLE_S_LINES:
        assert not carries, f"{rpc} carries the writer's line too: one of the two is not needed"
        return
    if rpc in AWAITS:
        assert not carries, f"{rpc} carries the writer's line now: take it off AWAITS ({AWAITS[rpc]})"
        return
    assert carries, (
        f"{rpc} writes over an existing entry without handing the domain the writer's line: the edit cannot be "
        "recorded on that line (ADR-233 BR-D3). Pass writer=revision_line(req), or name it in AWAITS with its item."
    )


def test_the_waiting_table_names_only_roads_that_exist() -> None:
    stale = sorted(
        (set(AWAITS) | set(BY_THE_ANSWERED_ADDRESS) | set(BY_ITS_MEASURED_TARGET) | set(BY_THE_BUNDLE_S_LINES))
        - set(writes_by_an_existing_entry()),
    )
    assert not stale, f"{stale} are no write by an existing entry any more: take them off the table"


@pytest.mark.parametrize(("rpc", "statement"), [(r, s) for r, names in BY_THE_ANSWERED_ADDRESS.items() for s in names])
def test_a_road_by_the_answered_address_reaches_a_revision(rpc: str, statement: str) -> None:
    """A road that takes the text by its address must find a revision by it: a statement reading entries alone
    answers "not found" for every revision, and its reading goes nowhere."""
    from graph_service.domain import uncommitted  # noqa: PLC0415 — the domains of the roads in the table
    from graph_service.domain.knowledge import provenance_links  # noqa: PLC0415

    text = next(getattr(m, statement) for m in (uncommitted, provenance_links) if hasattr(m, statement))
    assert "KnowledgeRevision" in text, f"{rpc}: {statement} looks the address up among entries only"


@pytest.mark.parametrize(("rpc", "statement"), sorted(BY_ITS_MEASURED_TARGET.items()))
def test_a_road_by_its_measured_target_takes_the_revisions_with_the_entry(rpc: str, statement: str) -> None:
    """A move that takes the head off a line and leaves its revisions there leaves that line reading the text the head
    had there before."""
    from graph_service.domain import anchors  # noqa: PLC0415 — the domain of the one road in the table

    text = getattr(anchors, statement)
    assert "KnowledgeRevision" in text and "REVISION_OF" in text, f"{rpc}: {statement} moves the entry alone"


@pytest.mark.parametrize(("rpc", "hops"), sorted(BY_THE_BUNDLE_S_LINES.items()))
def test_a_road_by_the_bundle_s_lines_writes_through_the_revision_writer(rpc: str, hops: tuple[str, str]) -> None:
    """An import that wrote the bundle's revisions its own way would number and anchor them unlike every other
    revision; one that never reaches the function writes none — the handler must call the helper, the helper the
    function, and the function's module must reach ``write_revision``."""
    from graph_service import knowledge_write_rpcs  # noqa: PLC0415 — the servicer and domain of the one road
    from graph_service.domain.knowledge import imports  # noqa: PLC0415

    helper, function = hops
    assert f"{helper}(" in handler_source(rpc), f"{rpc} does not call {helper}: the bundle's revisions are dropped"
    assert f"{function}(" in inspect.getsource(getattr(knowledge_write_rpcs, helper)), f"{helper} skips {function}"
    assert "write_revision(" in inspect.getsource(imports), f"{function} does not write through write_revision"


@pytest.mark.parametrize(
    ("source", "carries"),
    [
        ("result = await update_knowledge(repo, fqn, writer=revision_line(req))", True),
        ("result = await create_knowledge(repo, upsert_by_title=title_search(req, upsert_by_title=True))", True),
        ("await refuse_unseen_write(self._repo, req, [req.fqn])\nresult = await update_knowledge(repo, fqn)", False),
    ],
)
def test_the_check_tells_a_carrier_from_the_refusal_beside_it(source: str, *, carries: bool) -> None:
    """The control: the BR-1.2 refusal names the line too, and does not record anything on it."""
    assert any(carrier in source for carrier in CARRIERS) is carries
