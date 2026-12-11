"""Every read behind `brief_me_on` / `check_conventions_before_editing` declares its failure.

AM-1.6.b-1 established the rule and applied it to three readers out of fifteen. The audit
(AF-6…AF-8) found the rest still doing `except Exception: return []`, which makes "could not
be read" indistinguishable from "there is nothing here" — the exact inverse of this project's
own default convention, which tells every agent that an empty result is a fact.

The roster below is DERIVED from the handler classes, not restated here. That direction
matters: an author who forgets to declare a failure in a new reader is exactly the author who
would forget to add it to a hand-written list. Naming it `_load_x` instead of `_fetch_x` does
not escape the gate either, because the roster is "every private coroutine of the handler",
not a name prefix.

And the gate asserts the EFFECT, not the shape: a reader passes by producing a marker when
everything it talks to is dead, whatever type it returns. `_check_path` returns a plain dict
carrying `degraded`, `_fetch_conventions` returns a `Fetched` — both are correct, and a gate
that demanded one shape would have to be rewritten by the next reader that legitimately needs
the other.

`SimilarityHandler` used to be out of scope because `FindSimilarResponse` had no `degraded`
field for a marker to land in. AF-74 gave it one, and with it the roster stopped being a
hand-written pair: it is now derived from the module, so a fourth handler is covered without
anyone remembering this file exists.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Mapping
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.knowledge_visibility import NO_LINE as NO_SEARCH_LINE
from graph_service.domain.claim_delivery import briefing_payload
from rag_service import enforcement
from rag_service.enforcement import (
    BriefingHandler,
    ConventionCheckHandler,
    Fetched,
    SimilarityHandler,
)
from rag_service.reader_line import NO_LINE

from tests.graph_query_doubles import query_reply
from tests.unit.test_rag.file_resolution import names_files, names_no_file

# ---------------------------------------------------------------------------
# Outage doubles
# ---------------------------------------------------------------------------


class _BoomStub:
    """A peer whose every RPC fails the way a real outage does."""

    def __init__(self, message: str = "connection refused") -> None:
        self.message = message

    def __getattr__(self, _name: str) -> Any:  # noqa: ANN401
        async def _fail(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            raise ConnectionError(self.message)

        return _fail


@pytest.fixture
def peers(monkeypatch: pytest.MonkeyPatch) -> dict[type, Any]:
    """Hand out a double per peer class, the way `create_stub` hands out real stubs.

    Every reader now takes its stub as an argument (AF-76), so substituting a peer is
    binding a value rather than patching a class. What is left to intercept is the ONE
    place the handlers open them, which is what this replaces.

    Anything a test does not bind is dead. That direction is deliberate: a case that
    forgets to name a peer gets an outage, not a silent success.
    """
    doubles: dict[type, Any] = {}

    def _create_stub(stub_class: type, _address: str, **_kw: Any) -> tuple[Any, Any]:  # noqa: ANN401
        return doubles.get(stub_class, _BoomStub()), MagicMock()

    monkeypatch.setattr(enforcement, "create_stub", _create_stub)
    monkeypatch.setattr(enforcement, "close_channel_safely", AsyncMock())
    return doubles


# ---------------------------------------------------------------------------
# The roster, derived from the handlers
# ---------------------------------------------------------------------------

def _handler_classes() -> tuple[type, ...]:
    """Every handler in the module, asked of the module rather than restated here.

    A hand-written pair is what let `SimilarityHandler` sit outside this gate while the
    defect it was written for lived inside it. The naming rule is the module's own: the
    three public handlers are `BriefingHandler`, `ConventionCheckHandler` and
    `SimilarityHandler`, and a fourth will be called the same thing.
    """
    return tuple(
        member
        for name, member in vars(enforcement).items()
        if inspect.isclass(member)
        and name.endswith("Handler")
        and member.__module__ == enforcement.__name__
    )


_HANDLERS = _handler_classes()

# The public entry points, which assemble an answer rather than read one part of it. They
# have their own end-to-end cases below.
_ENTRY_POINTS = {"brief", "check", "find"}


def test_every_handler_in_the_module_is_on_the_roster() -> None:
    """The derivation is the mechanism; a silent miss would make the gate narrower."""
    assert {cls.__name__ for cls in _HANDLERS} == {
        "BriefingHandler", "ConventionCheckHandler", "SimilarityHandler",
    }


def _readers() -> list[tuple[type, str]]:
    """Every private coroutine of the two handlers — i.e. every reader in the answer path."""
    return sorted(
        (
            (cls, name)
            for cls in _HANDLERS
            for name, member in vars(cls).items()
            if inspect.iscoroutinefunction(member)
            and name not in _ENTRY_POINTS
            and not name.startswith("__")
        ),
        key=lambda pair: (pair[0].__name__, pair[1]),
    )


def _reader_ids() -> list[str]:
    return [f"{cls.__name__}.{name}" for cls, name in _readers()]


def test_the_reader_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    found = _reader_ids()
    assert len(found) >= 15, (
        "the introspection found almost no readers, so every case below would pass "
        f"vacuously; found: {found}"
    )


# Arguments are supplied BY PARAMETER NAME, and an unknown name is a failure rather than a
# guess. A new reader with a new parameter must be added here deliberately — the gate refuses
# to invent a value and call the result a test.
_ARGUMENTS: dict[str, Any] = {
    "graph": None,  # replaced per call with the boom stub
    "vector": None,  # same — every reader takes its peer as an argument now
    "project_id": "proj",
    "entity_type": "",
    # Non-empty on purpose: an enricher handed nothing has nothing to read, so it would
    # return healthy and the gate would pass without ever reaching the peer.
    "results": [
        {"fqn": "file/repo/x.py", "score": 0.9, "patterns": [], "knowledge": []},
    ],
    "knowledge_fqns": {"proj::knowledge/decision/k1"},
    "fqn": "file/repo/x.py",
    "target": "x.py",
    "path": "src/x.py",
    "file_path": "src/x.py",
    "query_text": "x.py",
    "intent": "add a cache",
    "line": NO_LINE,
    "limit": 3,
    "matched": [{"fqn": "proj::knowledge/procedure/p1", "title": "p"}],
    "path_results": [
        {
            "path": "src/x.py",
            "conventions": [
                {
                    "fqn": "proj::convention/c1",
                    "name": "c1",
                    "description": "always do the thing",
                    "severity": "must",
                },
            ],
        },
    ],
    "project_conventions": [],
}


def _call_arguments(func: Any, stub: Any) -> dict[str, Any]:  # noqa: ANN401
    args: dict[str, Any] = {}
    for name in inspect.signature(func).parameters:
        if name == "self":
            continue
        if name in {"graph", "vector"}:
            args[name] = stub
            continue
        if name not in _ARGUMENTS:
            msg = (
                f"{func.__qualname__} takes a parameter {name!r} this gate has no value "
                f"for. Add one to _ARGUMENTS — do not let the gate skip the reader."
            )
            raise AssertionError(msg)
        args[name] = _ARGUMENTS[name]
    return args


def _declared_markers(result: object) -> list[dict[str, str]]:
    """Markers a reader produced, whatever shape it chose to carry them in."""
    if isinstance(result, Fetched):
        return [dict(result.degraded)] if result.degraded else []
    degraded = getattr(result, "degraded", None)
    if isinstance(degraded, Mapping):
        return [dict(cast("Mapping[str, str]", degraded))]
    if isinstance(result, Mapping):
        raw = cast("Mapping[str, Any]", result).get("degraded") or []
        return [d for d in raw if isinstance(d, dict)]
    return []


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("cls", "name"), _readers(), ids=_reader_ids())
@pytest.mark.usefixtures("peers")
async def test_a_reader_declares_its_failure(cls: type, name: str) -> None:
    """With everything it talks to dead, a reader must say so rather than answer empty."""
    handler = cls()
    func = getattr(handler, name)

    result = await func(**_call_arguments(func, _BoomStub()))

    markers = _declared_markers(result)
    assert markers, (
        f"{cls.__name__}.{name} swallowed a total outage and returned an empty answer. "
        "An agent reads that as a fact about the project."
    )
    assert all(m.get("kind") for m in markers), (
        f"{cls.__name__}.{name} declared a marker with no kind, so the reader cannot tell "
        "which section is missing"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("cls", "name"), _readers(), ids=_reader_ids())
@pytest.mark.usefixtures("peers")
async def test_the_detail_is_a_message_not_a_trace(cls: type, name: str) -> None:
    """It lands in an agent's context and in a UI cell, so it stays short and clean."""
    handler = cls()
    func = getattr(handler, name)

    result = await func(**_call_arguments(func, _BoomStub("boom")))

    for marker in _declared_markers(result):
        detail = marker.get("detail", "")
        assert "Traceback" not in detail
        assert "\n" not in detail, f"a multi-line detail leaks a trace: {detail!r}"
        assert len(detail) < 300


