"""The address reaches the agent, or the whole change is decoration.

Four fields have now been computed by graph-service and lost on the way to a reader:
``branches`` (found end-to-end 2026-08-05, every unit and integration test green),
``contradictions`` (AF-134), ``anchored_now`` (found by session 0d running the real entry
point), and — caught by this file's subject during its own first live check —
``matched_by``, which reached the MCP surface as nothing at all because the gateway's
response model drops undeclared keys and the MCP renderer prints named attributes.

The shape of the mistake is always the same and never visible from either side: each hop is
correct in isolation, the tests on both ends pass, and the signal dies in the middle. So the
hops are asserted as a chain, in one file, by name. This is a structural test on purpose — it
is checking that four independently-edited files still agree, which is exactly what no
behavioural test of any one of them can see.
"""
from __future__ import annotations

import inspect

FIELD = "matched_by"


def test_every_delivery_query_projects_it() -> None:
    """EVERY one, counted from the queries themselves rather than from a number here.

    The first version of this test asserted "== 2" — the number I believed there were — and
    passed while `KNOWLEDGE_FOR_BRIEFING_CYPHER` carried nothing. It was found by running
    the real tool against the real stack and seeing ten entries come back with no address,
    from a third query neither the code reading nor the test had looked for. A hardcoded
    count tests the author's picture of the system; deriving it tests the system.
    """
    from tests.knowledge_modules import knowledge_namespace, knowledge_source

    src = knowledge_source()
    names = knowledge_namespace()
    delivery = [
        name for name in names
        if name.startswith("KNOWLEDGE_FOR_") and name.endswith("_CYPHER")
    ]
    assert len(delivery) >= 3, "delivery queries are named by convention; the convention moved"
    for name in delivery:
        assert f"AS {FIELD}" in str(names[name]), (
            f"{name} delivers entries to an agent without saying why they arrived"
        )
    assert f'"{FIELD}": _matched_by(row)' in src, (
        "the shaper every delivery surface reads no longer sets it"
    )


def test_it_is_on_the_wire_between_rag_and_the_gateway() -> None:
    """The hop that actually swallowed it, and the one no amount of code reading found.

    ``brief_me_on`` crosses rag-service → api-gateway as a TYPED proto message, not as the
    JSON payload every other delivery query uses. A field-by-field projection drops whatever
    it does not name, silently, with every test on both sides green — which is how this same
    message lost ``branches`` across four services in 2026-08-05 and nearly lost
    ``contradictions`` after it. Both facts are written in the proto's own comments, and I
    read past them: the field went in at five hops, the live tool returned ten entries with
    no address, and only then did the sixth hop become visible.
    """
    from ai_council_proto.ai_council.rag.v1 import KnowledgeItem

    assert FIELD in KnowledgeItem.__dataclass_fields__, (
        "the contract between rag-service and the gateway cannot carry the address"
    )
    item = KnowledgeItem(matched_by=["provisional_until"])
    assert item.matched_by == ["provisional_until"]


def test_both_ends_of_the_wire_name_it() -> None:
    """One constructor on each side; naming it in the message is necessary, not sufficient."""
    import inspect

    from api_gateway.routes import enforcement as gateway
    from rag_service import servicer as rag

    assert f"{FIELD}=[str(m) for m in" in inspect.getsource(rag._knowledge_item), (
        "rag-service builds the message without putting the address on it"
    )
    assert f'{FIELD}=list(getattr(item, "{FIELD}", []))' in inspect.getsource(
        gateway._knowledge_item,
    ), "the gateway reads the message without taking the address off it"


def test_the_gateway_declares_it() -> None:
    """Pydantic drops what a response model does not name, silently and at the last hop.

    Read off the model rather than the source: a field declared in a comment, or on a
    sibling schema, is the failure this asserts against.
    """
    from api_gateway.schemas.enforcement import KnowledgeItemSchema

    assert FIELD in KnowledgeItemSchema.model_fields, (
        "the gateway strips the address before the agent ever sees it"
    )
    assert KnowledgeItemSchema.model_fields[FIELD].annotation == list[str]


