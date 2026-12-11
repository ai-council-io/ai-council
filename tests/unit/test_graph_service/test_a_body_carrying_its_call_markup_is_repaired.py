"""A knowledge body carrying the markup of the call that wrote it is repaired — decided, not left.

Rows are production's shapes (2026-09-23, read-only Cypher, values replaced): the call's own close
at the end, the same with `</invoke>`, `tags` glued into an entry whose tags came out empty, anchor
lists that disagree with the entry's own, a glued `type`, and a later edit appended below unclosed
markup. The controls are production's too: a close mid-body followed by prose, and quotations.

Where a value written inside the body disagrees with the entry's own field, the entry's field wins
and the value is discarded into the audit row (the owner's decision, 2026-09-23); tags are the
exception — the ones written inside are ADDED, since a label never changes what is delivered. The
only entry still left as it is: a body with nothing but markup in it, which no decision can empty.
"""
from __future__ import annotations

import re
from typing import Any

import pytest
from ai_council_shared.content_hash import knowledge_content_hash
from graph_service.domain import call_markup_repair
from graph_service.domain.call_markup_repair import (
    KnowledgeRepair,
    LeftAlone,
    plan_knowledge_repair,
    repair_knowledge_call_markup,
)
from graph_service.domain.knowledge.node_props import body_params
from graph_service.domain.knowledge.rows import tags_json

BODY = "## What was found\n\nThe sweep stopped at the second page."


def _row(content: str, *, tags: str = '["alpha"]', patterns: str = '["services/one/"]',
         type_: str = "note") -> dict[str, Any]:
    return {
        "fqn": "p1::knowledge/note/abc", "project_id": "p1", "type": type_, "title": "A title",
        "format": "markdown", "content": content, "tags": tags, "affected_patterns": patterns,
    }


def _repair(row: dict[str, Any]) -> KnowledgeRepair:
    plan = plan_knowledge_repair(row)
    assert isinstance(plan, KnowledgeRepair), plan
    return plan


def test_the_rows_here_are_the_rows_the_candidates_query_projects() -> None:
    """The fixture is derived from the producer: every key the plan and the hash read is one the
    candidates query ASKS Neo4j for — a key only this file typed would pass here and read as
    missing on a real row (`_knowledge_hash_from_row` would hash an empty title)."""
    projected = set(re.findall(r"\bAS (\w+)", call_markup_repair.CANDIDATES_CYPHER))
    assert projected == set(_row("x")), projected ^ set(_row("x"))


class TestRepaired:
    @pytest.mark.parametrize("tail", ["</content>\n", "</content>\n</invoke>\n"], ids=["close", "invoke"])
    def test_the_calls_own_close_is_cut(self, tail: str) -> None:
        plan = _repair(_row(BODY + tail))
        assert plan.content == BODY and plan.removed == tail
        assert plan.tags is None and plan.affected_patterns is None and plan.discarded == ()

    def test_glued_tags_fill_tags_that_came_out_empty(self) -> None:
        """1e69a89a…: the tags travelled inside the body and the entry was stored with none."""
        plan = _repair(_row(BODY + '\n</content>\n<parameter name="tags">["t-1", "t-2", "t-3"]', tags="[]"))
        assert plan.content == BODY and plan.tags == ["t-1", "t-2", "t-3"]
        assert plan.was_fields == {"tags": []} and plan.affected_patterns is None

    def test_a_glued_value_the_entry_already_carries_is_dropped(self) -> None:
        plan = _repair(_row(
            BODY + '</content>\n<tags>["beta", "alpha"]</tags>\n<type>note</type>\n</invoke>\n',
            tags='["alpha", "beta"]',
        ))
        assert plan.content == BODY and plan.tags is None and plan.discarded == ()

    def test_glued_anchors_fill_anchors_that_came_out_empty(self) -> None:
        plan = _repair(_row(BODY + "</content>\n<affected_patterns>mod_a, mod_b</affected_patterns>\n</invoke>\n",
                            patterns="[]"))
        assert plan.affected_patterns == ["mod_a", "mod_b"] and plan.was_fields == {"affected_patterns": []}


