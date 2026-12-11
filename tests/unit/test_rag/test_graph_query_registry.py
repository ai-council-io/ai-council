"""The router and the graph handler registry are held to each other, from the router's side.

Two defects lived in the gap between these two, and neither was visible from either side
alone.

**The missing key.** `QueryRouter` emitted `"traverse"` on its default branch — the branch
every question with no recognised keyword takes, i.e. the commonest route in the product.
`_GRAPH_QUERY_HANDLERS` had no such key, so `_fetch_graph_data` fell through to a generic
handler that ran `MATCH (n {project_id}) … LIMIT 50` and returned fifty arbitrary nodes as
stringified dicts. Those rows carry no FQN, so rank fusion keyed them positionally and
interleaved them with real results at weight 0.5, and the token trim then dropped real
vector rows to make room. Measured on this project before the fix: 27 126 characters of such
dumps against 5 732 characters of retrieved text, 25 vector chunks discarded.

**The substring match.** `_score_keywords` tested `keyword in text`, and `structure` is a
GRAPH keyword that sits inside `infrastructure`. "infrastructure layer contents" therefore
scored as purely structural, took `QueryPath.GRAPH`, and skipped the vector half entirely —
the retrieval most likely to answer it, switched off by a word nobody wrote.

Both gates below take their registry from the OTHER side of the seam: the set of query
types is produced by driving the router with questions built out of the router's own
keyword constants, and the word-matching cases are generated from those same constants. An
author who adds a keyword or a branch gets covered without editing this file.
"""

from __future__ import annotations

import inspect
import json

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    SearchEntitiesRequest,
)
from rag_service.grpc_server import (
    _GRAPH_QUERY_HANDLERS,
    GraphQueryContext,
    _resolve_anchors,
)
from rag_service.query_variants import QueryVariants
from rag_service.router import (
    GRAPH_KEYWORDS,
    HYBRID_KEYWORDS,
    VECTOR_KEYWORDS,
    QueryPath,
    QueryRouter,
    _matches_word,
)

ALL_KEYWORDS = sorted(GRAPH_KEYWORDS | VECTOR_KEYWORDS | HYBRID_KEYWORDS)


def _questions_the_router_can_receive() -> list[str]:
    """Questions built from the router's own vocabulary, plus the keyword-free case.

    Every keyword alone, every cross-set pair (which is what reaches the hybrid branches),
    and a bare identifier — the last one matters most, because it is the default branch and
    the default branch is where the missing handler key was.
    """
    questions = ["ContextAssembler", "", "what about this thing"]
    questions.extend(f"tell me about {keyword} here" for keyword in ALL_KEYWORDS)
    for left_set, right_set in (
        (GRAPH_KEYWORDS, VECTOR_KEYWORDS),
        (GRAPH_KEYWORDS, HYBRID_KEYWORDS),
        (VECTOR_KEYWORDS, HYBRID_KEYWORDS),
    ):
        questions.extend(
            f"{left} and {right} in this project"
            for left in sorted(left_set)
            for right in sorted(right_set)
        )
    return questions


ROUTABLE_QUESTIONS = _questions_the_router_can_receive()


def _query_types_the_router_produces() -> set[str]:
    router = QueryRouter()
    return {
        query_type
        for question in ROUTABLE_QUESTIONS
        for query_type in router.route(question).graph_queries
    }


class TestEveryRoutedQueryTypeHasAHandler:
    def test_the_router_cannot_ask_for_a_handler_that_does_not_exist(self) -> None:
        produced = _query_types_the_router_produces()
        assert produced <= set(_GRAPH_QUERY_HANDLERS), (
            "the router routes to graph queries nobody implements: "
            f"{sorted(produced - set(_GRAPH_QUERY_HANDLERS))}"
        )

    def test_the_router_actually_produced_something(self) -> None:
        """Anti-vacuum: a router returning no graph queries at all would pass the above."""
        produced = _query_types_the_router_produces()
        assert len(produced) >= 2, f"only {produced} came out — the sweep is not routing"

    def test_the_default_branch_reaches_a_handler(self) -> None:
        """The specific regression: a bare identifier is the commonest question shape."""
        decision = QueryRouter().route("ContextAssembler")
        assert decision.graph_queries, "the default route asks the graph for nothing"
        for query_type in decision.graph_queries:
            assert query_type in _GRAPH_QUERY_HANDLERS

    def test_no_handler_is_unreachable(self) -> None:
        """The other direction: a handler no route can select is a capability nobody has."""
        produced = _query_types_the_router_produces()
        unreachable = set(_GRAPH_QUERY_HANDLERS) - produced
        assert not unreachable, f"handlers no question can reach: {sorted(unreachable)}"