def test_the_hook_renders_it_on_the_line_that_gets_scanned() -> None:
    """The Read hook is the larger delivery channel in normal work.

    On the title line specifically: an address printed below the body arrives after the
    reader has already decided whether to read, which is the decision it exists to change.
    """
    from mcp_server.hook_delivery.file_context import (  # noqa: PLC0415 — the Read hook's renderer (HK-1.2)
        FileContextRequest,
        render_file_context,
    )

    entry = {"type": "note", "title": "The entry", "content": "A short body.", "fqn": "p::knowledge/note/a",
             FIELD: ["services/payments/refund.py"]}
    text = render_file_context({"knowledge": [entry]}, FileContextRequest()).text
    title_line = next(line for line in text.splitlines() if line.startswith("  [Knowledge/note] The entry"))
    assert "— on services/payments/refund.py" in title_line, "the reason is not printed with the title"


def test_the_mcp_renders_it_beside_the_title() -> None:
    """The other agent-facing surface, and the one that names its attributes explicitly."""
    from mcp_server.tools import enforcement

    src = inspect.getsource(enforcement)
    assert f'{FIELD}="{{xml_attr(anchors)}}"' in src
    assert f'k.get("{FIELD}", [])' in src


def test_an_absent_reason_renders_as_it_always_did() -> None:
    """7 842 of 28 515 live edges predate the property, and a guessed reason is worse.

    Exercised rather than inspected: this is the branch every entry written before today
    takes, so a formatter that emits an empty ``matched_by=""`` would put a meaningless
    attribute on most of the corpus.
    """
    from mcp_server.tools.enforcement import _fmt_brief

    out = _fmt_brief({
        "target_fqn": "p::file/x.py",
        "target_type": "File",
        "knowledge": [{"type": "note", "title": "Old", "content": "b"}],
    })

    assert "<knowledge" in out
    assert FIELD not in out


def test_a_reason_that_exists_is_printed() -> None:
    from mcp_server.tools.enforcement import _fmt_brief

    out = _fmt_brief({
        "target_fqn": "p::file/x.py",
        "target_type": "File",
        "knowledge": [{
            "type": "decision", "title": "Drafts never reach delivery", "content": "b",
            FIELD: ["provisional_until"],
        }],
    })

    assert 'matched_by="provisional_until"' in out


# ---------------------------------------------------------------------------
# The audit that found this file's second subject.
#
# Four signals were found on 2026-08-23 computed by the delivery path and dropped before
# their reader. Rather than look for a fifth by eye, the delivery queries were listed against
# what the shaper passes on — and the fifth fell out: `assembled_from_count`, projected on all
# three queries, read by BOTH renderers, and never shaped. The badge could not appear.
#
# So the audit becomes the test. It has no list of column names in it: a column added to a
# delivery query is either carried or deliberately named here as ordering-only.
# ---------------------------------------------------------------------------

#: Columns a delivery query returns for the query's own use, not for a reader.
#:
#: Each is here because something in the QUERY consumes it, so projecting it without shaping
#: it is correct. Anything else that a query computes is computed for a reader, and a reader
#: that never receives it is the defect this file is about.
#:
#: One entry, because the rest are DERIVED below. The ranker's own columns used to be
#: restated here, and a restatement is a second registry of one fact: adding a ranking term
#: then failed this test for no defect, and the fix — typing the name here too — is exactly
#: the hand-maintained list `correctness-must-not-depend-on-a-hand-maintained-registry`
#: forbids. Measured 2026-09-08: ranking by graph mechanics added `anchor_breadth` and
#: `freshness_verdict` to the delivery queries and this gate reported them as computed for
#: nobody, while `_RANKING_ONLY_COLUMNS` — which the ranker actually reads — already named
#: all four with the reason each is not on the wire. (`freshness_verdict` has since gone with
#: the curator that wrote it, KC-2.21; three remain.)
ORDERING_ONLY = {
    "author_ids",   # carried for the draft-ownership predicate, never rendered
    # The entity reads' first ORDER BY term and `_ranked_delivery`'s tier: the target's own entries
    # before those only about what holds it (ADR-186 amendment 2026-10-27). The `matched_by` beside
    # each entry already tells the reader which anchor brought it.
    "holder_only",
}