class TestTheEntrysOwnFieldWins:
    """A value written inside the body that disagrees with the entry's field is discarded — the
    field arrived through its own channel — and the value as written goes to the audit row."""

    @pytest.mark.parametrize(
        ("content", "discarded"),
        [
            (BODY + '\n</content>\n<parameter name="type">decision', (("type", "decision"),)),
            (BODY + "</content>\n<title>Another title</title>", (("title", "Another title"),)),
            (BODY + '</content>\n<parameter name="affected_patterns">["mod_a", "mod_c"]',
             (("affected_patterns", '["mod_a", "mod_c"]'),)),
            (BODY + '</content>\n<parameter name="repo">some-repo', (("repo", "some-repo"),)),
            (BODY + '</content>\n<parameter name="affected_patterns">mod_a,\nmod_b',
             (("affected_patterns", "mod_a,\nmod_b"),)),
        ],
        ids=["type", "title", "anchors-differ", "unknown-parameter", "unreadable-list"],
    )
    def test_the_body_is_cut_and_the_value_is_discarded(
        self, content: str, discarded: tuple[tuple[str, str], ...],
    ) -> None:
        plan = _repair(_row(content))
        assert plan.content == BODY
        assert plan.tags is None and plan.affected_patterns is None and plan.was_fields == {}
        assert plan.discarded == discarded

    def test_a_second_differing_value_for_filled_anchors_is_discarded(self) -> None:
        plan = _repair(_row(
            BODY + "</content>\n<affected_patterns>mod_a</affected_patterns>\n"
            "<affected_patterns>mod_b</affected_patterns>", patterns="[]",
        ))
        assert plan.affected_patterns == ["mod_a"]
        assert plan.discarded == (("affected_patterns", "mod_b"),)


class TestTagsAreJoined:
    """Tags written inside the body are ADDED to the entry's own: the owner's decision, because a
    label changes no delivery and every label here is one the author wrote. On the stand all three
    such entries carried their own tags as a strict subset of the glued list."""

    def test_the_tags_written_inside_are_added_to_the_entrys_own(self) -> None:
        plan = _repair(_row(BODY + '</content>\n<tags>["alpha", "beta", "gamma"]</tags>', tags='["alpha"]'))
        assert plan.tags == ["alpha", "beta", "gamma"] and plan.was_fields == {"tags": ["alpha"]}
        assert plan.discarded == ()

    def test_the_entrys_order_first_then_new_ones_as_written(self) -> None:
        plan = _repair(_row(BODY + '</content>\n<tags>["c", "a", "d"]</tags>', tags='["b", "a"]'))
        assert plan.tags == ["b", "a", "c", "d"]


class TestALaterParagraphIsKept:
    """Text below the markup, after a blank line, is an edit appended later — `update_knowledge`
    joins every append with a blank line — so it stays in the body."""

    def test_an_edit_appended_under_unclosed_tags_stays(self) -> None:
        """bf316c49…: `tags` glued without a close, and a later update appended under it."""
        plan = _repair(_row(
            BODY + '</content>\n<parameter name="tags">["alpha", "beta"]\n\n\n\n## Update 2026-08-21\nlater text',
        ))
        assert plan.content == BODY + "\n\n## Update 2026-08-21\nlater text"
        assert plan.kept_below == "## Update 2026-08-21\nlater text"
        assert plan.removed == '</content>\n<parameter name="tags">["alpha", "beta"]\n\n\n\n'
        assert plan.tags == ["alpha", "beta"]

    def test_a_paragraph_after_closed_markup_stays_too(self) -> None:
        plan = _repair(_row(BODY + '</content>\n<parameter name="tags">["alpha"]</parameter>\n\n## Update\nlater'))
        assert plan.content == BODY + "\n\n## Update\nlater" and plan.tags is None

    def test_a_body_of_markup_and_a_later_paragraph_keeps_the_paragraph(self) -> None:
        plan = _repair(_row('</content>\n<parameter name="tags">["alpha"]\n\nlater text'))
        assert plan.content == "later text"


# The nine entries the lossless pass left to a person, as production (5) and the local stand (4)
# held them on 2026-09-23: shapes and set relations measured read-only, values replaced. Stand
# entries acb6a0cb…, 89999b57…, 031159ce… share the "tags-wider-than-own" shape.
_LEFT_BEFORE = [
    pytest.param(
        _row(BODY + '</content>\n<tags>["t1", "t2"]</tags>\n<affected_patterns>["x/", "y/"]</affected_patterns>',
             tags='["t1", "t2"]', patterns='["a/", "b/"]'),
        None, ("affected_patterns",), "", id="prod-tags-equal-anchors-disjoint",
    ),
    pytest.param(
        _row(BODY + '\n</content>\n<parameter name="type">decision'), None, ("type",), "",
        id="prod-type-decision-over-note",
    ),
    pytest.param(
        _row(BODY + '</content>\n<parameter name="affected_patterns">["a/", "x/", "y/"]',
             patterns='["a/", "b/"]'),
        None, ("affected_patterns",), "", id="prod-anchors-overlapping",
    ),
    pytest.param(
        _row(BODY + '\n</content>\n<parameter name="tags">["t1", "t2", "t3"]\n\n\n\n## Update\ntext',
             tags='["t1", "t2"]'),
        ["t1", "t2", "t3"], (), "## Update\ntext", id="prod-unclosed-tags-and-an-appended-update",
    ),
    pytest.param(
        _row(BODY + '</content>\n<parameter name="affected_patterns">["x/"]', patterns='["a/"]'),
        None, ("affected_patterns",), "", id="prod-anchors-disjoint",
    ),
    pytest.param(
        _row(BODY + '</content>\n<tags>["t1", "t2", "t3"]</tags>', tags='["t1", "t2"]'),
        ["t1", "t2", "t3"], (), "", id="stand-tags-wider-than-own",
    ),
    pytest.param(
        _row(BODY + '</content>\n<tags>["t1"]</tags>\n<affected_patterns>["x/"]</affected_patterns>\n'
             "<branch>stable</branch>", tags="[]", patterns='["a/"]'),
        ["t1"], ("affected_patterns", "branch"), "", id="stand-tags-fill-anchors-and-an-unknown-parameter",
    ),
]


