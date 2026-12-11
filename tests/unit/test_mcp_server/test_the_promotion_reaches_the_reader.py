"""AF-36, the last hop: the origin the server now carries must reach the agent.

graph-service projects `promoted_at` / `promoted_from_hash` and attaches `draft_history`. The
gateway route declares no `response_model`, so the dict crosses whole — which means this
renderer is the ONLY place the work can still die, and dying here looks exactly like an entry
that was never promoted.

The keys are read off the PRODUCER's source, not typed here. The AF-111 pass measured why: of
eleven mutations, the three that survived were all hops, and one of them was this renderer
staying silent on a path whose sibling still mentioned the key. "The renderer MENTIONS a key"
and "this path CALLS the renderer" are different claims.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from mcp_server.tools import knowledge_tool as kt

RENDERER = Path(kt.__file__)


def _origin_keys_the_producer_attaches() -> set[str]:
    """Every key the READ path adds to describe where an entry came from.

    Derived by walking the producer for the two shapes it uses — the conditional spread in
    `_entry_from_row` and the plain assignment in `get_knowledge` — and resolving names against
    graph-service's own namespace, because `PROMOTED_AT` arrives as an imported NAME rather
    than a literal. A literal-only walk returns one key fewer and looks complete: the exact
    blind spot recorded for `pattern_bindings`.
    """
    from tests.knowledge_modules import knowledge_namespace, knowledge_tree

    constants = {n: v for n, v in knowledge_namespace().items() if isinstance(v, str) and n.isupper()}
    tree = knowledge_tree()
    keys: set[str] = set()

    def _named(node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id in constants:
            return constants[node.id]
        return None

    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if func.name not in {"_entry_from_row", "get_knowledge"}:
            continue
        for node in ast.walk(func):
            # `{PROMOTED_AT: ..., PROMOTED_FROM_HASH: ...} if PROMOTED_AT in row else {}`
            if isinstance(node, ast.IfExp) and isinstance(node.body, ast.Dict):
                keys.update(k for k in map(_named, node.body.keys) if k)
            # `entry["draft_history"] = drafts`
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Subscript):
                        name = _named(target.slice)
                        if name == "draft_history":
                            keys.add(name)
    return keys


def _entry(**extra: Any) -> dict[str, Any]:
    return {"fqn": "p::knowledge/note/x", "type": "note", "title": "t",
            "content": "the reviewed text", **extra}


DRAFT = {"content_hash": "h-draft", "content": "what the machine wrote",
         "title": "chore: bump deps", "captured_at": "2026-08-27T00:00:00Z"}


class TestTheRendererReadsEveryOriginKey:
    def test_the_walk_found_the_producer_at_all(self) -> None:
        """Without this the sweep below is vacuous: an empty key set passes every check.

        The floor is DERIVED, not a count typed here. The first version asserted `== 3` and
        went red at five: the walk also picks up `content_hash` and `freshness`, the two
        conditional keys added for the same reason ours are. That is the walk being RIGHT — it
        found the whole class of "present only when the query asked" — so the number was the
        thing that was wrong, and a number is what an author invents when they could read.
        """
        from graph_service.domain.provisional import PROMOTED_AT, PROMOTED_FROM_HASH

        found = _origin_keys_the_producer_attaches()
        missing = [k for k in (PROMOTED_AT, PROMOTED_FROM_HASH, "draft_history")
                   if k not in found]
        assert not missing, (
            f"the walk did not find {missing}; it returned {sorted(found)}. A walk that stops "
            "matching one of the two producer shapes reports a clean renderer about a renderer "
            "it never checked"
        )

    def test_every_key_the_producer_attaches_is_read_here(self) -> None:
        source = RENDERER.read_text(encoding="utf-8")
        unread = sorted(k for k in _origin_keys_the_producer_attaches() if k not in source)
        assert not unread, (
            f"graph-service attaches {unread} and this renderer never names them, so the origin "
            "reaches the client and stops one line short of the agent"
        )


class TestTheBlockSaysWhatIsTrue:
    def test_a_promoted_entry_shows_its_draft(self) -> None:
        out = kt._format_knowledge_entry(
            "p::knowledge/note/x",
            _entry(promoted_at="2026-08-27T00:00:00Z", promoted_from_hash="h-draft",
                   draft_history=[DRAFT]),
        )
        assert "<promotion" in out
        assert 'content_hash="h-draft"' in out
        assert "chore: bump deps" in out
        assert "draft_history=True" in out, "the block must name the call that reads the text"

    def test_an_ordinary_entry_says_nothing(self) -> None:
        """The control. A line reading "this grew out of no draft" on every entry is noise that
        teaches readers to skip the block on the one entry where it matters."""
        out = kt._format_knowledge_entry("p::knowledge/note/x", _entry())
        assert "<promotion" not in out

    def test_a_stamp_with_no_kept_text_says_the_text_is_gone(self) -> None:
        """The population that reaches this first, and the reason silence is forbidden here.

        `promoted_from_hash` has been written since AM-6.2; bodies only since 2026-08-27. An
        entry promoted before the capture carries a hash naming text nobody kept, and printing
        nothing about it is indistinguishable from "never promoted" — the false-zero shape the
        project's own rule about unmeasurable signals forbids.
        """
        out = kt._format_knowledge_entry(
            "p::knowledge/note/x",
            _entry(promoted_at="2026-07-01T00:00:00Z", promoted_from_hash="h-lost"),
        )
        assert "<promotion" in out
        assert "was not kept" in out
        assert "draft_history=True" not in out, (
            "offering a call that can only come back empty sends the reader to a door that "
            "does not open — worse than saying nothing"
        )


class TestTheFlagChangesWhichTextIsWindowed:
    def test_the_tool_forwards_the_flag(self) -> None:
        """The hop no behavioural test covers: the tool could render perfectly and never pass
        the parameter, which is exactly how the AF-111 mutation `tool drops the hash` survived.
        """
        fn = getattr(kt.get_knowledge, "fn", kt.get_knowledge)
        assert "draft_history" in fn.__code__.co_varnames
        source = ast.parse(RENDERER.read_text(encoding="utf-8"), filename=str(RENDERER))
        forwarded = False
        for node in ast.walk(source):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_format_knowledge_entry"):
                forwarded |= any(kw.arg == "draft_history" for kw in node.keywords)
        assert forwarded, "get_knowledge renders without passing draft_history through"

    def test_true_shows_the_draft_and_not_the_body(self) -> None:
        out = kt._format_knowledge_entry(
            "p::knowledge/note/x",
            _entry(promoted_at="2026-08-27T00:00:00Z", promoted_from_hash="h-draft",
                   draft_history=[DRAFT]),
            draft_history=True,
        )
        assert "what the machine wrote" in out
        assert "the reviewed text" not in out
        assert "UNREVIEWED" in out, "the reader must be told this is not the entry's own text"

    def test_false_shows_the_body_and_not_the_draft(self) -> None:
        """The control that makes the pair mean something: without it a renderer that always
        showed the draft would satisfy the test above."""
        out = kt._format_knowledge_entry(
            "p::knowledge/note/x",
            _entry(promoted_at="2026-08-27T00:00:00Z", promoted_from_hash="h-draft",
                   draft_history=[DRAFT]),
        )
        assert "the reviewed text" in out
        assert "what the machine wrote" not in out

    def test_asking_for_a_text_that_does_not_exist_falls_back_and_says_so(self) -> None:
        """Fail-open, loudly. Returning an empty window would read as "the entry is empty"."""
        out = kt._format_knowledge_entry(
            "p::knowledge/note/x", _entry(), draft_history=True,
        )
        assert "nothing to show" in out
        assert "the reviewed text" in out


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