# ---------------------------------------------------------------------------
# The assembly: a marker a reader produced must reach the answer
# ---------------------------------------------------------------------------


class _ResolvesThenDies:
    """graph-service that can still resolve the target and fails everything after it.

    Without this the brief short-circuits on resolution and the sections behind it are
    never reached — so the case that proves the assembly is not lossy needs a peer that
    survives exactly one step: `ResolveFilePaths` names the file (graph-service's own
    answer, `file_resolution`), and the entity lookup behind it is never needed.
    """

    def __init__(self) -> None:
        self.query = self._query
        self.resolve_file_paths = names_files(("proj", "x.py"))

    async def _query(self, request: Any) -> QueryResponse:  # noqa: ANN401
        msg = "connection refused"
        raise ConnectionError(msg)

    def __getattr__(self, _name: str) -> Any:  # noqa: ANN401
        async def _fail(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            msg = "connection refused"
            raise ConnectionError(msg)

        return _fail


class _HealthyVector:
    """A vector-service that answers, with whatever hits the case needs."""

    def __init__(self, hits: list[Any]) -> None:
        self.hits = hits

    async def search(self, _request: Any) -> Any:  # noqa: ANN401
        return MagicMock(results=self.hits)

    async def embed(self, _request: Any) -> Any:  # noqa: ANN401
        return MagicMock(embeddings=[])


def _hit(fqn: str, *, score: float = 0.9, text: str = "def pay(): ...") -> Any:  # noqa: ANN401
    """One vector hit shaped the way `SearchResult` reaches the handler."""
    result = MagicMock()
    result.fqn = MagicMock(value=fqn)
    result.metadata = {"name": "pay", "label": "Function", "file_path": "src/pay.py"}
    result.text = text
    result.score = score
    return result


async def _kinds_declared_by(cls: type, names: list[str]) -> set[str]:
    """What these readers call themselves when they fail — asked, not restated.

    The expectation for the end-to-end cases comes from the readers themselves, so a
    section added later joins the assertion without anyone editing it.
    """
    handler = cls()
    kinds: set[str] = set()
    for name in names:
        func = getattr(handler, name)
        result = await func(**_call_arguments(func, _BoomStub()))
        kinds.update(m["kind"] for m in _declared_markers(result))
    assert len(kinds) == len(names), (
        "the derived expectation is smaller than the reader list, so an equality "
        f"assertion built on it would be weaker than it looks: {names} -> {sorted(kinds)}"
    )
    return kinds


@pytest.mark.asyncio
async def test_the_brief_carries_every_section_that_failed(
    peers: dict[type, Any],
) -> None:
    """A marker a section produced must survive the assembly and reach the caller. Briefed at a wide
    scope: the default one does not read the neighbours, problems or similar code (CD-5), so it has
    no marker of theirs to carry."""
    peers[enforcement.GraphServiceStub] = _ResolvesThenDies()

    result = await BriefingHandler().brief("proj", "x.py", scope="explore")

    got = {d["kind"] for d in result["degraded"]}
    section_readers = [
        name for cls, name in _readers()
        if cls is BriefingHandler
        and name != "_resolve_target"
        and name not in BriefingHandler.UNRESOLVED_TARGET_READERS
    ]
    expected = await _kinds_declared_by(BriefingHandler, section_readers)
    assert got == expected, (
        "the brief dropped a declaration between the reader and the answer; "
        f"missing {sorted(expected - got)}, unexpected {sorted(got - expected)}"
    )


class _ResolvesNothingThenDies(_ResolvesThenDies):
    """graph-service that names no file and resolves NO entity, and fails the rest.

    The other branch of a brief (ADR-148): a target the graph does not hold is read as a place,
    and the readers of that branch must declare their failure through the same assembly.
    """

    def __init__(self) -> None:
        super().__init__()
        self.resolve_file_paths = names_no_file()

    async def _query(self, request: Any) -> QueryResponse:  # noqa: ANN401
        if "ORDER BY CASE WHEN" in request.cypher:  # the entity lookup
            return query_reply()
        msg = "connection refused"
        raise ConnectionError(msg)


@pytest.mark.asyncio
async def test_a_brief_for_an_unresolved_target_carries_its_failures(
    peers: dict[type, Any],
) -> None:
    """The unresolved branch's readers reach the answer too — and every one listed is reached."""
    peers[enforcement.GraphServiceStub] = _ResolvesNothingThenDies()

    result = await BriefingHandler().brief("proj", "x.py")

    got = {d["kind"] for d in result["degraded"]}
    readers = list(BriefingHandler.UNRESOLVED_TARGET_READERS)
    assert readers, "the unresolved branch reads nothing, so this case checks nothing"
    assert set(readers) <= {name for cls, name in _readers() if cls is BriefingHandler}
    expected = await _kinds_declared_by(BriefingHandler, readers)
    assert got == expected, (
        "the unresolved brief dropped a declaration, or lists a reader it never calls; "
        f"missing {sorted(expected - got)}, unexpected {sorted(got - expected)}"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("peers")
async def test_an_unreadable_target_is_not_reported_as_a_missing_entity() -> None:
    """The earliest short circuit, and the one that used to answer with no banner at all."""
    result = await BriefingHandler().brief("proj", "x.py")

    assert [d["kind"] for d in result["degraded"]] == ["resolve"]
    assert "Could not resolve" not in result["summary"], (
        "an outage was reported to the agent as a finding that the entity does not exist"
    )


@pytest.mark.asyncio
async def test_unread_knowledge_never_produces_the_no_knowledge_sentence(
    peers: dict[type, Any],
) -> None:
    """The summary is the one line of a brief an agent acts on without checking."""
    peers[enforcement.GraphServiceStub] = _ResolvesThenDies()

    result = await BriefingHandler().brief("proj", "x.py")

    assert "No saved knowledge" not in result["summary"], (
        "a failed knowledge read was stated as a fact about the entity, in prose"
    )
    assert "knowledge" in {d["kind"] for d in result["degraded"]}


@pytest.mark.asyncio
@pytest.mark.usefixtures("peers")
async def test_the_check_carries_every_section_that_failed() -> None:
    """Same duty on the other handler, whose task list is built at runtime."""
    result = await ConventionCheckHandler().check("proj", ["src/x.py"], intent="add a cache")

    got = {d["kind"] for d in result["degraded"]}
    # `_check_intent` and `_hydrate_procedures` are unreachable here — with no rules and
    # no procedures read, there is genuinely nothing for them to look at — so the
    # expectation is the readers that DID run.
    expected = await _kinds_declared_by(
        ConventionCheckHandler, ["_check_path", "_fetch_project_conventions", "_fetch_procedures"],
    )
    assert got == expected, (
        f"missing {sorted(expected - got)}, unexpected {sorted(got - expected)}"
    )


@pytest.mark.asyncio
async def test_a_nested_vector_failure_reaches_the_top_level(
    peers: dict[type, Any],
) -> None:
    """`_fetch_positive_examples` runs inside `_check_path`, two levels below the answer."""

    class _PathOnly:
        async def get_context_for_path(self, _request: Any) -> Any:  # noqa: ANN401
            return MagicMock(json_payload='{"entity_fqn": "file/repo/x.py"}')

        async def get_project_conventions(self, _request: Any) -> Any:  # noqa: ANN401
            return MagicMock(json_payload="[]")

    peers[enforcement.GraphServiceStub] = _PathOnly()

    result = await ConventionCheckHandler().check("proj", ["src/x.py"])

    assert [d["kind"] for d in result["degraded"]] == ["positive_examples"]


@pytest.mark.asyncio
async def test_a_healthy_answer_carries_no_banner(peers: dict[type, Any]) -> None:
    """The control case. A banner on every answer becomes furniture and gets ignored."""

    class _Healthy:
        async def get_context_for_path(self, _request: Any) -> Any:  # noqa: ANN401
            return MagicMock(json_payload='{"entity_fqn": "file/repo/x.py"}')

        async def get_project_conventions(self, _request: Any) -> Any:  # noqa: ANN401
            return MagicMock(json_payload="[]")

    peers[enforcement.GraphServiceStub] = _Healthy()
    peers[enforcement.VectorServiceStub] = _HealthyVector([])

    result = await ConventionCheckHandler().check("proj", ["src/x.py"])

    assert result["degraded"] == [], (
        "an answer that read everything it needed declared a failure anyway"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("peers")
async def test_find_similar_declares_a_dead_search() -> None:
    """The answer this tool must never give: "nothing here resembles that", from an outage.

    `find_similar_implementations` is documented as the call to make BEFORE writing new
    code, so an empty result is read as licence to invent the pattern. Both searches ran
    under `return_exceptions=True` and their exceptions were dropped, which is how the
    outage arrived looking like a finding.
    """
    result = await SimilarityHandler().find("proj", "payment retry", line=NO_SEARCH_LINE)

    assert result["results"] == []
    expected = await _kinds_declared_by(
        SimilarityHandler, ["_search_code", "_search_knowledge"],
    )
    assert {d["kind"] for d in result["degraded"]} == expected


@pytest.mark.asyncio
async def test_find_similar_declares_a_failed_enrichment(peers: dict[type, Any]) -> None:
    """A partial answer: the code was found, what is attached to it could not be read."""
    peers[enforcement.VectorServiceStub] = _HealthyVector([_hit("file/repo/src/pay.py")])

    result = await SimilarityHandler().find("proj", "payment retry", line=NO_SEARCH_LINE)

    assert len(result["results"]) == 1, "the hits that DID arrive must still be answered"
    expected = await _kinds_declared_by(
        SimilarityHandler, ["_enrich_with_knowledge", "_enrich_with_patterns"],
    )
    assert {d["kind"] for d in result["degraded"]} == expected


@pytest.mark.asyncio
async def test_find_similar_healthy_carries_no_banner(peers: dict[type, Any]) -> None:
    """The control case: the same call with both peers alive says nothing about failure."""

    class _GraphWithNothingAttached:
        async def get_knowledge_for_briefing(self, _request: Any) -> Any:  # noqa: ANN401
            return MagicMock(json_payload=json.dumps(briefing_payload([], [])))

        async def query(self, _request: Any) -> Any:  # noqa: ANN401
            return query_reply()

    peers[enforcement.VectorServiceStub] = _HealthyVector([_hit("file/repo/src/pay.py")])
    peers[enforcement.GraphServiceStub] = _GraphWithNothingAttached()

    result = await SimilarityHandler().find("proj", "payment retry", line=NO_SEARCH_LINE)

    assert len(result["results"]) == 1
    assert result["degraded"] == [], (
        "an answer that read everything it needed declared a failure anyway"
    )


class TestTheGateItself:
    """A gate that cannot fail protects nothing."""

    def test_a_bare_list_declares_nothing(self) -> None:
        """The defect shape: the reader everyone used to write."""
        assert _declared_markers([]) == []
        assert _declared_markers([{"fqn": "x"}]) == []

    def test_a_fetched_failure_is_seen(self) -> None:
        marker = Fetched.failed("conventions", "x.py", ConnectionError("nope"))
        assert _declared_markers(marker)[0]["kind"] == "conventions"

    def test_a_dict_carrying_markers_is_seen(self) -> None:
        """`_check_path` uses this shape; the gate must not demand one type."""
        carried = {"degraded": [{"kind": "path", "target": "x.py", "detail": "nope"}]}
        assert _declared_markers(carried)[0]["kind"] == "path"

    def test_a_healthy_fetch_declares_nothing(self) -> None:
        """The banner must stay rare, or it becomes furniture and gets ignored."""
        assert _declared_markers(Fetched.ok([])) == []

    @pytest.mark.asyncio
    async def test_the_gate_catches_a_reader_that_swallows(self) -> None:
        """Drive the real gate logic against a reader written the old way."""

        class _Regressed:
            async def _fetch_something(self, graph: object, project_id: str) -> list[Any]:
                try:
                    await graph.anything()  # type: ignore[attr-defined]
                except Exception:
                    return []
                return []

        handler = _Regressed()
        result = await handler._fetch_something(_BoomStub(), "proj")  # noqa: SLF001
        assert _declared_markers(result) == [], (
            "the control case must reproduce the defect, or the gate above proves nothing"
        )

    def test_an_unknown_parameter_fails_loudly(self) -> None:
        """A reader the gate cannot call must break the build, never be skipped."""

        async def _reader(self: object, mystery_argument: str) -> None:  # noqa: ANN401
            return None

        with pytest.raises(AssertionError, match="mystery_argument"):
            _call_arguments(_reader, _BoomStub())