def test_no_delivery_column_is_computed_for_nobody() -> None:
    import re

    from graph_service.domain.knowledge import queries as knowledge_queries
    from graph_service.domain.knowledge import reads as knowledge_reads
    from graph_service.domain.knowledge import revision_select

    from tests.knowledge_modules import knowledge_namespace

    shaped = set(re.findall(r'"(\w+)":', inspect.getsource(knowledge_reads._entry_summary)))
    # The ranker is a READER — it just reads before the payload is built rather than after,
    # so its columns are consumed rather than orphaned. Taken from the tuple the ranking view
    # is actually built from, so a term the ranker stops reading loses its exemption on the
    # same edit that removes it, and one it starts reading gains it without a second edit.
    ranked = set(knowledge_reads._RANKING_ONLY_COLUMNS)
    names = knowledge_namespace()
    for name in names:
        if not (name.startswith("KNOWLEDGE_FOR_") and name.endswith("_CYPHER")):
            continue
        # The chosen text's own Cypher (`revision_select.SELECTED_TEXT`) names what it computes inside it, and the
        # query reads its columns from it as ``text``: neither is a column the delivery returns.
        query = str(names[name]).replace(revision_select.SELECTED_TEXT, "SELECTED_TEXT")
        # The supersession's subquery names what it computes for another entry: one column, ``contradictions``.
        query = query.replace(knowledge_queries.KNOWLEDGE_CONTRADICTIONS_PROJECTION, "[] AS contradictions")
        returned = set(re.findall(r"AS (\w+)", query)) - {"text"}
        orphaned = returned - shaped - ORDERING_ONLY - ranked
        assert not orphaned, (
            f"{name} computes {sorted(orphaned)} on every delivery and no reader ever "
            f"receives them — add them to _entry_summary, to _RANKING_ONLY_COLUMNS if the "
            f"ranker reads them, or to ORDERING_ONLY with the reason the query needs them"
        )


def test_the_ranker_s_exemption_covers_only_what_it_reads() -> None:
    """The derivation above is only honest while `_RANKING_ONLY_COLUMNS` is the ranker's own.

    A tuple nothing consumes would be a place to park any column that fails the gate — the
    hand-maintained list under a new name. So pin it to the code that builds the ranking
    view: every exempted column must appear in `_ranked_delivery`'s source, and the source
    must build the view FROM the tuple rather than restating its members.

    Both halves were broken on purpose 2026-09-08 and both went red: projecting
    `k.title AS nobody_reads_this` on `KNOWLEDGE_FOR_ENTITY_CYPHER` failed the gate above by
    name, and rewriting the view to restate `created_at`/`updated_at` instead of deriving
    them failed this one.
    """
    from ai_council_shared import knowledge_ranking
    from graph_service.domain.knowledge import reads as knowledge_reads

    built = inspect.getsource(knowledge_reads._ranked_delivery)
    assert "_RANKING_ONLY_COLUMNS" in built, (
        "the ranking view no longer reads _RANKING_ONLY_COLUMNS, so the tuple exempts "
        "columns nobody consumes — the gate above is now excusing the defect it exists for"
    )
    # A floor, because an empty tuple exempts nothing and would make the loop below
    # vacuous — the shape this base already requires of any gate deriving its own
    # population.
    assert len(knowledge_reads._RANKING_ONLY_COLUMNS) > 0, (
        "an empty tuple exempts nothing and hides that"
    )
    # STRONGER than the truthiness check this replaced, and not by accident. That one
    # read `assert knowledge_reads._RANKING_ONLY_COLUMNS`, whose operand is a four-element
    # literal tuple — so it could not fail as the code stands, and pyright said so
    # (`reportAssertAlwaysTrue`).
    #
    # Its intent was "the tuple exempts something". What actually needs guarding is
    # narrower and checkable: every exempted column must be one the RANKER reads,
    # because that is the whole justification for carrying it into the view while
    # keeping it out of the payload. A column added here that nothing ranks by is an
    # exemption for a field nobody consumes — the defect the gate above exists to
    # stop, arriving through this tuple instead.
    #
    # The subject is the RANKING MODULE, and both narrowings were tried and refuted
    # by the test going red, which is why they are written down rather than implied:
    #
    #   `_ranked_delivery`              red on every one. The view reads the columns
    #                                   THROUGH the tuple, which is the design the
    #                                   first assertion pins — its source spells no
    #                                   column name, by construction.
    #   `rank_knowledge_entries` alone  red on `anchor_breadth`. The ranking is
    #                                   composed of helpers; the scoring of breadth
    #                                   lives beside the entry point, not inside it.
    #
    # So the honest question is "does the ranking read this column at all", and its
    # subject is the module.
    ranker = inspect.getsource(knowledge_ranking)
    for column in knowledge_reads._RANKING_ONLY_COLUMNS:
        assert column in ranker, (
            f"{column!r} is exempted from the delivery payload, but "
            f"`rank_knowledge_entries` never reads it — so the exemption covers a "
            f"column nothing orders by and nothing renders"
        )