@pytest.mark.parametrize(("row", "tags", "discarded", "kept_below"), _LEFT_BEFORE)
def test_every_shape_left_to_a_person_before_is_decided_now(
    row: dict[str, Any], tags: list[str] | None, discarded: tuple[str, ...], kept_below: str,
) -> None:
    plan = _repair(row)
    assert "</content>" not in plan.content and plan.content.startswith(BODY)
    assert plan.tags == tags
    assert tuple(name for name, _ in plan.discarded) == discarded
    assert plan.kept_below == kept_below


class TestLeftAlone:
    def test_a_body_of_nothing_but_markup_is_named_and_not_changed(self) -> None:
        """Nothing to keep: emptying it would destroy the entry's only content (0 on production)."""
        plan = plan_knowledge_repair(_row('</content>\n<parameter name="tags">["alpha"]'))
        assert isinstance(plan, LeftAlone) and "nothing but markup" in plan.reason


class TestNotCandidates:
    @pytest.mark.parametrize(
        "content",
        [
            BODY + "</content>\n\n\n\n---\n\n## A later section\ntext",
            "Quoting the markup: <content>x</content>\n<tags>[]</tags> is what the model wrote.",
            # The two quotations the local stand's repair named on every start (2026-09-23): the
            # entry for ADR-135 and a curation changelog, both quoting the shape as Markdown code.
            BODY + "\n\nThe body held `…</content><title>…<tags>…`; the rest is prose.",
            BODY + '\n\n```\nthe body</content>\n<parameter name="tags">["a"]\n```\nThat is the shape.',
            # Words running on after the markup without a blank line are not an appended edit —
            # appends always come after one — so this reads as prose quoting a call, not a glued one.
            BODY + '</content>\n<parameter name="tags">["alpha"]</parameter>\nand then words',
        ],
        ids=["close-mid-body", "quotation", "quoted-inline-code", "quoted-fenced-block",
             "words-run-on-after-the-markup"],
    )
    def test_no_plan(self, content: str) -> None:
        assert plan_knowledge_repair(_row(content)) is None


class _Repo:
    """Serves the candidates, then answers each compare-and-set write."""

    def __init__(self, rows: list[dict[str, Any]], *, write_lands: bool = True) -> None:
        self.rows = rows
        self.write_lands = write_lands
        self.writes: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == call_markup_repair.CANDIDATES_CYPHER:
            return self.rows
        assert "WHERE k.content = $was" in cypher, cypher
        self.writes.append({"cypher": cypher, **params})
        return [{"repaired": 1 if self.write_lands else 0}]


