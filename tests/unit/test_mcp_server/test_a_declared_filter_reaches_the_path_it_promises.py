"""A filter `search_code` declares must reach the path it is used on, or say it cannot (AF-381).

## The defect, measured 2026-08-27 with a control in each direction

`label` was passed only on the lexical branch. The tool declared it for both, the docstring
promised it for both, and the semantic branch dropped it in silence:

    semantic=false  label="Class"   ->  6 of 6 Class      filter APPLIED   <- control
    semantic=true   label="Class"   ->  2 of 8 Class      filter SWALLOWED
                                        (6 rows python_function)

A working filter returns only `Class` rows, or fewer rows — never a full page six-eighths of
which are functions. The exact hit count drifts between runs and collections; what does not
drift, and is the actual claim, is that non-`Class` rows come back at all.

The control is what makes this a measurement rather than a guess. The first probe used
`label="QualityAssessment"` — 67 nodes exist — and returned 5 of 5 smells, which reads as
"the filter did nothing" and is equally consistent with "no such node matched the query".
A populous label is the input on which the broken version has to answer differently.

## Why `label` is wireable and the other three are not

The Qdrant payload already carries what a filter needs, so this is plumbing, not a re-index —
but only for `label`. Measured over the live collections:

    collection             label      endpoint_type / direction / protocol
    code_elements          100 %      absent
    architecture           100 %      184 of 1443 Endpoint nodes = 13 %
    quality                100 %      absent
    architecture_insights  absent     absent      <- knowledge entries: `type`/`chunk_type`

So passing `endpoint_type` to Qdrant would silently discard 87 % of the very endpoints it
claims to select — converting a silent IGNORE into a silent EMPTY, which is the worse of the
two: an ignored filter returns too much and looks wrong, an empty one returns nothing and
looks like an answer. They stay lexical-only, and the docstring says so.

`architecture_insights` carrying no `label` is not a special case to code around: no knowledge
entry IS a `Class`, so contributing zero rows to a labelled search is the correct answer.
Written down because an undocumented omission is indistinguishable from an oversight.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_server.writer_line import NO_LINE, ReaderLine


def _semantic_rows(*labels: str) -> dict[str, Any]:
    return {
        "results": [
            {
                "fqn": f"p-1::class/pkg.Thing{i}",
                "text": f"class Thing{i}",
                "score": 0.5,
                "collection": "code_elements",
                "metadata": {"label": label},
            }
            for i, label in enumerate(labels)
        ],
        "total": len(labels),
    }


def _lexical_rows(*names: str) -> dict[str, Any]:
    return {
        "results": [
            {"fqn": f"p-1::class/pkg.{n}", "name": n, "node_type": "Class"}
            for n in names
        ],
        "total": len(names),
    }


def _client() -> AsyncMock:
    client = AsyncMock()
    client.semantic_search = AsyncMock(return_value=_semantic_rows("Class", "Class"))
    client.search_entities = AsyncMock(return_value=_lexical_rows("Alpha"))
    client.token_search = AsyncMock(return_value={"results": []})
    client.get_session_branch = AsyncMock(return_value={"branch": ""})
    return client


def _wire(monkeypatch: pytest.MonkeyPatch, client: AsyncMock) -> None:
    from mcp_server.tools import search as search_tool

    monkeypatch.setattr(search_tool, "get_client", lambda: client)
    monkeypatch.setattr(search_tool, "resolve_project", AsyncMock(return_value="p-1"))


class TestTheLabelFilterReachesBothPaths:
    """The subject: a parameter declared once must not serve only one of the two branches."""

    @pytest.mark.asyncio
    async def test_the_semantic_path_receives_the_label(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from mcp_server.tools import search as search_tool

        client = _client()
        _wire(monkeypatch, client)

        await search_tool.search_code(
            query="repository", project="p-1", semantic=True, label="Class",
        )

        assert client.semantic_search.await_args is not None
        assert client.semantic_search.await_args.kwargs.get("label") == "Class", (
            "the semantic branch dropped `label` — the defect AF-381 names"
        )

    @pytest.mark.asyncio
    async def test_the_lexical_path_still_receives_the_label(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """CONTROL, in the direction that was already working.

        It is what tells a failure of the test above apart from a broken fake: this one
        passes before the fix and must keep passing after it.
        """
        from mcp_server.tools import search as search_tool

        client = _client()
        _wire(monkeypatch, client)

        await search_tool.search_code(
            query="repository", project="p-1", semantic=False, label="Class",
        )

        assert client.search_entities.await_args is not None
        assert client.search_entities.await_args.kwargs.get("label") == "Class"

    @pytest.mark.asyncio
    async def test_an_unset_label_is_not_sent_as_a_filter(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """CONTROL in the opposite direction, and it guards the expensive mistake.

        Forwarding `label=""` would filter the payload on the empty string and match nothing,
        so every unfiltered semantic search would return zero rows. A fix that only asserted
        "the label arrives" would ship that.
        """
        from mcp_server.tools import search as search_tool

        client = _client()
        _wire(monkeypatch, client)

        await search_tool.search_code(query="repository", project="p-1", semantic=True)

        assert client.semantic_search.await_args is not None
        assert not client.semantic_search.await_args.kwargs.get("label"), (
            "an unset label must not travel as a filter value"
        )


class TestTheClientPutsTheLabelOnTheWire:
    """The middle hop, which is where the capability was missing ENTIRELY.

    `GatewayClient.semantic_search` had no `label` parameter in its signature at all — so this
    was never "the tool forgot to forward it", it was "the road does not exist". A test on the
    tool alone cannot see that: its fake client accepts any keyword.
    """

    @staticmethod
    def _params_sent(**kwargs: Any) -> dict[str, str]:
        import asyncio

        from mcp_server.gateway_client import AsyncHTTPClient

        client = AsyncHTTPClient.__new__(AsyncHTTPClient)
        captured: dict[str, str] = {}

        async def _request(_method: str, _path: str, **kw: Any) -> Any:
            captured.update(kw.get("params") or {})

            class _Resp:
                @staticmethod
                def raise_for_status() -> None: ...

                @staticmethod
                def json() -> dict[str, Any]:
                    return {"results": []}

            return _Resp()

        client._request = _request  # type: ignore[method-assign]
        asyncio.run(client.semantic_search("p-1", "q", **{"line": NO_LINE, **kwargs}))
        return captured

    def test_the_reader_s_line_is_sent_beside_the_query(self) -> None:
        """BR-4.5b: the gateway answers knowledge rows on the coordinates the listing takes."""
        sent = self._params_sent(line=ReaderLine(branch="feat/x", task_id="t-1", base="b" * 40))
        assert (sent.get("branch"), sent.get("task_id"), sent.get("base")) == ("feat/x", "t-1", "b" * 40)
        assert "branch" not in self._params_sent(), "a line that states nothing sends nothing"

    def test_a_label_is_sent_as_a_query_parameter(self) -> None:
        assert self._params_sent(label="Class").get("label") == "Class"

    def test_an_empty_label_is_not_sent_at_all(self) -> None:
        """CONTROL: absent, not `label=""`.

        An empty value would reach Qdrant as an equality match on the empty string and return
        nothing, so an unfiltered semantic search would answer "this project has no such
        code" — a fabricated fact, and the failure direction that gets believed.
        """
        assert "label" not in self._params_sent()


class TestEveryDeclaredFilterIsAccountedFor:
    """The gate, derived from the PRODUCER — the tool's own signature.

    A restated list of filter names would have been written by the same hand that forgot to
    pass one, so it would forget the same one. The signature cannot: adding a fifth filter
    parameter fails this test until its author decides which path serves it.
    """

    @staticmethod
    def _declared_filters() -> set[str]:
        from mcp_server.tools import search as search_tool

        params = set(inspect.signature(search_tool.search_code).parameters)
        return params - search_tool.NON_FILTER_PARAMS

    @staticmethod
    def _kwargs_of_the_semantic_call() -> set[str]:
        """Read what the semantic branch actually passes, from the source.

        Not from a run: a run exercises one input, and a parameter forwarded under an `if`
        that today's fixture never enters would look forwarded.
        """
        from mcp_server.tools import search as search_tool

        source = Path(inspect.getsourcefile(search_tool) or "").read_text()
        tree = ast.parse(source)
        found: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "semantic_search":
                found.update(kw.arg for kw in node.keywords if kw.arg)
        return found

    def test_each_filter_is_either_forwarded_or_declared_lexical_only(self) -> None:
        from mcp_server.tools import search as search_tool

        forwarded = self._kwargs_of_the_semantic_call()
        unaccounted = {
            name
            for name in self._declared_filters()
            if name not in forwarded and name not in search_tool.LEXICAL_ONLY_FILTERS
        }

        assert not unaccounted, (
            f"{sorted(unaccounted)} are declared as filters, are not passed to the semantic "
            "path, and are not listed in LEXICAL_ONLY_FILTERS. Decide which, and say so at "
            "the site — a parameter accepted and silently ignored is AF-381."
        )

    def test_the_lexical_only_list_names_only_real_parameters(self) -> None:
        """The gate must not be satisfiable by inventing names.

        Without this, `LEXICAL_ONLY_FILTERS = {"anything"}` would keep the test above green
        while a real parameter went unaccounted for — the list would classify a parameter
        that does not exist.
        """
        from mcp_server.tools import search as search_tool

        assert self._declared_filters() >= search_tool.LEXICAL_ONLY_FILTERS

    def test_the_docstring_says_which_filters_the_semantic_path_cannot_serve(self) -> None:
        """The blind spot is declared where it is read.

        The docstring is what an agent selecting this tool actually sees; a limit recorded
        only in a tracker item reaches nobody choosing arguments.
        """
        from mcp_server.tools import search as search_tool

        doc = (search_tool.search_code.__doc__ or "").lower()
        assert "semantic" in doc
        for name in search_tool.LEXICAL_ONLY_FILTERS:
            assert name in doc, f"{name} is lexical-only and the docstring does not say so"