def test_the_assembled_badge_can_actually_appear() -> None:
    """AF-232 end to end on the renderer, because the projection alone proved nothing.

    The graph held the count, both renderers asked for it, and the badge was unreachable for
    as long as the shaper sat between them. Nothing on either side could see that.
    """
    from mcp_server.tools.enforcement import _fmt_brief

    out = _fmt_brief({
        "target_fqn": "p::file/x.py", "target_type": "File",
        "knowledge": [{"type": "note", "title": "Merged", "content": "b",
                       "assembled_from_count": 3}],
    })

    assert "ASSEMBLED" in out, "an assembly is still handed over as though a person wrote it"


def test_the_query_projects_everything_its_shaper_reads() -> None:
    """Derived from the READER, which is where this class keeps hiding.

    `merged_into` was added to the domain, the gateway schema, the renderer and a
    hop-by-hop test — and the graph query that feeds them was never taught to return it. The
    property existed on the node, the shaper asked for it, and the answer was always empty:
    live, a retired entry with a recorded successor still printed "no successor was
    recorded". Every hop test passed, because every hop was in fact correct.

    So the expectation is taken from `_entry_from_row` — every key it pulls out of a row must
    be projected by the query that produces those rows. A list of column names here would be
    written by the same person who forgot one.
    """
    import re

    from graph_service.domain.knowledge import queries as knowledge_queries
    from graph_service.domain.knowledge import rows as knowledge_rows

    shaper = inspect.getsource(knowledge_rows._entry_from_row)
    # ANY helper, named or not: `\w+(row, "name")` rather than a list of the helpers this
    # test happens to know. The list version read `text` and `_timestamp` and missed
    # `integer` — so `linked_count` sat unprojected and every single-entry read reported the
    # entry bound to nothing, including one with 1 294 live edges (measured 2026-09-10, ten
    # of ten well-linked entries answered 0 through the REST read while the write path
    # answered correctly). The gate that exists to catch a missing column was itself missing
    # a column, for the same reason: its population was narrower than its subject.
    read = set(re.findall(r'\w+\(row,\s*"(\w+)"', shaper))
    read |= set(re.findall(r'row\.get\("(\w+)"', shaper))

    assert len(read) >= 10, f"the shaper stopped reading rows the way this test expects: {read}"

    # Columns the shaper derives rather than reads straight through.
    derived = {"tags", "affected_patterns", "author_ids", "pattern_bindings"}
    missing = {
        name for name in read - derived
        if f"AS {name}" not in knowledge_queries.GET_KNOWLEDGE_CYPHER
    }

    assert not missing, (
        f"the shaper reads {sorted(missing)} and GET_KNOWLEDGE_CYPHER never returns them, "
        f"so they are silently empty on every read"
    )