class TestEveryHandlerCanSeeTheQuestion:
    """A handler that receives only a project answers the same question every time.

    Checked on the signature rather than on usage, because the failure being prevented is
    structural: `find_cycles` legitimately ignores the anchors, and demanding that every
    handler USE them would either break it or need an exception list.
    """

    @pytest.mark.parametrize("name", sorted(_GRAPH_QUERY_HANDLERS))
    def test_the_handler_takes_a_graph_query_context(self, name: str) -> None:
        handler = _GRAPH_QUERY_HANDLERS[name]
        annotations = [
            parameter.annotation
            for parameter in inspect.signature(handler).parameters.values()
        ]
        assert GraphQueryContext in annotations or "GraphQueryContext" in annotations, (
            f"{name} cannot see the question it is answering: {annotations}"
        )


#: Each keyword paired with the set the router scores it in. Scored THROUGH the scorer, not
#: through the matching helper: the first version of this gate asserted on `_matches_word`
#: and a mutation that put `keyword in text` back into `_score_keywords` — bypassing the
#: helper entirely — left it green. A gate on the helper measures the helper.
KEYWORD_SETS = [
    (keyword, keywords)
    for keywords in (GRAPH_KEYWORDS, VECTOR_KEYWORDS, HYBRID_KEYWORDS)
    for keyword in sorted(keywords)
]


class TestKeywordsMatchWordsNotSubstrings:
    @pytest.mark.parametrize(("keyword", "keywords"), KEYWORD_SETS)
    def test_the_keyword_itself_still_scores(
        self, keyword: str, keywords: set[str],
    ) -> None:
        """The control case: a scorer that matches nothing would pass the negative test."""
        assert QueryRouter()._score_keywords(keyword, keywords) >= 1.0

    @pytest.mark.parametrize(("keyword", "keywords"), KEYWORD_SETS)
    def test_a_plural_of_the_keyword_scores(
        self, keyword: str, keywords: set[str],
    ) -> None:
        """The lists are written in one number and callers write in the other."""
        assert QueryRouter()._score_keywords(f"{keyword}s", keywords) >= 1.0

    @pytest.mark.parametrize(("keyword", "keywords"), KEYWORD_SETS)
    def test_a_longer_word_containing_the_keyword_does_not_score(
        self, keyword: str, keywords: set[str],
    ) -> None:
        assert QueryRouter()._score_keywords(f"zz{keyword}zz", keywords) == 0.0

    def test_the_helper_and_the_scorer_agree(self) -> None:
        """So a future scorer cannot quietly stop using word matching at all."""
        assert _matches_word("structure", "the structure here")
        assert not _matches_word("structure", "the infrastructure here")


class TestTheInfrastructureRegression:
    def test_infrastructure_is_not_a_structural_question(self) -> None:
        """`structure` inside `infrastructure` used to switch the vector half off."""
        decision = QueryRouter().route("infrastructure layer contents")
        assert decision.path != QueryPath.GRAPH, (
            "a question about the infrastructure layer still skips semantic retrieval"
        )

    def test_a_real_structural_question_still_routes_to_the_graph(self) -> None:
        """Control: a router that never picks GRAPH would satisfy the test above."""
        decision = QueryRouter().route("which modules import this")
        assert decision.path == QueryPath.GRAPH


