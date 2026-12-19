"""`search_code` falls back to the token index when the lexical path finds nothing (AM-13.2.b).

## Backoff, not fusion, and the choice was measured

Both were scored on a corpus written for the capability
(`tests/reference/corpora/ts_clean_arch_identifier_retrieval.json`, 10 identifier-shaped
questions over camelCase TypeScript):

| metric    | lexical | token | RRF fused | backoff |
|-----------|---------|-------|-----------|---------|
| recall@1  | 0.617   | 0.700 | 0.700     | 0.717   |
| recall@10 | 0.850   | 0.750 | 0.950     | 0.950   |
| MRR       | 0.850   | 0.850 | 0.864     | 0.950   |

Backoff wins on every metric AND loses no question, while fusion drops `q-abbrev-repo` from
1.000 to 0.143 — an aggregate hides that, a per-question print does not.

The fact that settled it: on the one question the lexical path cannot answer
(`find_by_user_id` against code that says `findByUserId`) the lexical path returned **zero
rows**, while on the other nine it returned 1 to 27. So a mechanism that fires only on
emptiness catches exactly the case it is for and touches nothing else.

## Why the policy lives in the tool

Beside the retrieval policies already here — `OVERFETCH_FACTOR` and `_diversified` (AM-4.3).
Putting it in the gateway would make a thin proxy decide which retriever answers.

## The caller must be told the path changed

The token index matches WHOLE TOKENS and requires all of them, which is different semantics
from a substring search. A result page that hides which retriever produced it invites the
reader to draw conclusions the match model does not support.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from xml.etree import ElementTree

import pytest


def _rows(*names: str) -> dict[str, Any]:
    return {
        "results": [
            {
                "fqn": f"p::ts_function/infra.repo.{name}",
                "name": name,
                "node_type": "Function",
            }
            for name in names
        ],
        "total": len(names),
    }


def _token_rows(*names: str) -> dict[str, Any]:
    return {
        "results": [
            {
                "fqn": f"p::ts_function/infra.repo.{name}",
                "text": f"async {name}() {{ … }}",
                "score": 0.0,
                "collection": "code_elements",
                "metadata": {"name": name},
            }
            for name in names
        ],
    }


def _client(lexical: dict[str, Any], token: dict[str, Any]) -> AsyncMock:
    client = AsyncMock()
    client.search_entities = AsyncMock(return_value=lexical)
    client.token_search = AsyncMock(return_value=token)
    # The tree measured nothing: the reader states no line.
    client.get_session_branch = AsyncMock(return_value={"branch": ""})
    return client


def _wire(monkeypatch: pytest.MonkeyPatch, client: AsyncMock) -> None:
    """`resolve_project` is a module-level import in the tool, not a client method."""
    from mcp_server.tools import search as search_tool

    monkeypatch.setattr(search_tool, "get_client", lambda: client)
    monkeypatch.setattr(
        search_tool, "resolve_project", AsyncMock(return_value="p-1"),
    )


@pytest.mark.asyncio
async def test_an_empty_lexical_result_falls_back_to_the_token_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp_server.tools import search as search_tool

    client = _client(_rows(), _token_rows("findByUserId"))
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="find_by_user_id", project="p-1")

    client.token_search.assert_awaited_once()
    assert "findByUserId" in out


@pytest.mark.asyncio
async def test_the_fallback_names_itself_in_the_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The match model changed — whole tokens, all of them — so the page must say so."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows(), _token_rows("findByUserId"))
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="find_by_user_id", project="p-1")
    assert "token" in out.lower()


@pytest.mark.asyncio
async def test_a_non_empty_lexical_result_is_never_reranked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The property that makes backoff safe, and the one fusion lacks: a question the lexical
    path ANSWERED cannot be altered.

    This test used to assert `token_search.assert_not_awaited()` — the mechanism rather than
    the property — and that was too strong. The graph's entity search can only ever answer
    about CODE: knowledge entries carry a `title`, not a `name`, and are not in the entity
    index at all. So its non-emptiness is an answer to the code question and no answer at all
    to "what did anyone WRITE about this word", which is why the tool now asks the knowledge
    half regardless. What must not change is the code ranking, and that is what is asserted.
    """
    from mcp_server.tools import search as search_tool

    client = _client(_rows("BookRepository"), _token_rows("something-else"))
    client.token_search = AsyncMock(return_value={"results": []})
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="repo", project="p-1")

    assert "BookRepository" in out
    assert "something-else" not in out