def _no_relink(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _link(*_: object) -> None:
        raise AssertionError("no anchors arrived, so nothing may be relinked")

    monkeypatch.setattr(call_markup_repair, "_link_and_record", _link)


@pytest.mark.asyncio
class TestThePass:
    async def test_writes_the_repair_with_a_hash_of_what_is_now_stored(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        linked: list[tuple[str, list[str]]] = []

        async def _link(repo: object, pid: str, fqn: str, patterns: list[str]) -> None:
            linked.append((fqn, patterns))

        monkeypatch.setattr(call_markup_repair, "_link_and_record", _link)
        row = _row(BODY + "</content>\n<affected_patterns>mod_a</affected_patterns>", patterns="[]")
        repo = _Repo([row])

        outcome = await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]

        assert [r.fqn for r in outcome.repaired] == [row["fqn"]] and not outcome.left
        (write,) = repo.writes
        assert write["was"] == row["content"] and write["content"] == BODY
        assert write["affected_patterns"] == '["mod_a"]'
        # The hash read off the shared function, not off the module under test.
        assert write["content_hash"] == knowledge_content_hash(
            entry_type="note", title="A title", content=BODY, fmt="markdown",
            tags=["alpha"], affected_patterns=["mod_a"],
        )
        assert linked == [(row["fqn"], ["mod_a"])]

    async def test_a_tail_cut_links_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _no_relink(monkeypatch)
        repo = _Repo([_row(BODY + "</content>\n")])
        outcome = await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]
        assert len(outcome.repaired) == 1
        assert "affected_patterns" not in repo.writes[0] and "tags" not in repo.writes[0]

    async def test_a_discarded_value_writes_the_body_and_nothing_else(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The entry's own field wins by not being written at all — no `type`, no anchors, no relink."""
        _no_relink(monkeypatch)
        repo = _Repo([_row(BODY + '\n</content>\n<parameter name="type">decision\n'
                                  '<parameter name="affected_patterns">["mod_x"]')])
        outcome = await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]
        (write,) = repo.writes
        # The body and what every writer stores beside it (`body_params`), its hash — and nothing of the glued fields.
        assert set(write) == {"cypher", "fqn", "pid", "was", "content_hash", *body_params(BODY)}
        assert {key: write[key] for key in body_params(BODY)} == body_params(BODY)
        assert write["content"] == BODY
        assert write["content_hash"] == knowledge_content_hash(
            entry_type="note", title="A title", content=BODY, fmt="markdown",
            tags=["alpha"], affected_patterns=["services/one/"],
        )
        assert [name for name, _ in outcome.repaired[0].discarded] == ["type", "affected_patterns"]

    async def test_joined_tags_are_written_and_hashed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _no_relink(monkeypatch)
        repo = _Repo([_row(BODY + '</content>\n<tags>["beta"]</tags>')])
        await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]
        (write,) = repo.writes
        assert write["tags"] == tags_json(["alpha", "beta"])
        assert write["content_hash"] == knowledge_content_hash(
            entry_type="note", title="A title", content=BODY, fmt="markdown",
            tags=["alpha", "beta"], affected_patterns=["services/one/"],
        )

    async def test_an_edit_that_lands_first_wins(self) -> None:
        repo = _Repo([_row(BODY + "</content>\n")], write_lands=False)
        outcome = await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]
        assert not outcome.repaired
        assert [lf.reason for lf in outcome.left] == [
            "the body changed while the repair ran; the next start looks again",
        ]

    async def test_left_and_untouched_rows_write_nothing(self) -> None:
        repo = _Repo([
            _row('</content>\n<parameter name="tags">["alpha"]'),
            _row(BODY + "</content>\n\n\n---\n\nprose"),
        ])
        outcome = await repair_knowledge_call_markup(repo)  # type: ignore[arg-type]
        assert not repo.writes and not outcome.repaired and len(outcome.left) == 1


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.mark.asyncio
class TestTheAuditRow:
    """What makes every decision reversible: the body as it was, and what was set aside."""

    async def test_it_carries_the_body_as_it_was(self) -> None:
        from graph_service.audit import emit_knowledge_repairs

        audit = _Audit()
        was = BODY + "</content>\n<tags>[\"t-1\"]</tags>"
        await emit_knowledge_repairs(audit, [KnowledgeRepair(
            "p1::knowledge/note/abc", "p1", was=was, content=BODY, removed=was[len(BODY):],
            tags=["t-1"], was_fields={"tags": []},
        )])

        (row,) = audit.rows
        assert (row["entity_type"], row["entity_id"], row["action"]) == (
            "knowledge", "p1::knowledge/note/abc", "update",
        )
        assert row["payload_before"] == {"content": was, "tags": []}
        assert row["payload_after"]["content"] == BODY and row["payload_after"]["tags"] == ["t-1"]
        assert "ADR-144" in row["payload_after"]["reason"]
        assert "discarded" not in row["payload_after"] and "kept_below" not in row["payload_after"]

    async def test_it_names_what_the_entrys_own_field_won_over_and_what_was_kept(self) -> None:
        from graph_service.audit import emit_knowledge_repairs

        audit = _Audit()
        plan = _repair(_row(
            BODY + '</content>\n<parameter name="type">decision\n<parameter name="tags">["alpha", "beta"]'
            "\n\n## Update\nlater",
        ))
        await emit_knowledge_repairs(audit, [plan])

        (row,) = audit.rows
        assert row["payload_before"] == {"content": plan.was, "tags": ["alpha"]}
        after = row["payload_after"]
        assert after["discarded"] == [{"parameter": "type", "value": "decision"}]
        assert after["kept_below"] == "## Update\nlater"
        assert after["tags"] == ["alpha", "beta"]
