"""The gateway's response schemas must carry an entry's branches.

Pydantic drops undeclared fields. graph-service collects which branches an entry
lives on, rag-service passes it through, and this schema is the LAST hop before
the agent — so a field missing here makes the whole chain silently pointless.

That is exactly what happened: unit tests and seven Neo4j integration tests were
green, `GetKnowledgeForBriefing` demonstrably returned ``branches``, and the
brief reaching the agent had no placement at all. None of those tests crosses
this boundary; only the end-to-end run did (2026-08-05).

The label is not decoration. An agent weighs a note written on somebody's
feature branch differently from one on the default — proposal versus settled
decision — and merging the two without knowing is what published a private entry
to a whole repository (D21).
"""
from __future__ import annotations

from api_gateway.schemas.enforcement import (
    BriefMeOnResponse,
    KnowledgeItemSchema,
)


class TestABriefKeepsThePlacement:
    def test_the_item_schema_declares_branches(self) -> None:
        item = KnowledgeItemSchema(
            fqn="p::knowledge/note/1", type="note", title="t", content="c",
            branches=["feat/rewind"],
        )

        assert item.model_dump()["branches"] == ["feat/rewind"]

    def test_an_entry_on_no_branch_survives_as_an_empty_list(self) -> None:
        """Not None and not absent: "on no branch" is the pre-branch shape,
        visible to everyone, and the renderer distinguishes it from a value it
        was never given."""
        item = KnowledgeItemSchema(fqn="f", type="note", title="t", content="c")

        assert item.model_dump()["branches"] == []

    def test_the_field_survives_a_whole_brief(self) -> None:
        """The path that actually failed: the item is nested inside the brief's
        response model, and validation there is where the field was dropped."""
        brief = BriefMeOnResponse.model_validate({
            "target_fqn": "p::file/app/pay.py",
            "target_type": "File",
            "knowledge": [{
                "fqn": "p::knowledge/note/1", "type": "note",
                "title": "a proposal", "content": "body",
                "branches": ["hypo/e2e-unseen"],
            }],
        })

        assert brief.model_dump()["knowledge"][0]["branches"] == [
            "hypo/e2e-unseen",
        ]

    def test_the_route_builds_the_item_in_exactly_one_place(self) -> None:
        """The hop that actually lost it last, now closed structurally.

        The route projects the proto field by field, so a value the contract carries is
        dropped unless it is named — and nothing fails, which is why the label crossed four
        services and died three separate times before anyone saw it.

        This assertion used to COUNT `branches=` against `KnowledgeItemSchema(`, and counting
        is a proxy for the property rather than the property. It proved that in the most
        direct way available: a third construction was added (find_similar's
        `matched_knowledge`, 2026-08-19) without the field, and the count caught it only
        because the two numbers happened to disagree — a construction that dropped `branches`
        while some unrelated line elsewhere said `branches=` would have passed.

        One mapper is the property. A field added to the message now reaches every caller of
        this route, and there is nowhere for the next one to be forgotten.
        """
        import inspect  # noqa: PLC0415

        from api_gateway.routes import enforcement  # noqa: PLC0415

        src = inspect.getsource(enforcement)
        constructions = src.count("KnowledgeItemSchema(")

        assert constructions == 1, (
            f"{constructions} places build a KnowledgeItemSchema; there must be exactly one "
            "(`_knowledge_item`), or the next field added to the message will reach some "
            "callers and not others with nothing failing"
        )
        mapper = inspect.getsource(enforcement._knowledge_item)  # noqa: SLF001
        for field in ("branches=", "contradictions=", "created_at="):
            assert field in mapper, f"the single mapper drops {field}"

    def test_an_unknown_extra_field_is_still_dropped(self) -> None:
        """The schema stays a contract. This test exists so the fix above reads
        as "declare what you mean to pass", not "stop validating"."""
        item = KnowledgeItemSchema.model_validate({
            "fqn": "f", "type": "note", "title": "t", "content": "c",
            "smuggled": "should not appear",
        })

        assert "smuggled" not in item.model_dump()