@pytest.mark.asyncio
@pytest.mark.parametrize(("budget", "shown", "knowledge_shown"), [(None, "2", "1"), (1, "1", "0")])
async def test_written_knowledge_rides_along_when_the_graph_answered(
    monkeypatch: pytest.MonkeyPatch,
    budget: int | None,
    shown: str,
    knowledge_shown: str,
) -> None:
    """The defect this closes, measured on two populations by two sessions.

        184 real single-word queries from transcripts   gate shut for  91.3 %
        120 words sampled from live `##` headings       gate shut for  74-87 %

    and the gate opens where it is least needed: `project` (1451 entities carry it in a name),
    `servicer` (1802), `delete` (440) are all locked out, while `fabricated` and `thumb` get
    through. The commoner the word, the likelier some entity is named with it — and this
    repository names its tests as whole English sentences, which multiplies it.
    """
    from mcp_server.tools import formatters
    from mcp_server.tools import search as search_tool

    if budget is not None:
        monkeypatch.setattr(formatters, "SEARCH_RESPONSE_BUDGET_CHARS", budget)

    client = _client(_rows("BookRepository"), _token_rows())
    client.token_search = AsyncMock(return_value={
        "results": [{"fqn": "p::knowledge/decision/abc", "text": "why the repo is like this",
                     "score": 0.0, "collection": "architecture_insights", "metadata": {}}],
    })
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="repo", project="p-1")

    # Asked for the KNOWLEDGE collection only: re-asking for everything would hand back the
    # code rows the caller already has, in a different order.
    assert client.token_search.await_args.kwargs["collection"] == "architecture_insights"
    assert "BookRepository" in out
    assert ("knowledge/decision/abc" in out) == (budget is None)
    header = ElementTree.fromstring(out).attrib  # noqa: S314 — XML generated by the tool
    assert header["total"] == "1"
    assert header["total_scope"] == "neo4j"
    assert header["shown"] == shown
    assert header["written_knowledge_shown"] == knowledge_shown


@pytest.mark.asyncio
async def test_the_written_half_names_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row the graph NAMED and a row the token index found in a body are different claims;
    a page that mixes them without saying so invites conclusions neither supports."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows("BookRepository"), _token_rows())
    client.token_search = AsyncMock(return_value={
        "results": [{"fqn": "p::knowledge/decision/abc", "text": "…", "score": 0.0,
                     "collection": "architecture_insights", "metadata": {}}],
    })
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="repo", project="p-1")
    assert "written-knowledge" in out


@pytest.mark.asyncio
async def test_a_failing_written_lookup_leaves_the_code_answer_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An addition, never a dependency — the same guarantee the backoff already had."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows("BookRepository"), _token_rows())
    client.token_search = AsyncMock(side_effect=RuntimeError("vector-service down"))
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="repo", project="p-1")
    assert "BookRepository" in out


@pytest.mark.asyncio
async def test_both_empty_stays_an_honest_empty_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backoff that found nothing must not turn "not found" into an error or a stale page."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows(), _token_rows())
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="zzqqxx", project="p-1")
    client.token_search.assert_awaited_once()
    assert "zzqqxx" in out


@pytest.mark.asyncio
async def test_a_failing_token_index_leaves_the_empty_lexical_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backoff is an improvement, not a dependency: if it breaks, `search_code` still
    answers "nothing matched" rather than failing the whole call."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows(), _token_rows())
    client.token_search = AsyncMock(side_effect=RuntimeError("vector-service down"))
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="find_by_user_id", project="p-1")
    assert "find_by_user_id" in out