class _FakeSearchStub:
    """Records the queries it was asked and answers from a scripted table.

    Returns the REAL `DomainJsonResponse`, not a look-alike: the resolver reads
    `json_payload` and a stand-in with the same attribute would let a change in the wire
    type pass here unnoticed.

    Rows carry `match_tier` — the strength graph-service reports for every search row. The
    default is 0 (an exact name match), because most cases here are about WHICH entity is
    chosen rather than about the bar; the cases that are about the bar say so.
    """

    def __init__(
        self,
        answers: dict[str, list[str]],
        tiers: dict[str, int] | None = None,
    ) -> None:
        self._answers = answers
        self._tiers = tiers or {}
        self.queries: list[str] = []

    async def search_entities(
        self, request: SearchEntitiesRequest, /
    ) -> DomainJsonResponse:
        self.queries.append(request.query)
        rows = [
            {"fqn": fqn, "match_tier": self._tiers.get(fqn, 0)}
            for fqn in self._answers.get(request.query, [])
        ]
        return DomainJsonResponse(json_payload=json.dumps({"results": rows}))


@pytest.mark.asyncio
class TestAnchorResolution:
    """What the graph half is allowed to be about.

    The anchors decide the whole graph contribution, and before this they were not resolved
    at all — the traversal started from a synthesised `f"{project_id}::"` that matches no
    node. There was no test of any kind on this path.
    """

    async def test_each_identifier_the_caller_named_gets_its_best_match(self) -> None:
        stub = _FakeSearchStub({
            "Alpha": ["p::python_class/a.Alpha", "p::python_class/b.AlphaHelper"],
            "beta_thing": ["p::python_function/c.beta_thing"],
        })
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["q"], entities=["Alpha", "beta_thing"]),
        )
        assert resolved.entries.fqns == ("p::python_class/a.Alpha", "p::python_function/c.beta_thing")

    async def test_the_keyword_probe_stands_in_when_nothing_was_named(self) -> None:
        """A prose question still gets a graph side — from its content words.

        The match has to be a STRONG one (tier <= 2: the name equals, starts with, or
        contains the probe), which the scripted row here is.
        """
        stub = _FakeSearchStub(
            {"conventions delivered": ["p::python_class/x.Conventions"]},
            tiers={"p::python_class/x.Conventions": 2},
        )
        resolved = await _resolve_anchors(
            stub, "p",
            QueryVariants(
                probes=["How are conventions delivered?", "conventions delivered"],
                entities=[],
            ),
        )
        assert stub.queries == ["conventions delivered"]
        assert resolved.entries.fqns == ("p::python_class/x.Conventions",)

    async def test_a_weak_match_does_not_anchor_a_question_that_named_nothing(self) -> None:
        """The AF-143 regression, reproduced from the live case that produced it.

        `ask_question("zzqxplfhbwv nonexistent entity name")` anchored on the directory
        `.../php_clean_arch/src/Infrastructure/Entity` — matched at tier 3, on the word
        "entity" appearing in a path — and the answer then described it with the confidence
        of a hit. A tier-3 match means "one of your words occurs somewhere in this node's
        path", which is not evidence that the question is about the node.
        """
        stub = _FakeSearchStub(
            {"zzqxplfhbwv nonexistent entity name": ["p::directory/x/Infrastructure/Entity"]},
            tiers={"p::directory/x/Infrastructure/Entity": 3},
        )
        resolved = await _resolve_anchors(
            stub, "p",
            QueryVariants(
                probes=["zzqxplfhbwv nonexistent entity name",
                        "zzqxplfhbwv nonexistent entity name"],
                entities=[],
            ),
        )
        assert resolved.entries.fqns == ()

    async def test_a_named_identifier_anchors_at_any_tier(self) -> None:
        """The control case: the bar must NOT apply to a name the caller typed.

        They named a thing; the best match for a name they wrote is the thing they meant,
        and refusing it would trade a nonsense question's silence for a real question's.
        """
        stub = _FakeSearchStub(
            {"evidence_answer": ["p::python_module/rag_service.evidence_answer"]},
            tiers={"p::python_module/rag_service.evidence_answer": 3},
        )
        resolved = await _resolve_anchors(
            stub, "p",
            QueryVariants(probes=["q"], entities=["evidence_answer"]),
        )
        assert resolved.entries.fqns == ("p::python_module/rag_service.evidence_answer",)

    async def test_a_row_without_a_tier_does_not_anchor_a_keyword_probe(self) -> None:
        """A missing tier is not a strong match.

        graph-service reports no tier when it was browsing by label rather than searching,
        which has no relevance to claim. Reading the absence as a strong match would invent
        the very strength the producer declined to state.
        """
        stub = _FakeSearchStub({"some words": ["p::python_class/x.Thing"]}, tiers={})
        stub._tiers = {"p::python_class/x.Thing": None}  # type: ignore[dict-item]
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["some words", "some words"], entities=[]),
        )
        assert resolved.entries.fqns == ()

    async def test_test_code_is_never_an_anchor(self) -> None:
        """Test fixtures are noise for an architecture question (M7)."""
        stub = _FakeSearchStub({
            "Alpha": ["p::python_class/tests.test_a.TestAlpha", "p::python_class/a.Alpha"],
        })
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["q"], entities=["Alpha"]),
        )
        assert resolved.entries.fqns == ("p::python_class/a.Alpha",)

    async def test_two_terms_resolving_to_one_entity_do_not_duplicate_it(self) -> None:
        stub = _FakeSearchStub({
            "Alpha": ["p::python_class/a.Alpha"],
            "alpha_helper": ["p::python_class/a.Alpha", "p::python_class/a.Helper"],
        })
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["q"], entities=["Alpha", "alpha_helper"]),
        )
        assert resolved.entries.fqns == ("p::python_class/a.Alpha", "p::python_class/a.Helper")

    async def test_a_failed_lookup_declares_itself(self) -> None:
        """A dead graph-service must not read as a project with nothing to say.

        Every structural handler starts from the anchors, so a swallowed failure here
        produces no anchors, then no rows, then a page that looks like an answered question
        with nothing in it. This is the `_resolve_target` shape that AF-8 found to be the
        worst of the fifteen readers behind `brief_me_on`.
        """
        class _DeadStub:
            async def search_entities(self, request: object, /) -> DomainJsonResponse:
                raise ConnectionError("connection refused")

        resolved = await _resolve_anchors(
            _DeadStub(), "p", QueryVariants(probes=["q"], entities=["Alpha"]),
        )
        assert resolved.entries.fqns == ()
        assert resolved.degraded is not None
        assert "connection refused" in resolved.degraded["detail"]

    async def test_a_healthy_lookup_declares_nothing(self) -> None:
        """Control: a resolver that always declared a failure would pass the test above."""
        stub = _FakeSearchStub({"Alpha": ["p::python_class/a.Alpha"]})
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["q"], entities=["Alpha"]),
        )
        assert resolved.degraded is None

    async def test_a_failed_lookup_loses_its_own_term_and_no_other(self) -> None:
        """Control for the concurrent fan-out: one term erroring must not void the rest."""

        class _Partial(_FakeSearchStub):
            async def search_entities(
                self, request: SearchEntitiesRequest, /
            ) -> DomainJsonResponse:
                if request.query == "Broken":
                    raise RuntimeError("graph-service is unhappy")
                return await super().search_entities(request)

        stub = _Partial({"Alpha": ["p::python_class/a.Alpha"]})
        resolved = await _resolve_anchors(
            stub, "p", QueryVariants(probes=["q"], entities=["Broken", "Alpha"]),
        )
        assert resolved.entries.fqns == ("p::python_class/a.Alpha",)

    async def test_a_question_naming_nothing_resolvable_yields_no_anchors(self) -> None:
        """Then the graph half returns nothing, rather than choosing a subject itself."""
        resolved = await _resolve_anchors(
            _FakeSearchStub({}), "p", QueryVariants(probes=["q"], entities=["Nope"]),
        )
        assert resolved.entries.fqns == ()