@pytest.mark.asyncio
async def test_the_semantic_branch_is_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`semantic=True` asks for the vector path explicitly; a caller who chose it must not be
    silently handed a different retriever."""
    from mcp_server.tools import search as search_tool

    client = _client(_rows(), _token_rows("findByUserId"))
    client.semantic_search = AsyncMock(return_value={"results": [], "total": 0})
    _wire(monkeypatch, client)

    await search_tool.search_code(query="find_by_user_id", project="p-1", semantic=True)
    client.token_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_malformed_written_answer_is_treated_as_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_with_written_knowledge` promises to be an addition, never a dependency — so a reply
    that is not a dict of rows is handled like an exception, not trusted into a `len()`.

    Found by the FULL suite, not by this file: a fake client in `test_mcp/test_tools.py` is a
    bare `AsyncMock`, so every attribute of its reply is awaitable and `data.get("results")`
    came back a coroutine. That fake was harmless while the token index was consulted only on
    an empty page; making the written lookup run on EVERY search put it on the path.

    The lesson is not about the fake. A function whose contract is "never fail the call" has to
    treat a malformed answer as one of the failures, or its contract holds only for the failure
    mode its author happened to imagine.
    """
    from mcp_server.tools import search as search_tool

    client = _client(_rows("BookRepository"), _token_rows())
    client.token_search = AsyncMock(return_value="not a dict at all")
    _wire(monkeypatch, client)

    out = await search_tool.search_code(query="repo", project="p-1")
    assert "BookRepository" in out
    assert "written-knowledge" not in out


@pytest.mark.asyncio
async def test_a_well_formed_envelope_carrying_a_non_list_of_rows_is_also_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard's SECOND half, which nothing reached until this test.

    `rows = data.get("results") if isinstance(data, dict) else None` and
    `if not isinstance(rows, list)` are two checks, and the test above exercises only the
    first: a reply that is not a dict at all. Measured 2026-09-08 by reverting each half on
    its own and running both MCP directories:

        dropped `isinstance(data, dict)`   RED   AttributeError: 'str' object has no
                                                attribute 'get'
        dropped `isinstance(rows, list)`   GREEN 1576 passed, 4 skipped

    The green one is the shape the incident was actually about — a well-formed envelope whose
    `results` is truthy and not a list. It used to be caught by ACCIDENT: `test_mcp/test_tools.py`
    built its client as a bare `AsyncMock`, so `data.get("results")` answered with a live
    coroutine and `len()` blew up. That fake is gone, and with it the only thing standing on
    this half of the guard.

    The coroutine is kept as the payload rather than some simpler non-list, because it is the
    value the incident produced and the one whose `len()` raises. It is closed explicitly: an
    un-awaited coroutine is a `RuntimeWarning` this directory turns into a failure
    (`tests/unit/never_awaited_gate.py`), and leaking one here to test a shape would trip the
    gate that exists to catch leaking one by mistake.
    """
    from mcp_server.tools import search as search_tool

    async def _never_awaited() -> None:  # pragma: no cover - only its shape is used
        return None

    rows = _never_awaited()
    try:
        client = _client(_rows("BookRepository"), _token_rows())
        client.token_search = AsyncMock(return_value={"results": rows})
        _wire(monkeypatch, client)

        out = await search_tool.search_code(query="repo", project="p-1")

        assert "BookRepository" in out
        assert "written-knowledge" not in out, (
            "a truthy non-list reached the render; with the `isinstance(rows, list)` check "
            "dropped this is `len(coroutine)` — the exact TypeError the incident produced"
        )
    finally:
        rows.close()


@pytest.mark.asyncio
async def test_both_lookups_of_the_index_read_on_the_caller_s_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-4.5b: the line the tree measured goes out with the backoff and with the written-knowledge lookup alike."""
    from mcp_server.tools import search as search_tool
    from mcp_server.writer_line import ReaderLine

    measured = ReaderLine(branch="feat/x", base="b" * 40)
    monkeypatch.setattr(search_tool, "read_line", AsyncMock(return_value=measured))
    empty = _client(_rows(), _token_rows("findByUserId"))
    _wire(monkeypatch, empty)
    await search_tool.search_code(query="find_by_user_id", project="p")
    assert empty.token_search.await_args.kwargs["line"] == measured, "the backoff read every branch"

    answered = _client(_rows("Alpha"), _token_rows("note"))
    _wire(monkeypatch, answered)
    await search_tool.search_code(query="alpha", project="p")
    assert answered.token_search.await_args.kwargs["line"] == measured, "the written lookup read every branch"
